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


def secure_startup():
    if not process_is_elevated():
        return False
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
