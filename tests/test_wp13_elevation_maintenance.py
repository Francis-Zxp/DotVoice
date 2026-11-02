"""Maintenance pause regressions; every microphone, pen and backend is fake."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import inspect
import io
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest import mock

from bridge.controller import Controller
from bridge.core import Core
from bridge.elevation_maintenance import install_maintenance
from bridge.rpc import RpcServer
from tests.test_bridge import FakeBackend, FakeCapture, event, wait_for


class MaintenanceTests(unittest.TestCase):
    def make_core(self, armed=True, backend=None, before_arm=None, before_disarm=None):
        backend = backend or FakeBackend()
        control = Controller(lambda *args: None, backend, FakeCapture)
        self.addCleanup(control.close)
        if armed:
            control.command('arm')
            wait_for(lambda: control.phase == 'idle')
        core = SimpleNamespace(controller=control, emit=mock.Mock(), closed=threading.Event(),
                               _remember_armed=mock.Mock())

        def action(action, epoch=None):
            if action == 'arm' and before_arm is not None:
                before_arm()
            if action == 'disarm' and before_disarm is not None:
                before_disarm()
            core.epochs.append(epoch)
            control.command(action)
            return {'ok': True}

        core.epochs = []

        core._action = action
        core.action = lambda action: Core.action(core, action)
        methods = {'action': core.action}
        install_maintenance(methods, core)
        return core, control, partial(methods['elevation_maintenance'], token='test'), backend

    def test_stale_release_cannot_undo_a_newer_pause_after_failed_acquisition(self):
        core, control, maintain, _ = self.make_core()
        output = io.BytesIO()
        rpc = RpcServer(None, output, {'elevation_maintenance': maintain})
        self.addCleanup(rpc.pool.shutdown)

        def request(enabled, token):
            output.seek(0)
            output.truncate()
            rpc._call(1, 'elevation_maintenance', {'enabled': enabled, 'token': token})
            return json.loads(output.getvalue())

        with control.owner_lock:
            control.owner = control._new_owner('baseus', None)
        self.assertIn('error', request(True, 'failed'))
        with control.owner_lock:
            control.owner = None
        self.assertTrue(request(True, 'new')['result']['maintenance'])
        self.assertTrue(request(False, 'failed')['result']['maintenance'])
        self.assertIn('error', core.action('arm'))
        self.assertFalse(control.want_armed)
        self.assertFalse(request(False, 'new')['result']['maintenance'])

    def test_user_pause_already_in_flight_outlasts_maintenance(self):
        entered, resume = threading.Event(), threading.Event()

        def delayed():
            entered.set()
            self.assertTrue(resume.wait(2))

        core, control, maintain, _ = self.make_core(before_disarm=delayed)
        with ThreadPoolExecutor(max_workers=1) as pool:
            paused = pool.submit(core.action, 'disarm')
            self.assertTrue(entered.wait(2))
            try:
                maintain(True)
            finally:
                resume.set()
            self.assertTrue(paused.result(2)['ok'])
        self.assertFalse(maintain(False)['armed'])
        self.assertFalse(control.want_armed)
        core._remember_armed.assert_called_once_with(False)

    def test_user_pause_admitted_before_maintenance_does_not_rearm_while_pending(self):
        entered, resume = threading.Event(), threading.Event()

        def delayed():
            entered.set()
            self.assertTrue(resume.wait(2))

        core, control, maintain, _ = self.make_core(before_disarm=delayed)
        with ThreadPoolExecutor(max_workers=1) as pool:
            paused = pool.submit(core.action, 'disarm')
            self.assertTrue(entered.wait(2))
            try:
                maintain(True)
                self.assertFalse(maintain(False)['armed'])
            finally:
                resume.set()
            self.assertTrue(paused.result(2)['ok'])
        self.assertFalse(control.want_armed)

    def test_begin_acks_released_microphones_and_preserves_saved_armed(self):
        core, control, maintain, _ = self.make_core()
        answer = maintain(True)
        self.assertEqual(answer, {'maintenance': True, 'phase': 'disconnected', 'armed': False})
        self.assertIsNone(control.capture)
        self.assertTrue(control.abort.is_set())
        core._remember_armed.assert_not_called()
        core.emit.assert_any_call('notice', '正在维护管理员副本，语音输入已暂停。')
        released = maintain(False)
        self.assertFalse(released['maintenance'])
        self.assertTrue(released['armed'])
        core._remember_armed.assert_not_called()
        core.emit.assert_any_call('notice', '管理员副本维护已结束，已恢复语音输入。')

    def test_busy_or_reserved_session_is_refused_without_cancelling_it(self):
        _, control, maintain, backend = self.make_core()
        with control.owner_lock:
            control.owner = control._new_owner('baseus', None)
        owner = control.owner
        calls = list(backend.calls)
        with self.assertRaisesRegex(RuntimeError, '本段'):
            maintain(True)
        self.assertIs(control.owner, owner)
        self.assertTrue(control.want_armed)
        self.assertFalse(control.abort.is_set())
        self.assertEqual(backend.calls, calls)
        with control.owner_lock:
            control.owner = None
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        owner, calls = control.owner, list(backend.calls)
        with self.assertRaisesRegex(RuntimeError, '本段'):
            maintain(True)
        self.assertIs(control.owner, owner)
        self.assertEqual(control.phase, 'recording')
        self.assertEqual(backend.calls, calls)

    def test_pen_ui_arm_and_delayed_baseus_reservation_cannot_start_after_ack(self):
        core, control, maintain, backend = self.make_core()
        maintain(True)
        for action in ('arm', 'start'):
            self.assertIn('error', core.action(action))
        for action in ('arm', 'start', 'latch_start', 'start_note', 'latch_note', 'toggle'):
            with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, '维护'):
                control.command(action)
        control.on_hid(event(0x76))
        # A Baseus start that passed its abort check before maintenance also cannot reserve.
        self.assertIsNone(control._reserve(None, False))
        self.assertEqual(control._pv60_voice(control.pv60_epoch, True, 1), ('reject', 'paused'))
        self.assertIsNone(control.owner)
        self.assertNotIn('start', backend.calls)
        self.assertFalse(control.want_armed)
        core._remember_armed.assert_not_called()

    def test_failed_pause_releases_gate_and_restores_only_previously_armed_voice(self):
        for armed in (False, True):
            with self.subTest(armed=armed):
                core, control, maintain, _ = self.make_core(armed)
                with mock.patch.object(control, 'disarm_and_wait', side_effect=RuntimeError('pause timeout')):
                    with self.assertRaisesRegex(RuntimeError, 'pause timeout'):
                        maintain(True)
                self.assertEqual(control.want_armed, armed)
                self.assertTrue(core.action('arm')['ok'])
                core._remember_armed.assert_called_once_with(True)

    def test_cancel_preserves_an_already_paused_voice(self):
        core, control, maintain, _ = self.make_core(False)
        maintain(True)
        self.assertEqual(maintain(False), {'maintenance': False, 'phase': 'disconnected', 'armed': False})
        self.assertFalse(control.want_armed)
        core._remember_armed.assert_not_called()
        core.emit.assert_any_call('notice', '管理员副本维护已结束，语音输入保持暂停。')

    def test_duplicate_begin_cannot_release_the_first_gate(self):
        core, control, maintain, _ = self.make_core()
        maintain(True)
        with self.assertRaisesRegex(RuntimeError, '维护'):
            maintain(True)
        self.assertIn('error', core.action('arm'))
        self.assertFalse(control.want_armed)
        maintain(False)
        self.assertTrue(control.want_armed)

    def test_inflight_ui_arm_is_refused_without_persisting_it(self):
        entered, release = threading.Event(), threading.Event()

        def delayed():
            entered.set()
            self.assertTrue(release.wait(2))

        core, control, maintain, _ = self.make_core(False, before_arm=delayed)
        with ThreadPoolExecutor(max_workers=1) as pool:
            arm = pool.submit(core.action, 'arm')
            self.assertTrue(entered.wait(2))
            try:
                maintain(True)
            finally:
                release.set()
            self.assertIn('error', arm.result(2))
        self.assertFalse(control.want_armed)
        core._remember_armed.assert_not_called()

    def test_queued_arm_and_start_cannot_run_after_an_inflight_arm_finishes(self):
        entered, resume, pausing = threading.Event(), threading.Event(), threading.Event()

        class ConnectingBackend(FakeBackend):
            def connect(self):
                super().connect()
                entered.set()
                if not resume.wait(2):
                    raise RuntimeError('test connection was not released')

        core, control, maintain, backend = self.make_core(False, backend=ConnectingBackend())
        control.command('arm')
        self.assertTrue(entered.wait(2))
        control.command('start')
        control.command('arm')
        original_pause = control.disarm_and_wait

        def pause():
            self.assertFalse(control.want_armed)
            pausing.set()
            original_pause()

        with mock.patch.object(control, 'disarm_and_wait', side_effect=pause), \
                ThreadPoolExecutor(max_workers=1) as pool:
            begun = pool.submit(maintain, True)
            try:
                self.assertTrue(pausing.wait(2))
                self.assertIn('error', core.action('arm'))
            finally:
                resume.set()
            self.assertEqual(begun.result(2), {
                'maintenance': True, 'phase': 'disconnected', 'armed': False})
        self.assertIsNone(control.owner)
        self.assertNotIn('start', backend.calls)
        core._remember_armed.assert_not_called()

    def test_explicit_user_pause_during_maintenance_remains_paused_on_release(self):
        core, control, maintain, _ = self.make_core()
        maintain(True)
        self.assertTrue(core.action('disarm')['ok'])
        self.assertFalse(maintain(False)['armed'])
        self.assertFalse(control.want_armed)
        core._remember_armed.assert_called_once_with(False)

    def test_the_gate_takes_every_argument_of_what_it_replaces(self):
        # 0.14.0: Core._action gained `epoch` and this gate did not, so the voice never came
        # back on at start or after an engine swap (a TypeError in the restore-arm thread).
        core, control, _, _ = self.make_core(False)
        for wrapper, original in ((core._action, Core._action), (control.command, Controller.command),
                                  (control._reserve, Controller._reserve)):
            with self.subTest(original.__qualname__):
                self.assertEqual(list(inspect.signature(wrapper).parameters),
                                 list(inspect.signature(original).parameters)[1:])

    def test_automatic_arms_pass_the_gate_with_their_epoch(self):
        core, control, _, _ = self.make_core(False)
        Core._key_arm(core, remember=False, epoch=3)  # the restore at start, an engine swap's re-arm
        self.assertEqual(core.epochs, [3])
        wait_for(lambda: control.want_armed and control.phase == 'idle')
        core.emit.assert_not_called()
        core._remember_armed.assert_not_called()

    def test_core_startup_installs_the_gate_before_methods_and_start(self):
        text = (Path(__file__).parents[1] / 'core_main.py').read_text(encoding='utf-8')
        self.assertIn('install_maintenance(rpc.methods, core)', text)
        self.assertLess(text.index('install_maintenance(rpc.methods, core)'), text.index('core.start()'))
