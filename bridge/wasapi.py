"""One short sound over and over on the default output device, through WASAPI.

WinMM hands even a looped buffer on in slices of 10 ms, so the inaudible keep-awake stream (bridge.sounds)
woke this process a hundred times a second for as long as a pen was plugged in. A shared WASAPI stream takes
many seconds of sound at once: a visit every few seconds keeps it full, and Windows' audio engine - which
works the same for either - does the rest."""
import ctypes as c
import ctypes.wintypes as w
import threading
import uuid

BUFFER = 15.0  # s of sound handed over ahead: a visit may come many seconds late without a gap
RENDER = CONSOLE = SHARED = 0
CLSCTX_INPROC_SERVER = 1
CONVERT = 0x80000000 | 0x08000000  # AUDCLNT_STREAMFLAGS: AUTOCONVERTPCM, SRC_DEFAULT_QUALITY


def _guid(text):
    return (c.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


ENUMERATOR = _guid('BCDE0395-E52F-467C-8E3D-C4579291692E')  # CLSID_MMDeviceEnumerator
IID_ENUMERATOR = _guid('A95664D2-9614-4F35-A746-DE8DB63617E6')
IID_CLIENT = _guid('1CB9AD4C-DBFA-4C32-B178-C2F568A703B2')
IID_RENDER = _guid('F294ACFC-3146-4483-A7BF-ADDCA7C260E2')
# Places in the tables of IUnknown, IMMDeviceEnumerator, IMMDevice, IAudioClient, IAudioRenderClient.
RELEASE = 2
DEFAULT_ENDPOINT = 4
ACTIVATE, GET_ID = 3, 5
INITIALIZE, BUFFER_SIZE, PADDING, START, STOP, SERVICE = 3, 4, 6, 10, 11, 14
GET_BUFFER, RELEASE_BUFFER = 3, 4

POINTER = c.POINTER(c.c_void_p)
_com = None
_com_lock = threading.Lock()


class WAVEFORMATEX(c.Structure):
    _fields_ = [('wFormatTag', w.WORD), ('nChannels', w.WORD), ('nSamplesPerSec', w.DWORD),
                ('nAvgBytesPerSec', w.DWORD), ('nBlockAlign', w.WORD), ('wBitsPerSample', w.WORD),
                ('cbSize', w.WORD)]


def _ole32():
    """ole32, with this process in COM's multithreaded apartment for good: the stream is opened, fed and
    closed by different threads, none of which has to keep COM alive for the others."""
    global _com
    with _com_lock:
        if _com is None:
            ole32 = c.OleDLL('ole32')  # a failed call raises OSError
            ole32.CoTaskMemFree.argtypes, ole32.CoTaskMemFree.restype = [c.c_void_p], None
            ole32.CoIncrementMTAUsage(c.byref(c.c_void_p()))
            _com = ole32
        return _com


def _method(pointer, place, *types, result=c.HRESULT):
    """The method at `place` in a COM object's table; one that returns an HRESULT raises OSError when it fails."""
    table = c.cast(pointer, c.POINTER(POINTER)).contents
    method = c.WINFUNCTYPE(result, c.c_void_p, *types)(table[place])
    return lambda *args: method(pointer, *args)


def _release(pointer):
    if pointer:
        _method(pointer, RELEASE, result=c.c_ulong)()


class LoopStream:
    """`samples` (16-bit mono) from now until close(). OSError where there is no device to play on."""

    def __init__(self, samples, rate, seconds=BUFFER):
        self.samples, self.at = samples, 0
        self.enumerator = self.client = self.render = None
        self.device_id = ''
        try:
            self._open(rate, seconds)
        except BaseException:
            self.close()
            raise

    def _open(self, rate, seconds):
        self.enumerator = c.c_void_p()
        _ole32().CoCreateInstance(ENUMERATOR, None, CLSCTX_INPROC_SERVER, IID_ENUMERATOR, c.byref(self.enumerator))
        device = self._default_device()
        try:
            self.device_id = self._id(device)
            self.client = c.c_void_p()
            _method(device, ACTIVATE, c.c_void_p, w.DWORD, c.c_void_p, POINTER)(
                IID_CLIENT, CLSCTX_INPROC_SERVER, None, c.byref(self.client))
        finally:
            _release(device)
        format_ = WAVEFORMATEX(1, 1, rate, rate * 2, 2, 16, 0)
        _method(self.client, INITIALIZE, c.c_int, w.DWORD, c.c_longlong, c.c_longlong, c.c_void_p, c.c_void_p)(
            SHARED, CONVERT, int(seconds * 1e7), 0, c.byref(format_), None)
        frames = c.c_uint32()
        _method(self.client, BUFFER_SIZE, c.POINTER(c.c_uint32))(c.byref(frames))
        self.frames = frames.value
        self.render = c.c_void_p()
        _method(self.client, SERVICE, c.c_void_p, POINTER)(IID_RENDER, c.byref(self.render))
        self._fill()
        _method(self.client, START)()

    def _default_device(self):
        device = c.c_void_p()
        _method(self.enumerator, DEFAULT_ENDPOINT, c.c_int, c.c_int, POINTER)(RENDER, CONSOLE, c.byref(device))
        return device

    @staticmethod
    def _id(device):
        text = c.c_void_p()
        _method(device, GET_ID, POINTER)(c.byref(text))
        try:
            return c.wstring_at(text.value)
        finally:
            _ole32().CoTaskMemFree(text)

    def padding(self):
        """Frames handed over and not played yet."""
        waiting = c.c_uint32()
        _method(self.client, PADDING, c.POINTER(c.c_uint32))(c.byref(waiting))
        return waiting.value

    def _fill(self):
        free = self.frames - self.padding()
        while free > 0:
            piece = self.samples[self.at:self.at + free * 2]
            count, room = len(piece) // 2, c.c_void_p()
            _method(self.render, GET_BUFFER, c.c_uint32, POINTER)(count, c.byref(room))
            c.memmove(room, piece, count * 2)
            _method(self.render, RELEASE_BUFFER, c.c_uint32, w.DWORD)(count, 0)
            self.at = (self.at + count * 2) % len(self.samples)
            free -= count

    def feed(self):
        """Fill it up. False: another device is the default one now. OSError: this one is gone (unplugged,
        switched off, taken by a program for itself, the audio service restarted)."""
        self._fill()
        device = self._default_device()
        try:
            return self._id(device) == self.device_id
        finally:
            _release(device)

    def close(self):
        client, render, enumerator = self.client, self.render, self.enumerator
        self.client = self.render = self.enumerator = None
        if client:
            try:
                _method(client, STOP)()
            except OSError:
                pass  # its device is gone already
        for pointer in (render, client, enumerator):
            _release(pointer)
