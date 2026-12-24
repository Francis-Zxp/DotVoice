"""Keep an elevated frozen core's import and helper paths inside its own payload."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys


def windows_directory():
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.WinDLL('kernel32', use_last_error=True).GetWindowsDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        return None
    return Path(buffer.value)


def process_is_elevated():
    from .elevation import own_status
    return own_status()['elevated']


def bundle_imports(executable, bundle, paths):
    expected = Path(executable).resolve().parent / '_internal'
    bundle = Path(bundle).resolve()
    if bundle != expected:
        raise RuntimeError('管理员核心的运行库目录无效，请重新加固管理员副本。')
    for value in paths:
        if not value or not Path(value).is_absolute() or not Path(value).resolve().is_relative_to(bundle):
            raise RuntimeError('管理员核心发现外部导入路径，已停止启动。')
    return list(paths)


def clean_environment(env, windows):
    for name in list(env):
        upper = name.upper()
        if (upper.startswith(('DOTVOICE_', 'PYTHON', '_PYI', 'PYINSTALLER', 'WEBVIEW2_', 'ELECTRON_',
                              'COR_', 'CORECLR_', 'COMPLUS_', 'DOTNET_', 'APPDOMAIN_MANAGER_'))
                or upper in ('VIRTUAL_ENV', 'APPINIT_DLLS', '__COMPAT_LAYER', 'NODE_OPTIONS', 'DEVPATH')):
            del env[name]
    system = windows / 'System32'
    env['PATH'] = str(system)
    env['SystemRoot'] = env['WINDIR'] = str(windows)
    env['PSModulePath'] = str(system / 'WindowsPowerShell' / 'v1.0' / 'Modules')


def restrict_dll_search(bundle):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.SetDefaultDllDirectories.argtypes = [ctypes.c_uint32]
    kernel.SetDefaultDllDirectories.restype = ctypes.c_int
    kernel.SetDllDirectoryW.argtypes = [ctypes.c_wchar_p]
    kernel.SetDllDirectoryW.restype = ctypes.c_int
    # Application, explicitly registered library directories and System32; never cwd/PATH.
    if not kernel.SetDefaultDllDirectories(0x200 | 0x400 | 0x800):
        raise OSError('无法保护管理员核心的 DLL 搜索路径。')
    if not kernel.SetDllDirectoryW(str(bundle) if bundle else ''):
        raise OSError('无法设置管理员核心的运行库目录。')


PROCESS_REDIRECTION_TRUST_POLICY = 16   # PROCESS_MITIGATION_POLICY: ProcessRedirectionTrustPolicy
ENFORCE_REDIRECTION_TRUST = 0x1         # PROCESS_MITIGATION_REDIRECTION_TRUST_POLICY.EnforceRedirectionTrust
NAME_SURROGATE = 0x20000000             # a reparse tag that points elsewhere: junction, symbolic link


class LinkedDataFolder(OSError):
    """The elevated core's data folder holds a junction or a symbolic link: it does not start."""


def redirection_guard():
    """Windows' RedirectionGuard: never follow a junction that a non-administrator made. The elevated
    core works in the user's own data folder, which any program of theirs may change. With a junction
    there (to \\RPC Control and its object-manager links), the core's writes and renames would land
    anywhere, as administrator, without a UAC prompt (0.14.12 had no such guard). True when it is on;
    False on a Windows without it (before Windows 11 22H2), where assert_plain_folders still stands."""
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        set_policy = kernel.SetProcessMitigationPolicy
    except (OSError, AttributeError):
        return False
    set_policy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    set_policy.restype = ctypes.c_int
    policy = ctypes.c_uint32(ENFORCE_REDIRECTION_TRUST)
    return bool(set_policy(PROCESS_REDIRECTION_TRUST_POLICY, ctypes.byref(policy), ctypes.sizeof(policy)))


def _linked(path):
    """A junction or symbolic link (not a cloud placeholder or another reparse point in place)."""
    try:
        return bool(getattr(os.lstat(path), 'st_reparse_tag', 0) & NAME_SURROGATE)
    except OSError:
        return False   # not there (yet): created by the core itself


def assert_plain_folders(data):
    """The elevated core's data folder, its runtime folder and what lies directly in them are real
    files and folders - no junction, no symbolic link. Raises LinkedDataFolder (the core then does
    not start, and says why) instead of writing through one."""
    data = Path(data)
    found = [data, data / 'runtime']
    for folder in found[:]:
        try:
            found += list(folder.iterdir()) if not _linked(folder) else []
        except OSError:
            pass
    for path in found:
        if _linked(path):
            raise LinkedDataFolder(
                f'点声的数据文件夹里有链接（{path}）。为安全起见，管理员核心不会经由链接读写文件，已停止启动。'
                '请把它换回普通文件夹，或在 设置 → 通用 里关闭“兼容管理员权限窗口”。')


def secure_startup():
    if not process_is_elevated():
        return False
    # First, before any file of the user's is touched. Said on stderr (the agent keeps it in
    # Temp\agent-core.log): an elevated process's policy cannot be read from outside.
    guarded = redirection_guard()
    print('[guard] RedirectionGuard ' + ('on' if guarded else 'unavailable on this Windows'), file=sys.stderr)
    windows = windows_directory()
    if windows is None:
        raise OSError('无法确定 Windows 目录，管理员核心已停止启动。')
    clean_environment(os.environ, windows)
    bundle = None
    if getattr(sys, 'frozen', False):
        bundle = Path(sys._MEIPASS)
        sys.path[:] = bundle_imports(sys.executable, bundle, sys.path)
    restrict_dll_search(bundle)
    return True


def guard_shell_methods(methods, core, *, elevated):
    if not elevated:
        return

    def open_diagnostics():
        if core.smoke:
            return {'error': '界面自检模式不打开文件夹。'}
        windows = windows_directory()
        if windows is None:
            return {'error': '无法打开文件夹：找不到 Windows 目录'}
        folder = core.diagnostics.folder
        try:
            folder.mkdir(parents=True, exist_ok=True)
            # Let the normal desktop shell open user files and load its own extensions.
            subprocess.Popen([str(windows / 'explorer.exe'), str(folder)],
                             creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as error:
            return {'error': f'无法打开文件夹：{error}'}
        return {'ok': True, 'path': str(folder)}

    methods['open_diagnostics'] = open_diagnostics
