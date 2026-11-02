"""core_main --check-tls: the build's self-test that the packaged core can make TLS contexts."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core_main  # noqa: E402


class CheckTlsTests(unittest.TestCase):
    def test_a_working_interpreter_passes(self):
        with mock.patch.object(sys, 'argv', ['core_main.py', '--check-tls']):
            self.assertEqual(core_main.main(), 0)

    def test_a_context_that_cannot_be_made_fails_the_build(self):
        # 0.11.9's first build: the interpreter's patched ssl.py looked for a .pem next to itself.
        with mock.patch('ssl.SSLContext.__new__', side_effect=FileNotFoundError(2, 'No such file or directory')):
            self.assertEqual(core_main._check_tls(), 1)


if __name__ == '__main__':
    unittest.main()
