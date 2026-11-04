"""0.11.7 fix: changing the PV60's hold/toggle mode keeps the usage ledger in memory, so
usage not yet written to usage-pv60.json is not replaced by a stale copy.
No HID, microphone or network is touched."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge import secrets

try:
    from .core_fakes import make_core
    from .test_bridge import wait_for
except ImportError:
    from core_fakes import make_core
    from test_bridge import wait_for


class SelectDeviceLedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.runtime = self.base / 'runtime'
        original = secrets._store
        self.addCleanup(setattr, secrets, '_store', original)   # each core points it at its runtime/

    def test_pv60_mode_change_keeps_unsaved_usage(self):
        core = make_core(self.base)
        self.addCleanup(core.close)
        self.assertIn('selected', core.select_device('pv60', 'hold'))
        ledger = core.ledger
        core.ledger.completed()          # a finished session, not yet written
        core.ledger.audio({'audio_seconds': 12.0, 'speech_seconds': 9.0})
        self.assertIn('selected', core.select_device('pv60', 'toggle'))
        self.assertIs(core.ledger, ledger)
        self.assertEqual(core.ledger.data['totals']['sessions'], 1)
        self.assertEqual(core.mode, 'toggle')
        core.close()
        saved = json.loads((self.runtime / 'usage-pv60.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['totals']['sessions'], 1)
        self.assertEqual(saved['totals']['audio_seconds'], 12.0)

    def test_switching_device_still_uses_each_device_file(self):
        core = make_core(self.base)
        self.addCleanup(core.close)
        baseus = core.ledger
        baseus.completed()
        self.assertIn('selected', core.select_device('pv60', 'hold'))
        self.assertIsNot(core.ledger, baseus)
        self.assertEqual(core.ledger.path.name, 'usage-pv60.json')
        self.assertEqual(core.ledger.data['totals']['sessions'], 0)
        saved = json.loads((self.runtime / 'usage.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['totals']['sessions'], 1, 'the old device ledger was saved on the switch')
        self.assertIn('selected', core.select_device('baseus'))
        self.assertEqual(core.ledger.path.name, 'usage.json')
        self.assertEqual(core.ledger.data['totals']['sessions'], 1)

    def test_failed_save_keeps_the_old_controller_and_unsaved_usage_for_retry(self):
        core = make_core(self.base)
        self.addCleanup(core.close)
        ledger = core.ledger
        before = (core.preference, core.controller.device, core.mode, core.pv60_mode)
        ledger.completed()
        ledger.audio({'audio_seconds': 12.0, 'speech_seconds': 9.0})
        with patch.object(ledger, 'save', side_effect=OSError('disk full')):
            result = core.select_device('pv60', 'toggle')
        self.assertIn('error', result)
        self.assertIs(core.ledger, ledger)
        self.assertEqual((core.preference, core.controller.device, core.mode, core.pv60_mode), before)
        self.assertEqual(ledger.data['totals']['sessions'], 1)
        self.assertEqual(ledger.data['totals']['speech_seconds'], 9.0)
        self.assertIn('selected', core.select_device('pv60', 'toggle'))
        self.assertIn('selected', core.select_device('baseus'))
        self.assertEqual(core.ledger.data['totals']['sessions'], 1)
        self.assertEqual(core.ledger.data['totals']['audio_seconds'], 12.0)

    def test_rejected_switch_while_enabled_keeps_armed_duration_running(self):
        core = make_core(self.base)
        self.addCleanup(core.close)
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle' and core.ledger.phase == 'idle')
        ledger = core.ledger
        result = core.select_device('pv60', 'toggle')
        self.assertIn('error', result)
        self.assertIs(core.ledger, ledger)
        self.assertEqual(ledger.phase, 'idle')
        self.assertEqual(core.preference, core.controller.device)


if __name__ == '__main__':
    unittest.main()
