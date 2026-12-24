"""WinMM capture of a pen's named input (Baseus or Hanvon PV60). PCM stays in memory."""
import ctypes as c
from ctypes import wintypes as w
import threading
import time

RATE = 16000
WAVERR_STILLPLAYING = 33  # waveInClose: the driver still holds buffers
CLOSE_TRIES, CLOSE_PAUSE = 10, 0.2  # within close()'s 3 s; then the handle is given up
_kept = []             # buffers a driver never gave back: it may still write into them
CHUNK_BYTES = 1600  # 50 ms, S16LE mono
CHUNK_SECONDS = CHUNK_BYTES / (RATE * 2)
STALL_CHECK = 2.0      # s without a buffer: make sure the receiver is still plugged in
STALL_LIMIT = 8.0      # s without a buffer from a receiver that is still there: give up
PRESENCE_EVERY = 10.0  # s between identity re-checks while data flows


class Caps(c.Structure):
    _fields_ = [("mid", w.WORD), ("pid", w.WORD), ("version", w.DWORD),
                ("name", w.WCHAR * 32), ("formats", w.DWORD),
                ("channels", w.WORD), ("reserved", w.WORD)]


class Format(c.Structure):
    _pack_ = 2
    _fields_ = [("tag", w.WORD), ("channels", w.WORD), ("rate", w.DWORD),
                ("avg", w.DWORD), ("align", w.WORD), ("bits", w.WORD), ("extra", w.WORD)]


class Header(c.Structure):
    _fields_ = [("data", c.c_void_p), ("length", w.DWORD), ("recorded", w.DWORD),
                ("user", c.c_size_t), ("flags", w.DWORD), ("loops", w.DWORD),
                ("next", c.c_void_p), ("reserved", c.c_size_t)]


win = c.WinDLL("winmm")
win.waveInGetDevCapsW.argtypes = [c.c_size_t, c.POINTER(Caps), w.UINT]
win.waveInMessage.argtypes = [c.c_void_p, w.UINT, c.c_size_t, c.c_size_t]
win.waveInMessage.restype = w.UINT
DRV_QUERYDEVICEINTERFACE, DRV_QUERYDEVICEINTERFACESIZE = 0x80C, 0x80D
SETTLE = 0.5  # seconds dropped after opening: the open can produce a transient
win.waveInOpen.argtypes = [c.POINTER(c.c_void_p), w.UINT, c.POINTER(Format),
                         c.c_size_t, c.c_size_t, w.DWORD]
for name in ["waveInPrepareHeader", "waveInAddBuffer", "waveInUnprepareHeader"]:
    getattr(win, name).argtypes = [c.c_void_p, c.POINTER(Header), w.UINT]
for name in ["waveInStart", "waveInReset", "waveInClose"]:
    getattr(win, name).argtypes = [c.c_void_p]
CALLBACK_EVENT = 0x50000   # waveInOpen: set this event whenever a buffer is full
LOOK = 0.25                # s: the longest sleep without a full buffer (the stall watch looks then)
kernel32 = c.WinDLL('kernel32', use_last_error=True)
kernel32.CreateEventW.argtypes = [c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
kernel32.CreateEventW.restype = c.c_void_p
for name in ["SetEvent", "CloseHandle"]:
    getattr(kernel32, name).argtypes = [c.c_void_p]
kernel32.WaitForSingleObject.argtypes = [c.c_void_p, w.DWORD]


class Signal:
    """A Windows event: WinMM sets it whenever a buffer is full, close() to stop. The capture thread
    sleeps until then - up to 0.14.13 it looked every 5 ms, 200 times a second all day long while a
    pen was plugged in - and takes a full buffer at once instead of up to 5 ms late."""

    def __init__(self):
        self.lock = threading.Lock()
        self.handle = kernel32.CreateEventW(None, False, False, None)   # auto-reset
        if not self.handle:
            raise OSError('麦克风信号创建失败，Windows 错误 %d' % c.get_last_error())

    def set(self):
        with self.lock:
            if self.handle:
                kernel32.SetEvent(self.handle)

    def wait(self, seconds):
        """The capture thread's sleep (it alone waits, and it alone closes)."""
        kernel32.WaitForSingleObject(self.handle, int(seconds * 1000))

    def close(self):
        with self.lock:
            handle, self.handle = self.handle, None
            if handle:
                kernel32.CloseHandle(handle)

    __del__ = close   # a capture that was never started


def label(device, what):
    """'BS-OH085 麦克风' / 'PV60 的麦克风' (and '…音频') for messages."""
    return ('PV60 的' if device == 'pv60' else 'BS-OH085 ') + what


def check(result, operation, device='baseus'):
    if result:
        raise RuntimeError(f"{label(device, '音频')} {operation} 失败，Windows 错误 {result}")


def interface_path(index):
    """Device interface path behind a waveIn index (no device is opened), or None."""
    try:
        size = w.ULONG()
        if win.waveInMessage(c.c_void_p(index), DRV_QUERYDEVICEINTERFACESIZE, c.addressof(size), 0) or not size.value:
            return None
        buffer = c.create_string_buffer(size.value + 2)
        if win.waveInMessage(c.c_void_p(index), DRV_QUERYDEVICEINTERFACE, c.addressof(buffer), size.value):
            return None
        return c.wstring_at(c.addressof(buffer)) or None
    except (OSError, ValueError):
        return None


def wave_inputs():
    """[(index, name)] for every WinMM input."""
    found = []
    for index in range(win.waveInGetNumDevs()):
        caps = Caps()
        if win.waveInGetDevCapsW(index, c.byref(caps), c.sizeof(caps)) == 0:
            found.append((index, caps.name))
    return found


class NotPluggedIn(RuntimeError):
    """No receiver of this model is here: nothing is wrong with the microphone or the engine."""


def find_device(device='baseus', parent=None, tree=None):
    """The microphone of the receiver `parent` (its USB instance id) when given and
    mappable; otherwise the single microphone whose name matches, as before."""
    from .devices import get_profile
    from .rawinput import devices
    profile = get_profile(device)
    if not any(profile['identity'] in d['path'] for d in devices(all_supported=True)):
        raise NotPluggedIn('未连接所选设备：' + profile['name'])
    inputs = wave_inputs()
    named = [(index, name) for index, name in inputs
             if profile['microphone'].casefold() in name.casefold()]
    if parent:
        from .instances import usb_parent
        foreign = set()  # inputs mapped to another receiver: never this pen's microphone
        # Same-named inputs first (~5 ms per lookup); a renamed endpoint is still found.
        for group in (named, [item for item in inputs if item not in named]):
            mine = []
            for index, name in group:
                path = interface_path(index)
                owner = usb_parent(path, profile['identity'], tree) if path else None
                if owner == parent.upper():
                    mine.append((index, name))
                elif owner:
                    foreign.add(index)
            if len(mine) == 1:
                return mine[0]
        # The by-name fallback is for endpoints that cannot be mapped (a tree lookup that
        # failed), never for one known to belong to another receiver.
        if named and all(index in foreign for index, _ in named):
            raise RuntimeError('这支笔的麦克风尚未就绪；请稍等几秒，或在 Windows 声音设置中启用它后重试')
        named = [item for item in named if item[0] not in foreign]
    matches = named
    if len(matches) != 1:
        if parent and len(matches) > 1:
            raise RuntimeError('插着 %d 个接收器，无法确定这支笔的麦克风；请拔下其他接收器后重试' % len(matches))
        raise RuntimeError('未发现唯一的 ' + profile['microphone'] + ' 麦克风；不会改用系统默认输入')
    return matches[0]


def began_at(now, ready, k, size):
    """When the k-th of `ready` filled buffers (oldest first, k from 0) began, `size` bytes long:
    the newest has just filled (the capture loop looks every 5 ms), the ones before it - waiting
    after a stall - one buffer length apart."""
    return now - (ready - 1 - k) * CHUNK_SECONDS - size / (RATE * 2)


class StallWatch:
    """When a capture that stopped returning buffers has failed.

    Any 2 s without a buffer used to cancel the session outright, so a brief stall (a
    USB hiccup, the receiver re-syncing with a pen at the edge of its range) threw away
    a recording that was going fine. Unplugging is still caught within STALL_CHECK: the
    presence check runs as soon as buffers stop, then once a second. A receiver that is
    still plugged in gets until STALL_LIMIT to resume. `present` raises when it is gone.
    """

    def __init__(self, present, clock=time.monotonic, name='BS-OH085 麦克风'):
        self.present, self.clock, self.name = present, clock, name
        self.last_data = self.last_presence = clock()

    def data(self):
        self.last_data = self.clock()

    def check(self):
        now = self.clock()
        silent = now - self.last_data
        if silent > STALL_CHECK:
            # First look as soon as the stall is noticed, then once a second.
            due = (self.last_presence < self.last_data + STALL_CHECK
                   or now - self.last_presence >= 1.0)
        else:
            due = now - self.last_presence >= PRESENCE_EVERY
        if due:
            self.last_presence = now
            self.present()
        if silent > STALL_LIMIT:
            raise RuntimeError(f"{self.name}停止返回数据，请重连接收器")


class AudioCapture:
    def __init__(self, callback, on_error, device='baseus', target=None, settle=SETTLE, timed=False):
        self.callback, self.on_error = callback, on_error
        # timed: callback(pcm, began) - when the buffer's first sample was captured (monotonic)
        self.timed = timed
        self.device = device
        # target = {'id', 'parent'} from bridge.instances: record from that receiver.
        self.target = target
        self.parent = (target or {}).get('parent')
        self.settle = settle
        self.stopped = threading.Event()
        self.signal = Signal()   # a full buffer, or the stop
        self.ready = threading.Event()
        self._started = False
        self.thread = None
        self.error = None
        self.absent = False  # the error is NotPluggedIn
        self.endpoint = None  # {'index', 'name', 'path'} once opened (diagnostics)

    def start(self):
        self.thread = threading.Thread(target=self._run, name="baseus-audio", daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            self.close()
            raise RuntimeError(label(self.device, '麦克风') + "启动超时")
        if not self._started:
            raise (NotPluggedIn if self.absent else RuntimeError)(self.error)

    def _run(self):
        handle = c.c_void_p()
        headers, buffers = [], []
        try:
            index, name = find_device(self.device, self.parent)
            try:
                path = interface_path(index)
            except Exception:
                path = None
            self.endpoint = {'index': index, 'name': name, 'path': path}
            fmt = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
            check(win.waveInOpen(c.byref(handle), index, c.byref(fmt), self.signal.handle or 0, 0, CALLBACK_EVENT),
                  "open", self.device)
            for _ in range(8):
                buf = c.create_string_buffer(CHUNK_BYTES)
                buffers.append(buf)
                header = Header(c.addressof(buf), CHUNK_BYTES, 0, 0, 0, 0, None, 0)
                check(win.waveInPrepareHeader(handle, c.byref(header), c.sizeof(header)), "prepare", self.device)
                headers.append(header)
                check(win.waveInAddBuffer(handle, c.byref(header), c.sizeof(header)), "queue", self.device)
            check(win.waveInStart(handle), "start", self.device)
            began = time.monotonic()
            # Unplugging is caught within STALL_CHECK; the periodic identity re-check
            # only guards a different device reusing the name.
            watch = StallWatch(self._check_present, name=label(self.device, '麦克风'))
            self._started = True
            self.ready.set()
            # WinMM fills input buffers in the order they were queued: take them in that order
            # too, or after a stall (6, 7 and 0 done) the newest 50 ms would be sent first.
            cursor = 0
            while not self.stopped.is_set():
                ready = 0  # filled buffers waiting, oldest first (more than one after a stall)
                while ready < len(headers) and headers[(cursor + ready) % len(headers)].flags & 1:
                    ready += 1
                now = time.monotonic()
                for k in range(ready):   # at most one lap per pass
                    header = headers[cursor]
                    pcm = c.string_at(header.data, header.recorded)
                    watch.data()
                    # Device opening can generate a transient; don't send it as speech.
                    if watch.last_data - began >= self.settle and pcm:
                        if self.timed:
                            self.callback(pcm, began_at(now, ready, k, len(pcm)))
                        else:
                            self.callback(pcm)
                    header.recorded = 0
                    check(win.waveInAddBuffer(handle, c.byref(header), c.sizeof(header)), "requeue", self.device)
                    cursor = (cursor + 1) % len(headers)
                watch.check()
                self.signal.wait(LOOK)
        except Exception as exc:
            self.error, self.absent = str(exc), isinstance(exc, NotPluggedIn)
        finally:
            if handle.value:
                for _ in range(CLOSE_TRIES):
                    win.waveInReset(handle)
                    headers = [header for header in headers
                               if win.waveInUnprepareHeader(handle, c.byref(header), c.sizeof(header))]
                    # Closed, or gone with its device (any other answer will not change).
                    if win.waveInClose(handle) != WAVERR_STILLPLAYING:
                        self.signal.close()
                        break
                    time.sleep(CLOSE_PAUSE)
                else:
                    _kept.append((headers, buffers, self.signal))   # (it may still set the event too)
            else:
                self.signal.close()
        # After the close, as either of these may open the same endpoint again at once - and always:
        # a driver that keeps the handle must not keep a lost microphone quiet.
        if not self._started:
            self.ready.set()
        elif self.error is not None and not self.stopped.is_set():
            self.on_error(self.error)

    def adopt(self, target):
        """Opened by name, before Windows could tell its receiver: whether this open microphone is
        `target`'s own. It then stays open, watched as that receiver's from now on."""
        path, parent = (self.endpoint or {}).get('path'), (target or {}).get('parent')
        if self.parent or not path or not parent:
            return False
        from .devices import get_profile
        from .instances import usb_parent
        try:
            if usb_parent(path, get_profile(self.device)['identity']) != parent.upper():
                return False
        except Exception:
            return False
        self.target, self.parent = target, parent
        return True

    def _check_present(self):
        """Raise when this receiver is gone or another device took the microphone's name."""
        if self.parent:
            from .instances import node_present
            if not node_present(self.parent):
                raise RuntimeError("这支笔的接收器已拔出")
            return
        try:
            find_device(self.device)
        except OSError:
            # Raw Input enumeration can fail while another device arrives; that is not
            # proof of removal, and STALL_LIMIT still ends a capture that stays silent.
            pass

    def close(self):
        self.stopped.set()
        self.signal.set()   # wakes the capture thread now
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(3)
            if self.thread.is_alive():
                raise RuntimeError('麦克风尚未完全释放，请稍后重试')
