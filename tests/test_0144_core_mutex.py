"""Fail-closed singleton startup, with all runtime/device/process effects replaced."""
import ctypes
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import core_main
from bridge import protected_runtime


class CoreMutexTests(unittest.TestCase):
    def test_existing_denied_and_unknown_mutex_failures_never_construct_a_core(self):
        parent = Path(__file__).resolve().parents[1] / 'build/review-0.14.4'
        for handle, error in [(123, 183), (None, 5), (None, 8), (None, 0)]:
            with self.subTest(handle=handle, error=error):
                folder = str(parent / 'mutex-fixture-never-created')
                output = io.BytesIO()
                kernel = mock.Mock()
                kernel.CreateMutexW.return_value = handle
                with mock.patch.object(sys, 'argv', ['core_main.py', '--data', folder]), \
                        mock.patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO())), \
                        mock.patch.object(sys, 'stdout', SimpleNamespace(buffer=output)), \
                        mock.patch.object(protected_runtime, 'secure_startup', return_value=False), \
                        mock.patch.object(Path, 'mkdir'), \
                        mock.patch.object(ctypes, 'WinDLL', return_value=kernel), \
                        mock.patch.object(ctypes, 'get_last_error', return_value=error), \
                        mock.patch('bridge.core.Core') as core, \
                        mock.patch('bridge.backend.OpenLessBackend') as backend:
                    self.assertEqual(core_main.main(), 2)
                core.assert_not_called()
                backend.assert_not_called()
                self.assertIn(b'"event": "fatal"', output.getvalue())


if __name__ == '__main__':
    unittest.main()
