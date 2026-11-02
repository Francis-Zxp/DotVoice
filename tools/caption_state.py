"""Read-only look at DotVoice's main window frame: version, style, maximised state and the caption
buttons DWM keeps for it. With OUT.png, also saves the screen at its top right, but only when every
sampled point there really belongs to a DotVoice window, so nothing else on the screen is read.

    python tools/caption_state.py [OUT.png]
"""
import ctypes as c
import ctypes.wintypes as w
from pathlib import Path
import struct
import subprocess
import sys
import zlib

user32 = c.WinDLL('user32')
gdi32 = c.WinDLL('gdi32')
dwm = c.WinDLL('dwmapi')
kernel32 = c.WinDLL('kernel32')
user32.SetProcessDpiAwarenessContext(c.c_void_p(-4))  # per-monitor v2: physical pixels
user32.GetWindowLongPtrW.restype = c.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [w.HWND, c.c_int]
user32.GetWindowRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
user32.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
user32.IsZoomed.argtypes = [w.HWND]
user32.IsWindowVisible.argtypes = [w.HWND]
user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
user32.WindowFromPoint.argtypes = [w.POINT]
user32.WindowFromPoint.restype = w.HWND
user32.GetAncestor.argtypes = [w.HWND, c.c_uint]
user32.GetAncestor.restype = w.HWND
user32.GetForegroundWindow.restype = w.HWND
user32.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
user32.MonitorFromWindow.restype = w.HMONITOR
user32.GetMonitorInfoW.argtypes = [w.HMONITOR, c.c_void_p]
user32.GetDC.argtypes = [w.HWND]
user32.GetDC.restype = w.HDC
user32.ReleaseDC.argtypes = [w.HWND, w.HDC]
gdi32.CreateCompatibleDC.argtypes = [w.HDC]
gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateCompatibleBitmap.argtypes = [w.HDC, c.c_int, c.c_int]
gdi32.CreateCompatibleBitmap.restype = w.HBITMAP
gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
gdi32.BitBlt.argtypes = [w.HDC, c.c_int, c.c_int, c.c_int, c.c_int, w.HDC, c.c_int, c.c_int, w.DWORD]
gdi32.GetDIBits.argtypes = [w.HDC, w.HBITMAP, c.c_uint, c.c_uint, c.c_void_p, c.c_void_p, c.c_uint]
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
gdi32.DeleteDC.argtypes = [w.HDC]
dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, c.c_void_p, w.DWORD]
dwm.DwmGetWindowAttribute.restype = c.c_long

STYLES = {0x00C00000: 'WS_CAPTION', 0x00080000: 'WS_SYSMENU', 0x00040000: 'WS_THICKFRAME',
          0x00020000: 'WS_MINIMIZEBOX', 0x00010000: 'WS_MAXIMIZEBOX', 0x01000000: 'WS_MAXIMIZE'}
DWMWA_CAPTION_BUTTON_BOUNDS, DWMWA_SYSTEMBACKDROP_TYPE = 5, 38
WIDTH, HEIGHT = 460, 90


class MONITORINFO(c.Structure):
    _fields_ = [('cbSize', w.DWORD), ('rcMonitor', w.RECT), ('rcWork', w.RECT), ('dwFlags', w.DWORD)]


def dotvoice_pids():
    out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq DotVoice.exe', '/FO', 'CSV', '/NH'],
                         capture_output=True, text=True).stdout
    return {int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"DotVoice.exe"')}


def pid_of(hwnd):
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, c.byref(pid))
    return pid.value


def image_of(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return '(no access)'
    try:
        size = w.DWORD(32768)
        path = c.create_unicode_buffer(size.value)
        return path.value if kernel32.QueryFullProcessImageNameW(handle, 0, path, c.byref(size)) else '?'
    finally:
        kernel32.CloseHandle(handle)


def main_windows(pids):
    found = []
    proc = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def visit(hwnd, _):
        title = c.create_unicode_buffer(128)
        user32.GetWindowTextW(hwnd, title, 128)
        if pid_of(hwnd) in pids and user32.IsWindowVisible(hwnd) and title.value == '点声 DotVoice':
            found.append(hwnd)
        return True
    user32.EnumWindows(proc(visit), 0)
    return found


def png(path, width, height, bgra):
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        line = bgra[y * width * 4:(y + 1) * width * 4]
        rows += bytes(v for x in range(width) for v in (line[x * 4 + 2], line[x * 4 + 1], line[x * 4]))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(bytes(rows))) + chunk(b'IEND', b''))


def save_top_right(hwnd, rect, path, pids):
    info = MONITORINFO()
    info.cbSize = c.sizeof(info)
    user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), c.byref(info))
    right = min(rect.right, info.rcWork.right) if user32.IsZoomed(hwnd) else rect.right
    top = max(rect.top, info.rcWork.top) if user32.IsZoomed(hwnd) else rect.top
    left = right - WIDTH
    for x in range(left + 2, right, 40):
        for y in range(top + 2, top + HEIGHT, 20):
            owner = user32.GetAncestor(user32.WindowFromPoint(w.POINT(x, y)), 2)  # GA_ROOT
            if pid_of(owner) not in pids:
                print(f'  not captured: another window covers ({x},{y})')
                return
    screen = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, WIDTH, HEIGHT)
    gdi32.SelectObject(mem, bitmap)
    gdi32.BitBlt(mem, 0, 0, WIDTH, HEIGHT, screen, left, top, 0x00CC0020 | 0x40000000)  # SRCCOPY | CAPTUREBLT
    header = c.create_string_buffer(struct.pack('<IiiHHIIiiII', 40, WIDTH, -HEIGHT, 1, 32, 0, 0, 0, 0, 0, 0))
    pixels = c.create_string_buffer(WIDTH * HEIGHT * 4)
    gdi32.GetDIBits(mem, bitmap, 0, HEIGHT, pixels, header, 0)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(None, screen)
    png(path, WIDTH, HEIGHT, pixels.raw)
    print(f'  saved {path}')


def main():
    pids = dotvoice_pids()
    windows = main_windows(pids)
    print(f'DotVoice processes: {sorted(pids)}; main windows: {len(windows)}')
    for hwnd in windows:
        style = user32.GetWindowLongPtrW(hwnd, -16) & 0xFFFFFFFF
        rect, buttons, backdrop = w.RECT(), w.RECT(), c.c_int()
        user32.GetWindowRect(hwnd, c.byref(rect))
        dwm.DwmGetWindowAttribute(hwnd, DWMWA_CAPTION_BUTTON_BOUNDS, c.byref(buttons), c.sizeof(buttons))
        dwm.DwmGetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, c.byref(backdrop), 4)
        names = [name for bit, name in STYLES.items() if style & bit == bit]
        print(f'hwnd={int(hwnd):#x} pid={pid_of(hwnd)} image={image_of(pid_of(hwnd))}')
        print(f'  style={style:#010x} {names}')
        print(f'  maximised={bool(user32.IsZoomed(hwnd))} foreground={user32.GetForegroundWindow() == hwnd} '
              f'backdrop={backdrop.value} rect=({rect.left},{rect.top},{rect.right},{rect.bottom}) '
              f'caption_buttons=({buttons.left},{buttons.top},{buttons.right},{buttons.bottom}) '
              f'width={buttons.right - buttons.left}')
        if len(sys.argv) > 1:
            save_top_right(hwnd, rect, Path(sys.argv[1]), pids)


if __name__ == '__main__':
    main()
