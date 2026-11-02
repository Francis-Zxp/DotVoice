"""Multi-presenter integration tests using fake audio and fake PV60 sessions."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.controller import Controller
from bridge.devices import get_profile

try:
    from .test_bridge import FakeBackend, FakeCapture, event, wait_for
    from .core_fakes import make_core
    from .test_pv60_standby import FakeClock, FakeSession
except ImportError:
    from test_bridge import FakeBackend, FakeCapture, event, wait_for
    from core_fakes import make_core
    from test_pv60_standby import FakeClock, FakeSession

class DeviceTests(unittest.TestCase):
    def setUp(self):
        FakeSession.instances = []
        FakeSession.auto_ready = True
        self.session_patch = patch('bridge.pv60.PV60Session', FakeSession)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.backend = FakeBackend()
        self.notified = []
        self.control = Controller(lambda *value: self.notified.append(value), self.backend, FakeCapture)
        self.addCleanup(self.control.close)

    def arm(self, device='pv60', mode='toggle'):
        self.control.select_device(device, mode)
        self.control.command('arm')
        wait_for(lambda: self.control.phase == 'idle' and (device != 'pv60' or self.control.pv60_ready))

    def complete(self):
        self.backend.incoming.put({'type': 'result', 'text': 'test'})
        wait_for(lambda: self.control.phase == 'idle')

    def desktop(self):
        # The system temp folder: nothing may land in the project's runtime/.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return make_core(Path(temp.name), self.backend, controller=self.control)

    def test_profile_selection_rejects_unknown_and_busy_states(self):
        with self.assertRaises(ValueError):
            get_profile('unknown')
        with self.assertRaises(ValueError):
            self.control.select_device('pv60', 'invalid')
        self.arm()
        with self.assertRaises(RuntimeError):
            self.control.select_device('baseus')
        self.backend.gate = threading.Event()
        FakeSession.instances[-1].press(True)
        wait_for(lambda: self.control.phase == 'starting')
        with self.assertRaises(RuntimeError):
            self.control.select_device('baseus')
        self.backend.gate.set()
        wait_for(lambda: self.control.phase == 'recording')
        with self.assertRaises(RuntimeError):
            self.control.select_device('baseus')
        FakeSession.instances[-1].press(True)  # 单击切换 (0.12: the only PV60 mode): the next press ends it
        FakeSession.instances[-1].press(False)
        wait_for(lambda: self.control.phase == 'processing')
        with self.assertRaises(RuntimeError):
            self.control.select_device('baseus')
        self.complete()
        self.control.command('disarm')
        wait_for(lambda: self.control.phase == 'disconnected')
        self.assertTrue(FakeSession.instances[-1].closed)
        self.control.select_device('baseus')
        self.assertEqual(self.control.device, 'baseus')

    def test_a_saved_pv60_hold_works_as_toggle_and_a_baseus_press_is_refused(self):
        # 0.12: 按住说话 is retired on the PV60 (its key's down and up arrive together): an older
        # 'hold' choice toggles, and the refused Baseus press is a 'refused' event, not BUSY_NOTICE.
        self.arm(mode='hold')
        session = FakeSession.instances[-1]
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        wait_for(lambda: self.control.phase == 'recording')
        session.press(False)  # the release that arrives with the press ends nothing
        self.control.on_hid(event(0x76))  # the Baseus pen stands by too, but this one records
        wait_for(lambda: any(kind == 'refused' for kind, _ in self.notified))
        refused = [value for kind, value in self.notified if kind == 'refused'][-1]
        self.assertEqual((refused['reason'], refused['owner']['model']), ('other_pen', 'pv60'))
        self.control._audio(b'\x01\x00' * 800)
        self.assertEqual(self.control.phase, 'recording')
        session.press(True)
        session.press(False)
        wait_for(lambda: self.control.phase == 'processing')
        session.press(True)  # Busy input must not start after this result.
        session.press(False)
        self.complete()
        self.assertEqual([w for w in session.writes if w[0] == 'on'], [('on', recording, 'key')],
                         'switched on once, by the HID thread at the press')
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(self.backend.calls.count('start'), 1)
        self.assertEqual(self.backend.calls.count('stop'), 1)

    def test_pv60_toggle_ignores_release_and_stops_on_next_press(self):
        self.arm(mode='toggle')
        session = FakeSession.instances[-1]
        session.press(True)
        wait_for(lambda: self.control.phase == 'recording')
        session.press(False)
        self.assertEqual(self.control.phase, 'recording')
        self.assertNotIn('stop', self.backend.calls)
        session.press(True)
        session.press(False)
        wait_for(lambda: self.control.phase == 'processing')
        self.assertEqual(self.backend.calls.count('start'), 1)
        self.assertEqual(self.backend.calls.count('stop'), 1)

    def test_switching_keeps_per_device_usage_separate(self):
        desktop = self.desktop()
        desktop.ledger.completed()
        desktop.ledger.completed()
        selected = desktop.select_device('pv60', 'toggle')
        self.assertNotIn('error', selected)
        self.assertEqual(selected['selected'], 'pv60')
        self.assertEqual(selected['usage']['totals']['sessions'], 0)
        desktop.ledger.completed()
        restored = desktop.select_device('baseus')
        self.assertNotIn('error', restored)
        self.assertEqual(restored['usage']['totals']['sessions'], 2)
        selected = desktop.select_device('pv60')
        self.assertEqual(selected['usage']['totals']['sessions'], 1)

    def test_usage_save_failure_cannot_split_selected_device_from_controller(self):
        desktop = self.desktop()
        desktop.ledger.completed()
        with patch.object(desktop.ledger, 'save', side_effect=OSError('disk full')):
            result = desktop.select_device('pv60')
        self.assertEqual(desktop.selected, self.control.device,
                         'UI and audio controller selected different devices')
        expected_file = 'usage.json' if desktop.selected == 'baseus' else 'usage-pv60.json'
        self.assertEqual(desktop.ledger.path.name, expected_file,
                         'Usage records belong to the previously selected device')
        if 'error' not in result:
            self.assertEqual(result['selected'], desktop.selected)

    def test_hid_close_failure_still_cancels_backend_and_prevents_second_session(self):
        clock = FakeClock()
        self.control.clock = clock
        self.arm()
        session = FakeSession.instances[-1]
        session.press(True)
        wait_for(lambda: self.control.phase == 'recording')
        session.close_error = True
        try:
            self.control.command('disarm')
            wait_for(lambda: self.control.phase == 'error')
            self.assertIn('cancel', self.backend.calls)
            self.assertIn('close', self.backend.calls)
            self.control.command('arm')
            wait_for(lambda: self.control.phase == 'idle')
            time.sleep(0.3)  # the standby tries to let the stuck session go, and cannot
            self.assertEqual(len(FakeSession.instances), 1,
                             'A second HID session replaced a worker that failed to close')
            self.assertIs(self.control.hardware, session)
            self.assertFalse(self.control.pv60_ready)
            session.close_error = False
            clock.advance(6)
            wait_for(lambda: len(FakeSession.instances) == 2 and self.control.pv60_ready)
            self.assertTrue(session.closed)
            self.assertEqual(self.backend.calls.count('start'), 1,
                             'Recovery replayed the interrupted recording')
        finally:
            session.close_error = False


if __name__ == '__main__':
    unittest.main()
