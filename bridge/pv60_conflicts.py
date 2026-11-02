"""Programs that also drive the Hanvon PV60 receiver's vendor interface (MI_05).

Asked only after the receiver could not be opened or did not answer the handshake, to name
the program to quit. Read-only: a process snapshot, image paths and version strings; no
process is opened for anything else, started or stopped.

Names: Remote Bridge Hub's installer and launcher (V60PenBridge, the older HanvonPenBridge,
the hub that runs a Hanvon worker) and the vendor's own app, DosMono penAI (pen.exe), from
the protocol notes of gxsj/hanwang-pv60-pen-hack.
"""
import ctypes
from ctypes import wintypes
import os
import sys

# Lower-case executable names; a trailing '*' matches a prefix.
BRIDGES = (('v60penbridge.exe', 'V60PenBridge'), ('hanvonpenbridge*', 'HanvonPenBridge'),
           ('remotebridgehub.exe', 'RemoteBridgeHub'))
OFFICIAL_EXE = 'pen.exe'
OFFICIAL = 'penAI（PV60 官方软件）'
VENDOR = ('dosmono', '双猴')
VERSION_KEYS = ('CompanyName', 'FileDescription', 'ProductName', 'LegalCopyright')
# DosMono's SDK inside penAI's install folder (resources\app is not packed).
SDK = (('resources', 'app', 'static', 'sdk', 'kwma_x64.dll'), ('resources', 'app', 'static', 'sdk', 'kwma_ia32.dll'))


def find(processes=None, inspect=None):
    """Display names of running programs that use the PV60 vendor interface (empty on failure).
    `processes`: [(pid, exe name)]; `inspect(pid)` -> (image path or None, {version string: value})."""
    try:
        processes = snapshot() if processes is None else processes
    except OSError:
        return []
    inspect = inspect or image_info
    names = {str(name).casefold() for _, name in processes}
    found = [label for pattern, label in BRIDGES if any(_matches(name, pattern) for name in names)]
    for pid, name in processes:
        if str(name).casefold() != OFFICIAL_EXE:
            continue
        try:
            if official(*inspect(pid)):
                found.append(OFFICIAL)
                break
        except (OSError, ValueError, TypeError):
            continue
    return found


def _matches(name, pattern):
    return name.startswith(pattern[:-1]) if pattern.endswith('*') else name == pattern


def official(path, strings):
    """pen.exe is a common name: it counts as DosMono's penAI by its version strings, or from a
    folder named like pen that holds the vendor SDK. The name alone never does."""
    text = ' '.join(str(value) for value in (strings or {}).values()).casefold()
    if any(mark in text for mark in VENDOR):
        return True
    if not path:
        return False
    folder = os.path.dirname(path)
    return 'pen' in os.path.basename(folder).casefold() and any(
        os.path.isfile(os.path.join(folder, *parts)) for parts in SDK)


class _Entry(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                ('szExeFile', wintypes.WCHAR * 260)]


def _kernel32():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)  # own instance: own prototypes
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ('Process32FirstW', 'Process32NextW'):
        getattr(kernel, name).argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))
        getattr(kernel, name).restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD))
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


def snapshot():
    """[(pid, exe name)] of running processes (Toolhelp; empty off Windows or on failure)."""
    if sys.platform != 'win32':
        return []
    kernel = _kernel32()
    handle = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not handle or handle == ctypes.c_void_p(-1).value:
        return []
    found = []
    try:
        entry = _Entry(dwSize=ctypes.sizeof(_Entry))
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            found.append((entry.th32ProcessID, entry.szExeFile))
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    return found


def image_info(pid):
    """(image path or None, {version string: value}) of one process; empty on any failure."""
    path = _image_path(pid)
    return path, (_version_strings(path) if path else {})


def _image_path(pid):
    if sys.platform != 'win32':
        return None
    kernel = _kernel32()
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value or None
    finally:
        kernel.CloseHandle(handle)


def _version_strings(path):
    try:
        version = ctypes.WinDLL('version')
        version.GetFileVersionInfoSizeW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
        version.GetFileVersionInfoW.restype = wintypes.BOOL
        version.VerQueryValueW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                           ctypes.POINTER(wintypes.UINT))
        version.VerQueryValueW.restype = wintypes.BOOL
        size = version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return {}
        data = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(path, 0, size, data):
            return {}
        pointer, length = ctypes.c_void_p(), wintypes.UINT()
        pairs = [(0x0409, 0x04B0), (0x0804, 0x04B0)]
        if version.VerQueryValueW(data, '\\VarFileInfo\\Translation', ctypes.byref(pointer),
                                  ctypes.byref(length)) and pointer.value and length.value >= 4:
            words = ctypes.cast(pointer, ctypes.POINTER(wintypes.WORD))
            pairs = [(words[i * 2], words[i * 2 + 1]) for i in range(min(length.value // 4, 4))] + pairs
        strings = {}
        for language, codepage in pairs:
            for key in VERSION_KEYS:
                if key in strings:
                    continue
                query = '\\StringFileInfo\\%04x%04x\\%s' % (language, codepage, key)
                if (version.VerQueryValueW(data, query, ctypes.byref(pointer), ctypes.byref(length))
                        and pointer.value and length.value):
                    value = ctypes.wstring_at(pointer.value, length.value).rstrip('\0').strip()
                    if value:
                        strings[key] = value
        return strings
    except (OSError, AttributeError, ValueError):
        return {}
