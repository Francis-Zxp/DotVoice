"""Put text on the Windows clipboard; the capsule window never takes focus.

The clipboard is opened for a hidden window of this thread: with no owner window, EmptyClipboard
leaves the clipboard without an owner and Windows documents that SetClipboardData then fails. The
text is copied into its global memory before the clipboard is opened, so a failure leaves what
was on the clipboard in place."""
import ctypes as c
from ctypes import wintypes as w
import time

CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
HWND_MESSAGE = -3
user32 = c.WinDLL('user32', use_last_error=True)
kernel32 = c.WinDLL('kernel32', use_last_error=True)
user32.OpenClipboard.argtypes = [w.HWND]
user32.OpenClipboard.restype = w.BOOL
user32.EmptyClipboard.restype = w.BOOL
user32.CloseClipboard.restype = w.BOOL
user32.SetClipboardData.argtypes = [w.UINT, w.HANDLE]
user32.SetClipboardData.restype = w.HANDLE
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
                                   w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.DestroyWindow.argtypes = [w.HWND]
kernel32.GlobalAlloc.argtypes = [w.UINT, c.c_size_t]
kernel32.GlobalAlloc.restype = w.HGLOBAL
kernel32.GlobalLock.argtypes = [w.HGLOBAL]
kernel32.GlobalLock.restype = c.c_void_p
kernel32.GlobalUnlock.argtypes = [w.HGLOBAL]
kernel32.GlobalFree.argtypes = [w.HGLOBAL]
kernel32.GlobalFree.restype = w.HGLOBAL


def _global_text(text):
    """The text as CF_UNICODETEXT global memory (the caller frees it unless the clipboard took it)."""
    data = c.create_unicode_buffer(text)
    size = c.sizeof(data)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        raise OSError('剪贴板内存不足')
    target = kernel32.GlobalLock(handle)
    if not target:
        kernel32.GlobalFree(handle)
        raise OSError('剪贴板内存不足')
    c.memmove(target, data, size)
    kernel32.GlobalUnlock(handle)
    return handle


def copy_text(text):
    if not isinstance(text, str) or len(text) > 1_000_000:
        raise ValueError('无法复制这段文字')
    handle = _global_text(text)
    # A message-only window of the predefined STATIC class: nothing to register, never shown.
    owner = user32.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
    if not owner:   # opened without one, the clipboard would be emptied and the text refused
        kernel32.GlobalFree(handle)
        raise OSError('复制失败，原来的剪贴板内容没有改动')
    try:
        for _ in range(10):  # another program may hold the clipboard briefly
            if user32.OpenClipboard(owner):
                break
            time.sleep(.03)
        else:
            kernel32.GlobalFree(handle)
            raise OSError('剪贴板正被其它程序占用，请稍后再试')
        try:
            if not user32.EmptyClipboard() or not user32.SetClipboardData(CF_UNICODETEXT, handle):
                kernel32.GlobalFree(handle)
                raise OSError('复制失败')
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(owner)
