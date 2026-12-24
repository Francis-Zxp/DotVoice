"""Observe only the Baseus receiver. Never suppress or inject input events.

The one exception to "only the receiver": while the keyboard hook runs (shortcut
guard or air-mouse remap), other keyboards' modifier keys (Shift/Ctrl/Alt/Win
up/down, never any other key) are passed to `on_foreign_key`, so the guard knows a
Ctrl+P or Shift+F5 typed on a real keyboard is not the pen's.

While the key probe runs (`observe_pv60`), the Hanvon PV60 receiver's own keyboard, mouse
buttons / wheel and media keys are reported too - read-only like everything here; its HID
device is never opened."""
import ctypes as c
from ctypes import wintypes as w
import struct
import threading
import time

VID_PID = "VID_ABC8&PID_CA08"
PV60_ID = "VID_0611&PID_3001"
CONSUMER_PAGE = 0x0C
RI_MOUSE_WHEEL, RI_MOUSE_HWHEEL = 0x0400, 0x0800
MODIFIER_VKS = frozenset((0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5))
RID_INPUT, RID_HEADER = 0x10000003, 0x10000005
WM_INPUT, WM_INPUT_DEVICE_CHANGE, WM_TIMER = 0xFF, 0xFE, 0x113
WM_APP_MOUSE, WM_APP_PV60 = 0x8001, 0x8002
RIDEV_REMOVE, RIDEV_PAGEONLY, RIDEV_INPUTSINK, RIDEV_DEVNOTIFY = 0x1, 0x20, 0x100, 0x2000
FALLBACK_SCAN_MS = 30000  # device changes arrive as WM_INPUT_DEVICE_CHANGE
# Nothing registered yet (no receiver at start): no WM_INPUT_DEVICE_CHANGE can arrive, so
# look this often instead. Enumeration is cheap.
EMPTY_SCAN_MS = 2000
ERROR_INSUFFICIENT_BUFFER = 122
user32 = c.WinDLL("user32", use_last_error=True)
kernel32 = c.WinDLL("kernel32", use_last_error=True)
LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WindowClass(c.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("extra", c.c_int),
                ("window_extra", c.c_int), ("instance", w.HINSTANCE),
                ("icon", w.HICON), ("cursor", w.HANDLE), ("background", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class RawDevice(c.Structure):
    _fields_ = [("handle", w.HANDLE), ("kind", w.DWORD)]


class Registration(c.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT),
                ("flags", w.DWORD), ("target", w.HWND)]


class Header(c.Structure):
    _fields_ = [("kind", w.DWORD), ("size", w.DWORD),
                ("device", w.HANDLE), ("param", w.WPARAM)]


class DeviceInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("kind", w.DWORD), ("data", w.DWORD * 6)]


user32.GetRawInputDeviceList.argtypes = [c.c_void_p, c.POINTER(w.UINT), w.UINT]
user32.GetRawInputDeviceInfoW.argtypes = [w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT)]
user32.GetRawInputData.argtypes = [w.HANDLE, w.UINT, c.c_void_p, c.POINTER(w.UINT), w.UINT]
# They return UINT: a failure is (UINT)-1, which the default c_int restype turns into -1.
user32.GetRawInputDeviceList.restype = user32.GetRawInputDeviceInfoW.restype = w.UINT
user32.GetRawInputData.restype = w.UINT
user32.RegisterRawInputDevices.argtypes = [c.POINTER(Registration), w.UINT, w.UINT]
user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [c.POINTER(WindowClass)]
user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                  c.c_int, c.c_int, c.c_int, c.c_int,
                                  w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p]
user32.CreateWindowExW.restype = w.HWND
user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DestroyWindow.argtypes = [w.HWND]
user32.UnregisterClassW.argtypes = [w.LPCWSTR, w.HINSTANCE]
user32.SetTimer.argtypes = [w.HWND, c.c_size_t, w.UINT, c.c_void_p]
kernel32.GetModuleHandleW.argtypes = [w.LPCWSTR]
kernel32.GetModuleHandleW.restype = w.HMODULE


def device_name(handle):
    size = w.UINT()
    if user32.GetRawInputDeviceInfoW(handle, 0x20000007, None, c.byref(size)) == 0xFFFFFFFF:
        return ""
    buf = c.create_unicode_buffer(size.value + 1)
    if user32.GetRawInputDeviceInfoW(handle, 0x20000007, buf, c.byref(size)) == 0xFFFFFFFF:
        return ""
    return buf.value.upper()


def devices(all_supported=False):
    # A device that arrives between the two calls (a receiver's HID collections arrive one
    # by one) fails the second with ERROR_INSUFFICIENT_BUFFER: count again. Never return
    # an empty list for a failed enumeration - that reads as "everything unplugged".
    for _ in range(3):
        count = w.UINT()
        user32.GetRawInputDeviceList(None, c.byref(count), c.sizeof(RawDevice))
        entries = (RawDevice * count.value)()
        result = user32.GetRawInputDeviceList(entries, c.byref(count), c.sizeof(RawDevice))
        if result != 0xFFFFFFFF:
            break
        error = c.get_last_error()
        if error != ERROR_INSUFFICIENT_BUFFER:
            raise c.WinError(error)
    else:
        raise c.WinError(ERROR_INSUFFICIENT_BUFFER)
    found = []
    for entry in entries[:result]:
        name = device_name(entry.handle)
        if VID_PID not in name and not (all_supported and 'VID_0611&PID_3001' in name):
            continue
        info = DeviceInfo(size=c.sizeof(DeviceInfo))
        size = w.UINT(c.sizeof(info))
        if user32.GetRawInputDeviceInfoW(entry.handle, 0x2000000B, c.byref(info), c.byref(size)) == 0xFFFFFFFF:
            continue  # the collection may have gone away since its name was read
        page, usage = (1, 2) if entry.kind == 0 else (1, 6)
        if entry.kind == 2:
            page, usage = info.data[3] & 0xFFFF, info.data[3] >> 16
        found.append({"handle": entry.handle, "path": name, "kind": entry.kind,
                      "page": page, "usage": usage})
    return found


def parse_mouse(data):
    """RAWMOUSE: usFlags, (pad), usButtonFlags, usButtonData, ulRawButtons, lLastX, lLastY."""
    if len(data) < 20:
        return None
    flags, buttons, _, _, dx, dy = struct.unpack_from('<H2xHHIii', data)
    return {'dx': dx, 'dy': dy, 'buttons': buttons, 'absolute': bool(flags & 1)}


def parse_keyboard(data):
    """RAWKEYBOARD: MakeCode, Flags, Reserved, VKey, Message. RI_KEY_BREAK = 1."""
    if len(data) < 12:
        return None
    make, flags, _, vk, message = struct.unpack_from('<HHHHI', data)
    return {'vk': vk, 'make': make, 'down': not flags & 1, 'message': message}


def pv60_events(kind, data):
    """Key probe: one PV60 raw input as events - keyboard edges, mouse buttons / wheel (movement
    is left out) and HID reports (its media keys)."""
    if kind == 0:
        if len(data) < 20:
            return []
        _, buttons, delta = struct.unpack_from('<H2xHh', data)
        if not buttons:
            return []
        event = {'kind': 0, 'buttons': buttons}
        if buttons & (RI_MOUSE_WHEEL | RI_MOUSE_HWHEEL):
            event['wheel'] = delta
        return [event]
    if kind == 1:
        key = parse_keyboard(data)
        return [{'kind': 1, 'vk': key['vk'], 'down': key['down']}] if key else []
    if kind == 2 and len(data) >= 8:
        unit, count = int.from_bytes(data[:4], 'little'), int.from_bytes(data[4:8], 'little')
        if not unit or 8 + unit * count > len(data):
            return []
        return [{'kind': 2, 'hex': data[8 + i * unit:8 + (i + 1) * unit].hex()} for i in range(count)]
    return []


class RawMonitor:
    def __init__(self, callback, error_callback=lambda message: None, devices_callback=None):
        self.callback, self.error_callback = callback, error_callback
        self.devices_callback = devices_callback
        self.hwnd = None
        self.window_class = None
        self.ready = threading.Event()
        self.thread = None
        self.paths = {}
        self.known = {}
        self.registered = set()
        self.mouse_handles = set()
        self.want_mouse = False
        self.mouse_registered = False
        self.on_foreign_key = None  # (vk, down) for other keyboards' modifiers; set by the core
        # Key probe (observe_pv60): the PV60 receiver's native input as {'kind', 'path', ...}.
        self.on_pv60 = None
        self.pv60_devices = []
        self.pv60_pages = {}       # PV60 HID collection handle -> usage page
        self.pv60_usages = set()   # registered for the probe alone (never a Baseus usage)
        self.probe_mouse = False   # the mouse registration is the probe's alone
        self.error = None

    def start(self):
        self.thread = threading.Thread(target=self._run, name="baseus-hid", daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("HID 监听器启动超时")
        if self.error:
            raise RuntimeError(self.error)

    def set_mouse(self, enabled):
        """Mouse raw input is registered only while the air-mouse remap needs it."""
        self.want_mouse = bool(enabled)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_MOUSE, 0, 0)

    def observe_pv60(self, callback):
        """Key probe on (callback) or off (None): the PV60 receiver's keyboard, mouse and media
        keys are reported read-only. Off, nothing is registered for it and nothing changes."""
        self.on_pv60 = callback
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_PV60, 0, 0)

    def _register_usage(self, page, usage, flags):
        """One usage, or (usage 0) a whole usage page, for this window. OSError: refused."""
        reg = Registration(page, usage, flags | (RIDEV_PAGEONLY if usage == 0 else 0), self.hwnd)
        if not user32.RegisterRawInputDevices(c.byref(reg), 1, c.sizeof(reg)):
            raise c.WinError(c.get_last_error())

    @staticmethod
    def _unregister_usage(page, usage):
        """Best effort: nothing for the user to do about a refusal, and the registration ends with
        its window. (Windows refuses to remove a whole page without its own flag: error 87.)"""
        reg = Registration(page, usage, RIDEV_REMOVE | (RIDEV_PAGEONLY if usage == 0 else 0), None)
        user32.RegisterRawInputDevices(c.byref(reg), 1, c.sizeof(reg))

    def _register(self):
        current = devices(all_supported=True)
        baseus = [d for d in current if VID_PID in d["path"]]
        self.paths = {d["handle"]: d["path"] for d in baseus}
        self.known = dict(self.paths)
        self.mouse_handles = {d["handle"] for d in baseus if d["kind"] == 0}
        # Raw Input is registered by usage, then filtered by receiver identity.
        # No RIDEV_NOLEGACY: native mouse/keyboard delivery remains intact.
        usages = {(d["page"], d["usage"]) for d in baseus if d["kind"] != 0}
        for page, usage in usages - self.registered:
            self._register_usage(page, usage, RIDEV_INPUTSINK | RIDEV_DEVNOTIFY)
            self.registered.add((page, usage))
            self.pv60_usages.discard((page, usage))
        self.pv60_devices = [d for d in current if PV60_ID in d["path"]]
        self.pv60_pages = {d["handle"]: d["page"] for d in self.pv60_devices if d["kind"] == 2}
        self._apply_pv60()
        self._apply_mouse()
        # The same timer id replaces the previous one: 30 s once a receiver is registered.
        user32.SetTimer(self.hwnd, 1, FALLBACK_SCAN_MS if self.registered else EMPTY_SCAN_MS, None)
        if self.devices_callback:
            self.devices_callback(current)

    def _apply_pv60(self):
        """Key probe: also register the PV60 keyboard and media-key collections (read-only, no
        RIDEV_NOLEGACY), and remove them again when it stops. Baseus usages are never touched."""
        wanted = set()
        if self.on_pv60 is not None:
            wanted = {(1, 6) if d["kind"] == 1 else (d["page"], d["usage"]) for d in self.pv60_devices
                      if d["kind"] == 1 or (d["kind"] == 2 and d["page"] == CONSUMER_PAGE)}
        wanted -= self.registered
        for page, usage in wanted - self.pv60_usages:
            self._register_usage(page, usage, RIDEV_INPUTSINK)
            self.pv60_usages.add((page, usage))
        for page, usage in self.pv60_usages - wanted:
            self._unregister_usage(page, usage)
            self.pv60_usages.remove((page, usage))

    def _apply_mouse(self):
        want = self.want_mouse and bool(self.mouse_handles)
        # The probe reads the PV60's mouse buttons too; the Baseus mouse stays unread unless
        # the air mouse wants it, exactly as before.
        probe = self.on_pv60 is not None and any(d["kind"] == 0 for d in self.pv60_devices)
        self.probe_mouse = probe and not want
        if (want or probe) and not self.mouse_registered:
            self._register_usage(1, 2, RIDEV_INPUTSINK | RIDEV_DEVNOTIFY)
            self.mouse_registered = True
        elif not (want or probe) and self.mouse_registered:
            self._unregister_usage(1, 2)
            self.mouse_registered = False

    def _input(self, raw_handle):
        # Header first: other keyboards/mice are rejected without copying data.
        header = Header()
        size = w.UINT(c.sizeof(Header))
        if user32.GetRawInputData(raw_handle, RID_HEADER, c.byref(header), c.byref(size),
                                  c.sizeof(Header)) == 0xFFFFFFFF:
            return
        path = self.known.get(header.device)
        if path is None:
            # Injected input has no device; unknown devices are looked up once.
            path = device_name(header.device) if header.device else ""
            if len(self.known) < 512:
                self.known[header.device] = path
        foreign = self.on_foreign_key
        if VID_PID not in path:
            observe = self.on_pv60
            if observe is not None and PV60_ID in path and (
                    header.kind != 2 or self.pv60_pages.get(header.device) == CONSUMER_PAGE):
                for event in pv60_events(header.kind, self._data(raw_handle)):
                    observe({**event, "path": path})
            if header.kind == 1 and foreign is not None and header.device:  # (injected input has no device)
                data = self._data(raw_handle)
                key = parse_keyboard(data) if data else None
                if key and key['vk'] in MODIFIER_VKS:
                    foreign(key['vk'], key['down'])
            return
        if header.kind == 0 and self.probe_mouse:
            return  # registered for the PV60 probe alone: the Baseus mouse stays unread
        data = self._data(raw_handle)
        if not data:
            return
        now = time.monotonic()
        if header.kind == 0:
            mouse = parse_mouse(data)
            if mouse:
                self.callback({"time": now, "path": path, "kind": 0, "hex": data.hex(), "mouse": mouse})
            return
        if header.kind == 1:
            key = parse_keyboard(data)
            if key:
                self.callback({"time": now, "path": path, "kind": 1, "hex": data.hex(), "keyboard": key})
            return
        if header.kind == 2 and len(data) >= 8:
            unit = int.from_bytes(data[:4], "little")
            count = int.from_bytes(data[4:8], "little")
            if not unit or 8 + unit * count > len(data):
                return
            reports = [data[8 + i * unit:8 + (i + 1) * unit] for i in range(count)]
        else:
            reports = [data]
        for report in reports:
            self.callback({"time": now, "path": path,
                           "kind": int(header.kind), "hex": report.hex()})

    @staticmethod
    def _data(raw_handle):
        size = w.UINT()
        user32.GetRawInputData(raw_handle, RID_INPUT, None, c.byref(size), c.sizeof(Header))
        if not size.value:
            return b''
        buf = c.create_string_buffer(size.value)
        result = user32.GetRawInputData(raw_handle, RID_INPUT, buf, c.byref(size), c.sizeof(Header))
        if result == 0xFFFFFFFF:
            return b''
        return buf.raw[c.sizeof(Header):result]

    def _run(self):
        instance = kernel32.GetModuleHandleW(None)
        class_name = "BaseusVoiceHid" + str(id(self))
        @WNDPROC
        def proc(hwnd, msg, wp, lp):
            try:
                if msg == WM_INPUT:
                    self._input(lp)
                elif msg in (WM_INPUT_DEVICE_CHANGE, WM_TIMER):
                    self._register()
                elif msg == WM_APP_MOUSE:
                    self._apply_mouse()
                elif msg == WM_APP_PV60:
                    self._register()
                elif msg == 0x10:
                    user32.PostQuitMessage(0)  # unregister the inputs before destroying their window
                    return 0
                elif msg == 2:
                    self.hwnd = None
                    user32.PostQuitMessage(0)
                    return 0
            except Exception as exc:
                self.error_callback(str(exc))
            return user32.DefWindowProcW(hwnd, msg, wp, lp)
        self._proc = proc
        wc = WindowClass(proc=proc, instance=instance, name=class_name)
        try:
            if not user32.RegisterClassW(c.byref(wc)):
                raise c.WinError(c.get_last_error())
            self.window_class = class_name
            self.hwnd = user32.CreateWindowExW(0, class_name, "", 0, 0, 0, 0, 0,
                                              w.HWND(-3), None, instance, None)
            if not self.hwnd:
                raise c.WinError(c.get_last_error())
            self._register()
            self.ready.set()
            message = w.MSG()
            while user32.GetMessageW(c.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(c.byref(message))
                user32.DispatchMessageW(c.byref(message))
        except Exception as exc:
            self.error = str(exc)
            self.error_callback(self.error)
        finally:
            for page, usage in self.registered | self.pv60_usages | ({(1, 2)} if self.mouse_registered else set()):
                self._unregister_usage(page, usage)
            self.registered.clear()
            self.pv60_usages.clear()
            self.mouse_registered = self.probe_mouse = False
            hwnd, self.hwnd = self.hwnd, None
            if hwnd:
                user32.DestroyWindow(hwnd)
            if self.window_class:  # (a class another monitor registered stays its own)
                user32.UnregisterClassW(self.window_class, instance)
                self.window_class = None
            self.ready.set()

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, 0x10, 0, 0)
        if self.thread:
            self.thread.join(3)
