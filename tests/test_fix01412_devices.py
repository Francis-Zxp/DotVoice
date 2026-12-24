"""DotVoice 0.14.12 preference recovery and device regressions. Uses fake input and audio."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from bridge import airmouse, audio, keymap, prefs, rawinput
from bridge.keymap import Keymap, SLOTS
from tests import test_pen_keys as pen_keys
from tests.test_detail_engines_audio import FakeWinMM
from tests.test_fix0117_g3_input_files import FakeRawUser32, RECEIVER
from tests.test_pv60 import SessionHelpers
from tests.test_pv60_integration import BASEUS, PV60, Recorder


class Z1PrefsRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'prefs.json'
        self.recovered = self.path.with_name(prefs.RECOVERED)
        self.original = prefs.Preferences(self.path).update({
            'engine': {'kind': 'volc', 'polish': {'model': 'my-model', 'prompt': 'my prompt'}},
            'setup': {'done': False}, 'sounds': {'volume': 'high'},
            'overlay': {'positions': {'monitor A': {'x': 10, 'y': 20}}},
        })
        os.utime(self.path, (1_700_000_000, 1_700_000_000))

    def busy(self):
        read = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == self.path:
                raise PermissionError(32, 'sharing violation')
            return read(path, *args, **kwargs)

        with patch.object(Path, 'read_text', read_text), patch.object(prefs, 'READ_RETRY', 0):
            return prefs.Preferences(self.path)

    def test_deferred_and_explicit_default_edits_accumulate_across_busy_starts(self):
        expected = self.original
        first = self.busy()
        first.update({'appearance': {'theme': 'dark'}}, persist=False)
        self.assertFalse(self.recovered.exists())
        first.save()
        second = self.busy()
        self.assertEqual(second.get('appearance', 'theme'), 'dark')
        self.assertEqual(second.get('engine', 'kind'), 'openless')
        second.update({'sounds': {'volume': 'medium'}, 'overlay': {'positions': {}}})
        expected['appearance']['theme'] = 'dark'
        expected['sounds']['volume'] = 'medium'
        expected['overlay']['positions'] = {}
        self.assertEqual(set(second.get()), set(prefs.DEFAULTS))
        self.assertEqual(set(second.snapshot()), set(prefs.DEFAULTS))
        self.assertEqual(prefs.Preferences(self.path).snapshot(), expected)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), expected)

    def test_old_copy_only_contributes_nondefault_values(self):
        snapshot = self.busy().snapshot()
        snapshot['appearance']['theme'] = 'light'
        self.recovered.write_text(json.dumps(snapshot), encoding='utf-8')
        self.original['appearance']['theme'] = 'light'
        self.assertEqual(prefs.Preferences(self.path).snapshot(), self.original)

    def test_a_failed_update_never_adds_its_leaf_to_the_next_save(self):
        busy = self.busy()
        with patch.object(busy, '_write', side_effect=OSError), self.assertRaises(OSError):
            busy.update({'engine': {'kind': 'openless'}})
        with self.assertRaises(ValueError):
            busy.update({'engine': {'kind': 'openless'}, 'invalid': 1}, persist=False)
        busy.save()
        self.assertEqual(prefs.Preferences(self.path).snapshot(), self.original)

    def test_an_earlier_backup_survives_when_another_copy_is_retired(self):
        self.recovered.write_text('{"mode":"notes"}', encoding='utf-8')
        archived = self.recovered.with_suffix('.json.bak')
        archived.write_text('first archive', encoding='utf-8')
        prefs.Preferences(self.path)
        self.assertEqual(archived.read_text(encoding='utf-8'), 'first archive')
        self.assertFalse(self.recovered.exists())
        backups = [p.read_text(encoding='utf-8') for p in self.path.parent.glob('*.bak')]
        self.assertCountEqual(backups, ['first archive', '{"mode":"notes"}'])

    def test_damaged_original_keeps_using_the_whole_recovered_copy(self):
        self.path.write_text('{', encoding='utf-8')
        broken = prefs.Preferences(self.path)
        broken.update({'appearance': {'theme': 'dark'}})
        self.assertIn('已损坏', broken.warning)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{')
        self.assertEqual(prefs.Preferences(self.path).snapshot(), broken.snapshot())
        self.path.write_text(json.dumps(self.original), encoding='utf-8')
        os.utime(self.path, (1_700_000_000, 1_700_000_000))
        self.assertEqual(prefs.Preferences(self.path).snapshot(), broken.snapshot())


class Z1BusyRecoveryCopyTests(unittest.TestCase):
    def test_a_newer_busy_copy_waits_for_a_readable_start_before_retirement(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'prefs.json'
            prefs.Preferences(path).update({'engine': {'kind': 'volc'}})
            os.utime(path, (1_700_000_000, 1_700_000_000))
            recovered = path.with_name(prefs.RECOVERED)
            recovered.write_text(json.dumps({'appearance': {'theme': 'dark'},
                                             prefs.RECOVERY_FIELDS: ['appearance.theme']}), encoding='utf-8')
            read = Path.read_text

            def busy_copy(file, *args, **kwargs):
                if file == recovered:
                    raise PermissionError(32, 'sharing violation')
                return read(file, *args, **kwargs)

            with patch.object(Path, 'read_text', busy_copy):
                self.assertEqual(prefs.Preferences(path).get('appearance', 'theme'), 'system')
            self.assertTrue(recovered.exists())
            retried = prefs.Preferences(path)
            self.assertEqual(retried.get('appearance', 'theme'), 'dark')
            self.assertEqual(retried.get('engine', 'kind'), 'volc')
            self.assertFalse(recovered.exists())


class Z1BothPrefsBusyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'prefs.json'
        self.recovered = self.path.with_name(prefs.RECOVERED)
        prefs.Preferences(self.path).update({'engine': {'kind': 'volc'}})
        os.utime(self.path, (1_700_000_000, 1_700_000_000))
        self.recovered.write_text(json.dumps({
            'appearance': {'theme': 'dark', 'reduced_motion': True}, 'sounds': {'volume': 'low'},
            prefs.RECOVERY_FIELDS: ['appearance.theme', 'sounds.volume'],
        }), encoding='utf-8')
        with patch.object(Path, 'read_text', side_effect=PermissionError(32, 'busy')), \
                patch.object(prefs, 'READ_RETRY', 0):
            self.busy = prefs.Preferences(self.path)

    def test_still_busy_preserves_the_copy_and_deferred_edits_win_after_unlock(self):
        before = self.recovered.read_bytes()
        self.busy.update({'appearance': {'theme': 'light'}}, persist=False)
        with patch.object(Path, 'read_text', side_effect=PermissionError(32, 'busy')):
            with self.assertRaises(OSError):
                self.busy.save()
            with self.assertRaises(OSError):
                self.busy.update({'mode': 'notes'})
        self.assertEqual(self.recovered.read_bytes(), before)
        self.assertEqual(self.busy.get('mode'), 'input')
        self.busy.save()
        self.assertTrue(self.busy.get('appearance', 'reduced_motion'))
        restored = prefs.Preferences(self.path)
        self.assertEqual(restored.get('appearance', 'theme'), 'light')
        self.assertEqual(restored.get('sounds', 'volume'), 'low')
        self.assertFalse(restored.get('appearance', 'reduced_motion'))
        self.assertEqual(restored.get('engine', 'kind'), 'volc')

    def test_persisting_update_uses_the_reread_snapshot_before_applying_its_patch(self):
        self.busy.update({'mode': 'notes'}, persist=False)
        snapshot = self.busy.update({'sounds': {'volume': 'medium'}})
        self.assertEqual(snapshot['appearance']['theme'], 'dark')
        restored = prefs.Preferences(self.path)
        self.assertEqual(restored.get('mode'), 'notes')
        self.assertEqual(restored.get('sounds', 'volume'), 'medium')
        self.assertEqual(restored.get('appearance', 'theme'), 'dark')
        self.assertEqual(restored.get('engine', 'kind'), 'volc')

    def test_a_removed_busy_copy_can_be_created_again(self):
        self.recovered.unlink()
        self.busy.update({'mode': 'notes'})
        self.assertEqual(prefs.Preferences(self.path).get('mode'), 'notes')


class Z2FixedVendorKeys(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'bindings.json'
        self.progress = []
        self.keys = Keymap(self.path, self.progress.append)

    def test_learning_reports_fixed_key_then_same_slot_accepts_a_working_key(self):
        for code, reason in ((0x6b, '③'), (0x71, '⑤')):
            with self.subTest(code=code):
                self.keys.learn_start('baseus', 'right_click')
                self.keys.vendor('baseus', code)
                self.assertEqual(self.progress[-1]['status'], 'error')
                self.assertIn(reason, self.progress[-1]['message'])
                self.assertIn('换', self.progress[-1]['message'])
                self.assertEqual(self.keys.learning['captured'], [])
                self.assertEqual(self.keys.vendor('baseus', 0x64), 'learning')
                self.assertEqual(self.keys.vendor('baseus', 0x64), 'right_click')

    def test_fixed_vendor_codes_are_rejected_in_fire_and_ignore_in_every_slot(self):
        for slot in SLOTS:
            for code, reason in (('6b', '③'), ('71', '⑤')):
                for binding in (dict(fire=[code]), dict(fire=['6e'], ignore=[code])):
                    with self.subTest(slot=slot, binding=binding):
                        with self.assertRaisesRegex(ValueError, reason):
                            self.keys.set('baseus', slot, dict(source='vendor', **binding))
        self.assertFalse(self.path.exists())
        self.keys.set('baseus', 'airmouse_wheel_up', dict(source='keyboard', vk=[0x6b, 0x71]))
        self.keys.set('pv60', 'cancel', dict(source='pv60', fire=['6b', '71']))
        self.assertEqual(self.keys.airmouse_vks('baseus')['wheel_up'], {0x6b, 0x71})
        self.assertEqual(self.keys.pv60(0x71, True), 'cancel')

    def test_old_bindings_restore_only_affected_slots_and_warn_once(self):
        self.path.write_text(json.dumps({'version': 3, 'devices': {'baseus': {
            'right_click': dict(source='vendor', fire=['6b']),
            'cancel': dict(source='vendor', fire=['71']),
            'arm_toggle': dict(source='vendor', fire=['64']),
        }}}), encoding='utf-8')
        keys = Keymap(self.path)
        self.assertTrue(keys.bindings('baseus')['right_click']['default'])
        self.assertEqual(keys.vendor('baseus', 0x6d), 'right_click')
        self.assertNotIn('cancel', keys.bindings('baseus'))
        self.assertEqual(keys.vendor('baseus', 0x64), 'arm_toggle')
        self.assertIn('③', keys.warning)
        self.assertIn('⑤', keys.warning)
        self.assertEqual(Keymap(self.path).warning, '')


class Z2RecoveredKeymap(unittest.TestCase):
    def test_newer_invalid_recovered_binding_resets_the_original_slot(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bindings.json'
            keys = Keymap(path)
            keys.set('baseus', 'right_click', dict(source='vendor', fire=['60']))
            recovered = path.with_name('bindings-recovered.json')
            recovered.write_text(json.dumps({'devices': {'baseus': {
                'right_click': dict(source='vendor', fire=['6b'])
            }}}), encoding='utf-8')
            os.utime(path, (100, 100))
            keys = Keymap(path)
            self.assertTrue(keys.bindings('baseus')['right_click']['default'])
            self.assertIn('③', keys.warning)
            self.assertEqual(Keymap(path).vendor('baseus', 0x6d), 'right_click')


class Z2BusyBindingFile(unittest.TestCase):
    def test_reading_old_recovery_for_a_busy_original_preserves_its_age(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bindings.json'
            Keymap(path).set('baseus', 'right_click', dict(source='vendor', fire=['62']))
            recovered = path.with_name(keymap.RECOVERED)
            recovered.write_text(json.dumps({'devices': {'baseus': {
                'right_click': dict(source='vendor', fire=['6b']),
                'cancel': dict(source='vendor', fire=['64']),
            }}}), encoding='utf-8')
            os.utime(recovered, (10, 10))
            read = keymap._read

            def busy(source):
                if source == path:
                    raise PermissionError
                return read(source)

            with patch.object(keymap, '_read', busy):
                loaded = Keymap(path)
            self.assertTrue(loaded.bindings('baseus')['right_click']['default'])
            self.assertIn('③', loaded.warning)
            self.assertEqual(recovered.stat().st_mtime, 10)
            loaded = Keymap(path)
            self.assertEqual(loaded.vendor('baseus', 0x62), 'right_click')
            self.assertIsNone(loaded.vendor('baseus', 0x64))


class Z3LostKeyUp(SessionHelpers, unittest.TestCase):
    def check_edges(self, code):
        session, hid, voice, errors = self.make_session()
        other = []
        session.on_key = lambda key, down: other.append((key, down))
        session.trace = Mock()
        now = 0.
        original_read = hid.read

        def read(size, timeout):
            nonlocal now
            frame = original_read(size, timeout)
            if isinstance(frame, tuple):
                now, frame = frame
            return frame

        hid.read = read
        session.clock = lambda: now
        session.start()
        for at, key, down in ((0., code, 1), (.025, code, 1), (.070, code, 1),
                              (.125, code, 1), (.205, code, 1), (2., code, 1), (2.020, code, 1), (2.025, code, 0),
                              (2.030, code, 0), (2.040, 0x15, 1)):
            hid.incoming.put((at, bytes.fromhex('0b30580010') + bytes((key, down))))
        self.wait_for(lambda: (0x15, True) in other)
        self.assertEqual(errors, [])
        expected = [True, True, False]
        self.assertEqual(voice, expected if code == 0x17 else [])
        self.assertEqual(other[:-1], [] if code == 0x17 else [(code, down) for down in expected])
        messages = [call.args[0] for call in session.trace.write.call_args_list]
        self.assertEqual(sum('missing up' in msg and format(code, '02x') in msg for msg in messages), 1)

    def test_voice_down_after_a_lost_up_reaches_controller_once(self):
        self.check_edges(0x17)

    def test_other_down_after_a_lost_up_reaches_on_key_once(self):
        self.check_edges(0x13)

    def test_a_held_key_that_repeats_its_down_is_one_press(self):
        session, hid, voice, errors = self.make_session()
        other, now = [], [0.]
        session.on_key = lambda key, down: other.append((key, down))
        read = hid.read

        def timed(size, timeout):
            frame = read(size, timeout)
            if isinstance(frame, tuple):
                now[0], frame = frame
            return frame
        hid.read, session.clock = timed, lambda: now[0]
        session.start()
        for at, key, down in ((0., 0x13, 1), (.5, 0x13, 1), (1.0, 0x13, 1), (1.5, 0x13, 1), (1.6, 0x13, 0), (1.7, 0x15, 1)):
            hid.incoming.put((at, bytes.fromhex('0b30580010') + bytes((key, down))))
        self.wait_for(lambda: (0x15, True) in other)
        self.assertEqual(other[:-1], [(0x13, True), (0x13, False)])


class Z4AirMouseTests(pen_keys.PenMouseCase):
    def denied_grab_release(self):
        mouse = self.make()
        mouse.set_ctrl(True)
        self.grab()
        mouse.set_ctrl(False)
        accepted = mouse.sender

        def denied(action, down, ctrl):
            self.assertEqual((action, down, ctrl), ('left', False, True))
            raise OSError('SendInput')

        mouse.sender = denied
        return mouse, accepted

    def test_denied_page_up_keeps_ctrl_until_tick_accepts_even_while_pointing(self):
        mouse, accepted = self.denied_grab_release()
        mouse.press()
        self.assertTrue(self.key(pen_keys.VK_PRIOR))
        self.assertTrue(mouse.locked)
        self.assertEqual(self.locks, [(True, 'grab')])
        mouse.sender = accepted
        mouse.expire()
        self.assertTrue(self.key(pen_keys.VK_PRIOR, down=False))
        mouse.expire()
        self.assertFalse(mouse.locked)
        self.assertEqual(self.sent, [('left', True, True), ('left', False, True)])
        self.assertEqual(self.locks, [(True, 'grab'), (False, 'grab')])

    def test_release_all_denied_next_long_press_only_retries_and_stop_finishes(self):
        mouse, accepted = self.denied_grab_release()
        mouse.release_all()
        self.assertTrue(mouse.begin_drag())
        self.assertTrue(mouse.locked)
        self.assertIsNone(mouse.drag_timer)
        self.assertEqual(self.locks, [(True, 'grab')])
        mouse.sender = accepted
        mouse.stop()
        self.assertFalse(mouse.locked)
        self.assertEqual(self.sent, [('left', True, True), ('left', False, True)])
        self.assertEqual(self.locks, [(True, 'grab'), (False, 'grab')])

    def test_next_click_puts_down_a_denied_grab_before_clicking(self):
        mouse, accepted = self.denied_grab_release()
        mouse.begin_drag()
        mouse.sender = accepted
        self.assertTrue(mouse.tap())
        self.assertEqual(self.sent, [('left', True, True), ('left', False, True), ('click', None, False)])
        self.assertEqual(self.locks, [(True, 'grab'), (False, 'grab')])

    def test_key3_short_and_long_put_down_notify_outside_the_mouse_lock(self):
        for short in (True, False):
            with self.subTest(short=short):
                mouse = self.make()
                owned = []
                mouse.on_lock = lambda locked, how: owned.append((locked, mouse.lock._is_owned()))
                self.grab()
                if short:
                    self.tap(pen_keys.VK_PRIOR)
                else:
                    mouse.begin_drag()
                self.assertEqual(owned, [(True, False), (False, False)])

    def test_cancelled_grab_callback_cannot_press_or_cancel_its_replacement(self):
        mouse = self.make()
        with patch.object(airmouse.threading.Timer, 'start'):
            mouse.begin_drag()
            stale = mouse.drag_timer.function
            mouse.release_all()
            mouse.begin_drag()
            current = mouse.drag_timer
            stale()
            self.assertEqual(self.sent, [])
            self.assertIs(mouse.drag_timer, current)
            current.function()
        self.assertEqual(self.sent, [('left', True, False)])

    def test_denied_wheel_repeat_still_swallows_the_repeat_and_release(self):
        mouse = self.make()
        mouse.press()
        self.assertTrue(self.key(pen_keys.VK_VOLUME_UP))
        with patch.object(mouse, 'sender', side_effect=OSError('SendInput')) as denied:
            self.assertTrue(self.key(pen_keys.VK_VOLUME_UP))
            denied.assert_called_once_with('wheel_up', None, False)
            self.assertTrue(self.key(pen_keys.VK_VOLUME_UP, down=False))
        self.assertFalse(mouse.held)


class Z4GrabNotificationTests(pen_keys.PenMouseCase):
    def test_release_overtakes_delayed_timer_notification(self):
        mouse = self.make()
        paused, resume = threading.Event(), threading.Event()
        notify = mouse._notify_lock

        def delay_timer(*args):
            if threading.current_thread() is timer:
                paused.set()
                resume.wait(2)
            notify(*args)

        with patch.object(mouse, '_notify_lock', delay_timer):
            timer = threading.Thread(target=mouse._grab)
            timer.start()
            try:
                self.assertTrue(paused.wait(2))
                mouse.release_all()
            finally:
                resume.set()
                timer.join(2)
        self.assertFalse(timer.is_alive())
        self.assertFalse(mouse.locked)
        self.assertEqual(self.locks, [(True, 'grab'), (False, 'grab')])

    def test_release_inside_grab_callback_delivers_after_grab_callback_returns(self):
        mouse = self.make()

        def on_lock(locked, how):
            if locked:
                mouse.release_all()
            self.locks.append((locked, how))

        mouse.on_lock = on_lock
        mouse._grab()
        self.assertFalse(mouse.locked)
        self.assertEqual(self.locks, [(True, 'grab'), (False, 'grab')])


class Z5RawInputTests(unittest.TestCase):
    def test_unplugged_between_name_and_info_is_skipped(self):
        driver = FakeRawUser32([RECEIVER % (1, 1), RECEIVER % (2, 2)])
        info = driver.GetRawInputDeviceInfoW

        def unplug(handle, command, buf, size):
            if handle == 1 and command == 0x2000000B:
                return 0xFFFFFFFF
            return info(handle, command, buf, size)

        with patch.object(driver, 'GetRawInputDeviceInfoW', unplug), patch.object(rawinput, 'user32', driver):
            found = rawinput.devices(all_supported=True)
        self.assertEqual([(d['handle'], d['page'], d['usage']) for d in found], [(2, 0xFF03, 0)])

    def test_failed_name_length_query_stops_before_allocating_a_name_buffer(self):
        driver = Mock()
        driver.GetRawInputDeviceInfoW.return_value = 0xFFFFFFFF
        with patch.object(rawinput, 'user32', driver):
            self.assertEqual(rawinput.device_name(1), '')
        driver.GetRawInputDeviceInfoW.assert_called_once()

    def test_the_probe_remembers_each_registration_that_went_through(self):
        monitor = rawinput.RawMonitor(Mock())
        monitor.pv60_devices, monitor.on_pv60 = PV60, Mock()
        calls, outcomes = [], iter((1, 0, 1))

        def register(reg, count, size):
            calls.append((reg._obj.page, reg._obj.usage))
            return next(outcomes)

        with patch.object(rawinput, 'user32', Recorder()) as driver:
            driver.RegisterRawInputDevices = register
            with self.assertRaises(OSError):
                monitor._apply_pv60()
            self.assertEqual(monitor.pv60_usages, {calls[0]})
            monitor._apply_pv60()
            self.assertEqual(calls[2:], [calls[1]], 'only the refused one is asked for again')
            self.assertEqual(monitor.pv60_usages, {(1, 6), (0x0C, 1)})

    def test_removing_a_whole_usage_page_names_it_as_one_and_is_never_an_error(self):
        # Measured on Windows 11: RIDEV_REMOVE alone is refused (87) for a page-only registration.
        monitor, calls = rawinput.RawMonitor(Mock()), []
        monitor.pv60_usages, monitor.mouse_registered = {(0xFF03, 0)}, True

        def refuse(reg, count, size):
            calls.append((reg._obj.page, reg._obj.usage, reg._obj.flags))
            return 0

        with patch.object(rawinput, 'user32', Recorder()) as driver:
            driver.RegisterRawInputDevices = refuse
            monitor._apply_pv60()
            monitor._apply_mouse()
        self.assertEqual(calls, [(0xFF03, 0, 0x21), (1, 2, 0x1)])
        self.assertEqual((monitor.pv60_usages, monitor.mouse_registered), (set(), False), 'not asked for again every scan')

    def test_initial_registration_failure_destroys_window_before_unregistering_class(self):
        driver = Mock()
        driver.CreateWindowExW.return_value = 17
        driver.RegisterRawInputDevices.side_effect = [1, 0, 1]
        cleanup = []
        driver.DestroyWindow.side_effect = lambda hwnd: cleanup.append(('window', hwnd)) or 1
        driver.UnregisterClassW.side_effect = lambda name, instance: cleanup.append(('class', instance)) or 1
        monitor = rawinput.RawMonitor(Mock())
        with patch.object(rawinput, 'user32', driver), patch.object(rawinput, 'kernel32', Mock()), \
                patch.object(rawinput.kernel32, 'GetModuleHandleW', return_value=1), \
                patch.object(rawinput, 'devices', return_value=BASEUS[:2]):
            monitor._run()
        self.assertIsNotNone(monitor.error)
        self.assertEqual(driver.RegisterRawInputDevices.call_count, 3)
        self.assertEqual(cleanup, [('window', 17), ('class', 1)])
        self.assertIsNone(monitor.hwnd)
        self.assertEqual(monitor.registered, set())

    def test_failed_class_registration_leaves_existing_window_class_alone(self):
        driver = Mock()
        driver.RegisterClassW.return_value = 0
        monitor = rawinput.RawMonitor(Mock())
        with patch.object(rawinput, 'user32', driver), patch.object(rawinput, 'kernel32', Mock()), \
                patch.object(rawinput.kernel32, 'GetModuleHandleW', return_value=1):
            monitor._run()
        self.assertIsNotNone(monitor.error)
        driver.UnregisterClassW.assert_not_called()
        driver.DestroyWindow.assert_not_called()


class Z5AudioTests(unittest.TestCase):
    def test_start_failure_closes_handle_before_waking_caller_and_only_raises(self):
        driver, events = FakeWinMM(), []
        capture = audio.AudioCapture(Mock(), lambda message: events.append(('error', message)))
        ready = capture.ready.set

        def wake():
            events.append('ready')
            ready()

        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), \
                patch.object(driver, 'waveInStart', return_value=4), \
                patch.object(driver, 'waveInClose', side_effect=lambda handle: events.append('close') or 0), \
                patch.object(capture.ready, 'set', wake):
            with self.assertRaisesRegex(RuntimeError, 'start.*4'):
                capture.start()
            capture.thread.join(2)
        self.assertEqual(events, ['close', 'ready'])

    def test_failure_just_after_start_only_calls_back_after_close(self):
        driver, events, reported = FakeWinMM(), [], threading.Event()

        def failed(message):
            events.append(message)
            reported.set()

        capture = audio.AudioCapture(Mock(), failed)
        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), \
                patch.object(driver, 'waveInClose', side_effect=lambda handle: events.append('close') or 0), \
                patch.object(audio.StallWatch, 'check', side_effect=RuntimeError('lost')), \
                patch.object(capture.ready, 'wait', reported.wait):
            capture.start()  # even if the worker finishes before the starting thread wakes
            capture.thread.join(2)
        self.assertEqual(events, ['close', 'lost'])


class Z5AudioCloseTests(unittest.TestCase):
    def test_invalid_handle_is_not_reset_or_closed_again(self):
        driver = FakeWinMM()
        capture = audio.AudioCapture(Mock(), Mock())
        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), \
                patch.object(driver, 'waveInStart', return_value=4), \
                patch.object(driver, 'waveInReset', return_value=0) as reset, \
                patch.object(driver, 'waveInClose', side_effect=[5, 0]) as close_wave:
            with self.assertRaisesRegex(RuntimeError, 'start.*4'):
                capture.start()
            capture.close()
        reset.assert_called_once()
        close_wave.assert_called_once()
        capture.on_error.assert_not_called()

    def test_start_failure_waits_for_waveinclose_to_accept_the_handle(self):
        driver, events = FakeWinMM(), []
        capture = audio.AudioCapture(Mock(), lambda message: events.append('error'))
        ready = capture.ready.set

        def wake():
            events.append('ready')
            ready()

        def close_handle(handle):
            events.append('close')
            return 33 if len(events) == 1 else 0  # WAVERR_STILLPLAYING

        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), \
                patch.object(driver, 'waveInStart', return_value=4), \
                patch.object(driver, 'waveInClose', close_handle), patch.object(capture.ready, 'set', wake):
            with self.assertRaisesRegex(RuntimeError, 'start.*4'):
                capture.start()
            capture.close()
        self.assertEqual(events, ['close', 'close', 'ready'])

    def test_busy_handle_survives_close_timeout_and_the_next_close_retries(self):
        driver, refused, allow_close = FakeWinMM(), threading.Event(), threading.Event()
        capture = audio.AudioCapture(Mock(), Mock())

        def close_handle(handle):
            if allow_close.is_set():
                return 0
            refused.set()
            return 33

        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), \
                patch.object(audio.StallWatch, 'check', side_effect=RuntimeError('lost')), \
                patch.object(driver, 'waveInClose', side_effect=close_handle) as close_wave:
            capture.start()
            try:
                self.assertTrue(refused.wait(2))
                with patch.object(capture.thread, 'join') as join:
                    with self.assertRaisesRegex(RuntimeError, '释放'):
                        capture.close()
                    join.assert_called_once_with(3)
                capture.on_error.assert_not_called()
                self.assertTrue(capture.thread.is_alive())
            finally:
                allow_close.set()
                capture.close()
            self.assertGreaterEqual(close_wave.call_count, 2)
            self.assertFalse(capture.thread.is_alive())


    def test_a_driver_that_never_lets_go_does_not_hide_the_lost_microphone(self):
        driver, reported = FakeWinMM(), []
        capture = audio.AudioCapture(Mock(), reported.append)
        kept = len(audio._kept)
        with patch.object(audio, 'win', driver), patch.object(audio, 'find_device', return_value=(0, 'pen')), \
                patch.object(audio, 'interface_path', return_value=None), patch.object(audio, 'CLOSE_PAUSE', 0), \
                patch.object(audio.StallWatch, 'check', side_effect=RuntimeError('lost')), \
                patch.object(driver, 'waveInClose', return_value=33) as close_wave:
            capture.start()
            capture.thread.join(2)
        self.assertFalse(capture.thread.is_alive())
        self.assertEqual(reported, ['lost'])
        self.assertEqual(close_wave.call_count, audio.CLOSE_TRIES)
        self.assertEqual(len(audio._kept), kept + 1, 'the buffers stay: the driver may still write into them')
        audio._kept.pop()


class Z5RawWindowCleanupTests(unittest.TestCase):
    def test_a_failed_start_says_why_once_whatever_the_cleanup_answers(self):
        driver = Mock()
        driver.RegisterClassW.return_value = 1
        driver.CreateWindowExW.return_value = 17
        driver.DestroyWindow.return_value = driver.UnregisterClassW.return_value = 0
        messages = []
        monitor = rawinput.RawMonitor(Mock(), messages.append)
        with patch.object(rawinput, 'user32', driver), patch.object(rawinput, 'kernel32', Mock()), \
                patch.object(rawinput.kernel32, 'GetModuleHandleW', return_value=1), \
                patch.object(monitor, '_register', side_effect=OSError('registration failed')):
            monitor._run()
        self.assertTrue(monitor.ready.is_set())
        self.assertEqual(messages, ['registration failed'])
        driver.DestroyWindow.assert_called_once_with(17)
