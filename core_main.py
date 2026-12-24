"""DotVoice core process. Started by the Tauri shell with piped stdio."""
import argparse
import ctypes as c
import json
import os
from pathlib import Path
import sys
import traceback


def _log_dir():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'DotVoice'


def _check_tls():
    """Build self-test (build.ps1): the packaged core can create TLS contexts - OpenLess, the cloud
    engines and the update check all need one. 0.11.9's first build could not (its interpreter's
    ssl.py loads a data file that was not packaged), so nothing could connect."""
    import ssl
    try:
        ssl.create_default_context()
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception as exc:
        print(f'TLS self-test failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(f'TLS self-test ok ({ssl.OPENSSL_VERSION})', file=sys.stderr)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', help='folder that contains (or will contain) runtime/')
    parser.add_argument('--smoke', action='store_true', help='no microphone, HID or device changes')
    parser.add_argument('--check-tls', action='store_true', help='build self-test: can TLS contexts be made')
    parser.add_argument('--administrator-copy-status', help=argparse.SUPPRESS)
    args = parser.parse_args()
    from bridge.protected_runtime import guard_shell_methods, secure_startup
    elevated = secure_startup()
    if args.administrator_copy_status:
        from bridge.elevation import set_copy_status
        set_copy_status(json.loads(args.administrator_copy_status))
    if args.check_tls:
        return _check_tls()
    reader, writer = sys.stdin.buffer, sys.stdout.buffer
    # Anything printed by a library must not corrupt the protocol stream.
    sys.stdout = sys.stderr

    base = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).parent
    if args.data:
        data = Path(args.data)
    elif getattr(sys, 'frozen', False) and (base.parent / 'installed.json').exists():
        data = _log_dir()
    else:
        data = base.parent if getattr(sys, 'frozen', False) else base
    if elevated:
        # The user's own folder: never written through a link by an administrator (protected_runtime).
        from bridge.protected_runtime import assert_plain_folders
        assert_plain_folders(data)
    data.mkdir(parents=True, exist_ok=True)

    from bridge.backend import OpenLessBackend, elevated_target
    from bridge.core import Core
    from bridge.elevation_maintenance import install_maintenance
    from bridge.rpc import RpcServer

    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = c.c_void_p
    mutex = None
    if not args.smoke:
        mutex = kernel.CreateMutexW(None, False, 'Local\\DotVoice-core')
        error = c.get_last_error()
        # Existing, denied, or unknown failure: never assume another core may be started.
        if error == 183 or not mutex:
            writer.write(json.dumps({'event': 'fatal', 'data': '另一个点声核心正在运行'},
                                    ensure_ascii=False).encode('utf-8') + b'\n')
            writer.flush()
            return 2

    config_path = (base.parent if getattr(sys, 'frozen', False) else base) / 'config.json'
    config = json.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else {}
    if config.get('backend', 'openless') != 'openless':
        raise RuntimeError('此版本只实现了 OpenLess 后端')

    rpc = RpcServer(reader, writer)
    # elevated_target: text OpenLess cannot type into an administrator window is typed by an
    # elevated DotVoice or kept as not typed (B38); the backend only asks when given the probe.
    openless = OpenLessBackend(config.get('openless_url', 'wss://127.0.0.1:8443/ws'),
                               target_probe=elevated_target)
    core = Core(data, openless, rpc.emit, smoke=args.smoke)
    rpc.methods = core.methods()
    install_maintenance(rpc.methods, core)
    guard_shell_methods(rpc.methods, core, elevated=elevated)
    try:
        core.start()
        rpc.emit('ready', core.snapshot())
        rpc.serve()
    finally:
        core.close()
        if mutex:
            kernel.CloseHandle(c.c_void_p(mutex))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as error:
        message = '点声核心未能启动'
        try:
            folder = _log_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'core-error.log').write_text(traceback.format_exc(), encoding='utf-8')
            message += '，诊断记录：' + str(folder / 'core-error.log')
        except OSError:
            pass   # (a linked folder the elevated core refuses): the reason still goes out below
        if type(error).__name__ == 'LinkedDataFolder':
            message = str(error)
        try:
            sys.__stdout__.buffer.write(json.dumps({'event': 'fatal', 'data': message},
                                                   ensure_ascii=False).encode('utf-8') + b'\n')
            sys.__stdout__.buffer.flush()
        except Exception:
            pass
        sys.exit(1)
