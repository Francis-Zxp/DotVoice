"""OpenLess connect failures: the user sees 暂不可达, core.log gets the technical reason once."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import backend  # noqa: E402


class ConnectLogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pin = Path(folder.name) / 'pin.txt'
        self.pin.write_text('123456', encoding='utf-8')
        self.prefs = Path(folder.name) / 'preferences.json'
        self.prefs.write_text('{"remoteInputEnabled": true, "remoteInputPort": 8443}', encoding='utf-8')

    def test_the_reason_is_logged_once_per_change_and_never_the_pin(self):
        client = backend.OpenLessBackend(pin_file=self.pin, preferences_file=self.prefs)
        errors = [OSError('handshake eof'), OSError('handshake eof'), TimeoutError('timed out')]
        stderr = io.StringIO()
        with mock.patch.object(backend.websocket, 'create_connection', side_effect=errors), \
                mock.patch.object(sys, 'stderr', stderr):
            for _ in errors:
                with self.assertRaisesRegex(RuntimeError, '暂不可达'):
                    client.connect()
        lines = stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 2, 'the same reason is not repeated every retry')
        self.assertIn('OSError: handshake eof', lines[0])
        self.assertIn('TimeoutError: timed out', lines[1])
        self.assertNotIn('123456', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
