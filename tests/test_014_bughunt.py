"""0.14 bug hunt (Codex, read-only): regressions for the core fixes."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from .test_bridge import FakeBackend, wait_for
    from .core_fakes import make_core
    from .test_wp2_core import FakeController
except ImportError:
    from test_bridge import FakeBackend, wait_for
    from core_fakes import make_core
    from test_wp2_core import FakeController


class BughuntCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.control = FakeController()
        self.core = make_core(Path(folder.name), events=[], sounds=[], controller=self.control)
        self.addCleanup(self.core.close)


class EngineSwapTests(BughuntCase):
    def test_a_pause_pressed_while_the_engine_swaps_is_not_undone(self):
        # The swap re-armed from its earlier snapshot after the user had paused.
        core, control = self.core, self.control
        control.want_armed, control.phase = True, 'idle'

        def disarm_and_wait(timeout=4):
            control.want_armed, control.phase = False, 'disconnected'
            core.action('disarm')  # 暂停, pressed while the swap waits for the release
        control.disarm_and_wait = disarm_and_wait
        self.assertIsNone(core._swap_backend(FakeBackend(), 'openless'))
        for thread in threading.enumerate():
            if thread.name == 'engine-arm':
                thread.join(3)
        self.assertNotIn('arm', [name for name, _ in control.commands])

    def test_without_a_pause_the_swap_still_comes_back_on(self):
        core, control = self.core, self.control
        control.want_armed, control.phase = True, 'idle'
        self.assertIsNone(core._swap_backend(FakeBackend(), 'openless'))
        for thread in threading.enumerate():
            if thread.name == 'engine-arm':
                thread.join(3)
        self.assertIn('arm', [name for name, _ in control.commands])


class CoexistRestoreTests(BughuntCase):
    def test_a_restoration_queued_before_coexist_went_off_again_does_nothing(self):
        core = self.core
        calls = []
        core.tidepool = SimpleNamespace(restore_presenter_pause=lambda: calls.append(1))
        core.prefs_set({'devices': {'coexist': False}})  # on, then off again, before the worker ran
        core._end_exclusive()
        self.assertEqual(calls, [])
        core.prefs_set({'devices': {'coexist': True}})  # its own worker hands the pause back
        wait_for(lambda: calls == [1])


if __name__ == '__main__':
    unittest.main()
