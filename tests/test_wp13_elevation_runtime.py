"""Protected core startup and shell handoff; no real processes or system changes."""
import ctypes
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from bridge import elevation
from bridge import protected_runtime


class RuntimeTests(unittest.TestCase):
    def test_core_startup_passes_the_verified_status_and_guards_rpc(self):
        import core_main
        copy = {'task': 'ours', 'protection': 'current', 'pin': 'ok'}
        fake_core = mock.Mock()
        fake_core.methods.return_value = {'open_diagnostics': mock.Mock()}
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(sys, 'argv', ['core_main.py', '--smoke', '--data', folder,
                                                   '--administrator-copy-status', json.dumps(copy)]), \
                    mock.patch.object(sys, 'stdin', mock.MagicMock()), \
                    mock.patch.object(sys, 'stdout', mock.MagicMock()), \
                    mock.patch.object(protected_runtime, 'secure_startup', return_value=True) as secure, \
                    mock.patch.object(protected_runtime, 'guard_shell_methods') as guard, \
                    mock.patch('bridge.core.Core', return_value=fake_core), \
                    mock.patch('bridge.rpc.RpcServer') as rpc, \
                    mock.patch.object(ctypes, 'WinDLL'):
                self.assertEqual(core_main.main(), 0)
                secure.assert_called_once_with()
                guard.assert_called_once_with(rpc.return_value.methods, fake_core, elevated=True)
            with mock.patch.object(elevation, '_token_values', return_value=(True, 2)):
                self.assertEqual(elevation.own_status()['administrator_copy'], copy)
        finally:
            elevation.set_copy_status(None)

    def test_only_the_frozen_bundle_is_an_import_root(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / 'core'
            bundle = base / '_internal'
            bundle.mkdir(parents=True)
            allowed = [str(bundle / 'base_library.zip'), str(bundle)]
            self.assertEqual(protected_runtime.bundle_imports(base / 'dotvoice-core.exe', bundle, allowed), allowed)
            for unsafe in ['', str(Path(folder)), str(bundle / '..' / 'outside'), str(bundle) + '-other']:
                with self.subTest(unsafe=unsafe), self.assertRaises(RuntimeError):
                    protected_runtime.bundle_imports(base / 'dotvoice-core.exe', bundle, allowed + [unsafe])
            with self.assertRaises(RuntimeError):
                protected_runtime.bundle_imports(base / 'dotvoice-core.exe', Path(folder), allowed)

    def test_environment_cannot_redirect_interpreter_dlls_or_powershell(self):
        env = {'DOTVOICE_CORE': 'evil.exe', 'dotvoice_test': 'evil', 'PYTHONPATH': 'evil',
               '_PYI_APPLICATION_HOME_DIR': 'evil', 'PYINSTALLER_RESET_ENVIRONMENT': '1',
               'VIRTUAL_ENV': 'evil', 'WEBVIEW2_BROWSER_EXECUTABLE_FOLDER': 'evil',
               'COR_ENABLE_PROFILING': '1', 'COMPLUS_ZapDisable': '1', 'DOTNET_STARTUP_HOOKS': 'evil',
               'PSModulePath': 'evil', 'PATH': 'evil', 'APPDATA': 'data', 'OTHER': 'keep'}
        protected_runtime.clean_environment(env, Path('C:/Windows'))
        self.assertEqual(env['PATH'], str(Path('C:/Windows/System32')))
        self.assertIn('WindowsPowerShell', env['PSModulePath'])
        self.assertEqual(env['APPDATA'], 'data')
        self.assertEqual(env['OTHER'], 'keep')
        for key in ['DOTVOICE_CORE', 'dotvoice_test', 'PYTHONPATH', '_PYI_APPLICATION_HOME_DIR',
                    'PYINSTALLER_RESET_ENVIRONMENT', 'VIRTUAL_ENV', 'WEBVIEW2_BROWSER_EXECUTABLE_FOLDER',
                    'COR_ENABLE_PROFILING', 'COMPLUS_ZapDisable', 'DOTNET_STARTUP_HOOKS']:
            self.assertNotIn(key, env)

    def test_elevated_directory_open_uses_system_explorer(self):
        with tempfile.TemporaryDirectory() as folder:
            core = mock.Mock(smoke=False)
            core.diagnostics.folder = Path(folder) / 'recordings'
            original = mock.Mock()
            methods = {'open_diagnostics': original}
            with mock.patch.object(protected_runtime, 'windows_directory', return_value=Path('C:/Windows')), \
                    mock.patch.object(protected_runtime.subprocess, 'Popen') as popen:
                protected_runtime.guard_shell_methods(methods, core, elevated=True)
                result = methods['open_diagnostics']()
            self.assertTrue(result['ok'])
            self.assertEqual(popen.call_args.args[0], [str(Path('C:/Windows/explorer.exe')), str(core.diagnostics.folder)])
            original.assert_not_called()

    def test_smoke_and_missing_system_directory_never_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            core = mock.Mock(smoke=True)
            core.diagnostics.folder = Path(folder) / 'recordings'
            methods = {'open_diagnostics': mock.Mock()}
            with mock.patch.object(protected_runtime.subprocess, 'Popen') as popen, \
                    mock.patch.object(protected_runtime, 'windows_directory', return_value=None):
                protected_runtime.guard_shell_methods(methods, core, elevated=True)
                self.assertIn('error', methods['open_diagnostics']())
                core.smoke = False
                self.assertIn('error', methods['open_diagnostics']())
            popen.assert_not_called()
            self.assertFalse(core.diagnostics.folder.exists())

    def test_normal_runtime_is_unchanged(self):
        original = mock.Mock()
        methods = {'open_diagnostics': original}
        protected_runtime.guard_shell_methods(methods, mock.Mock(), elevated=False)
        self.assertIs(methods['open_diagnostics'], original)
        with mock.patch.object(protected_runtime, 'process_is_elevated', return_value=False), \
                mock.patch.object(protected_runtime, 'restrict_dll_search') as dlls:
            self.assertFalse(protected_runtime.secure_startup())
        dlls.assert_not_called()

    def test_elevated_startup_limits_imports_before_loading_application_modules(self):
        bundle = Path('C:/protected/core/_internal')
        paths = [str(bundle), str(bundle / 'base_library.zip')]
        env = {'PYTHONPATH': 'C:/evil', 'DOTVOICE_CORE': 'C:/evil.exe'}
        with mock.patch.object(protected_runtime, 'process_is_elevated', return_value=True), \
                mock.patch.object(protected_runtime, 'windows_directory', return_value=Path('C:/Windows')), \
                mock.patch.object(protected_runtime.os, 'environ', env), \
                mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, '_MEIPASS', str(bundle), create=True), \
                mock.patch.object(sys, 'executable', 'C:/protected/core/dotvoice-core.exe'), \
                mock.patch.object(sys, 'path', paths), \
                mock.patch.object(protected_runtime, 'redirection_guard') as guard, \
                mock.patch.object(protected_runtime, 'restrict_dll_search') as dlls:
            self.assertTrue(protected_runtime.secure_startup())
            guard.assert_called_once_with()  # the real one stays on for the rest of this test process
            self.assertEqual(sys.path, paths)
            self.assertNotIn('PYTHONPATH', env)
            self.assertNotIn('DOTVOICE_CORE', env)
            dlls.assert_called_once_with(bundle)

    def test_elevated_startup_stops_when_windows_directory_is_unknown(self):
        with mock.patch.object(protected_runtime, 'process_is_elevated', return_value=True), \
                mock.patch.object(protected_runtime, 'windows_directory', return_value=None), \
                mock.patch.object(protected_runtime, 'restrict_dll_search') as dlls, \
                self.assertRaises(OSError):
            protected_runtime.secure_startup()
        dlls.assert_not_called()

    def test_dll_search_failure_is_closed(self):
        kernel = mock.Mock()
        kernel.SetDefaultDllDirectories.return_value = 0
        with mock.patch.object(ctypes, 'WinDLL', return_value=kernel), self.assertRaises(OSError):
            protected_runtime.restrict_dll_search(Path('C:/protected/core/_internal'))
        kernel.SetDllDirectoryW.assert_not_called()

    def test_python_status_preserves_the_shells_verified_copy_status(self):
        status = {'task': 'ours', 'protection': 'stale', 'pin': 'ok',
                  'protected_version': '0.12.0', 'source_version': '0.13.0',
                  'source_verified': True, 'refresh_available': True, 'ignored': 'value'}
        try:
            elevation.set_copy_status(status)
            with mock.patch.object(elevation, '_token_values', return_value=(True, 2)):
                own = elevation.own_status()
            self.assertEqual(own['administrator_copy']['protection'], 'stale')
            self.assertEqual(own['administrator_copy']['pin'], 'ok')
            self.assertNotIn('ignored', own['administrator_copy'])
            own['administrator_copy']['pin'] = 'tampered'
            with mock.patch.object(elevation, '_token_values', return_value=(True, 2)):
                self.assertEqual(elevation.own_status()['administrator_copy']['pin'], 'ok')
        finally:
            elevation.set_copy_status(None)


if __name__ == '__main__':
    unittest.main()
