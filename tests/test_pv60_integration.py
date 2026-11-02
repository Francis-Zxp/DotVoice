"""PV60 first hardware test preparation: the HID thread only hands off, busy and recording hints,
the key log, the Baseus ⑦ note beside a preferred PV60, the PV60 default mode, the read-only key
probe and device-correct audio messages. Fakes only: no HID device, microphone or input injection."""
import json
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bridge import audio, pv60, rawinput
from bridge.controller import BUSY_NOTICE, Controller

try:
    from .core_fakes import FakeTree, make_core
    from .test_bridge import FakeBackend, FakeCapture, wait_for
    from .test_instances import A_HID, found, report
    from .test_pv60 import DEVICE, DOWN, UP, FakeHid
    from .test_pv60_standby import PV60_HID, PV60_PARENTS, Captures, FakeSession
except ImportError:
    from core_fakes import FakeTree, make_core
    from test_bridge import FakeBackend, FakeCapture, wait_for
    from test_instances import A_HID, found, report
    from test_pv60 import DEVICE, DOWN, UP, FakeHid
    from test_pv60_standby import PV60_HID, PV60_PARENTS, Captures, FakeSession

NOTE_IGNORED = '当前语音设备是 PV60，BS-OH085 ⑦ 闪念笔记暂不可用；可在设备页切换'


class TimedHid(FakeHid):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.times = []

    def write(self, report):
        self.times.append((time.monotonic(), report))
        return super().write(report)

    def pings_since(self, mark):
        return [t for t, r in list(self.times) if r == pv60.SESSION_PING and t >= mark]


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.events, self.sounds = [], []

    def core(self, **kwargs):
        core = make_core(self.base, kwargs.pop('backend', None) or FakeBackend(), events=self.events,
                         sounds=self.sounds, **kwargs)
        self.addCleanup(core.close)
        return core

    def notices(self):
        return [value for kind, value in self.events if kind == 'notice']


class HandOffTests(Base):
    """A slow callback runs off the PV60 HID thread: the receiver's keepalive never waits for it."""

    def setUp(self):
        super().setUp()
        for name, value in (('WARMUP_SECONDS', 0.03), ('OPEN_DELAY_SECONDS', 0), ('ACK_SECONDS', 0.3),
                            ('KEEPALIVE_SECONDS', 0.025)):
            item = patch.object(pv60, name, value)
            item.start()
            self.addCleanup(item.stop)
        self.fake = TimedHid()
        item = patch.object(pv60, 'open_transport', lambda: (DEVICE, self.fake))
        item.start()
        self.addCleanup(item.stop)

    def assert_keepalive_ran(self, mark):
        pings = self.fake.pings_since(mark)
        gaps = [b - a for a, b in zip(pings, pings[1:])]
        self.assertGreater(len(pings), 10, 'pings during the slow callback')
        self.assertLess(max(gaps), 0.5, 'a 1 s callback on the HID thread would leave a 1 s gap')

    def test_a_slow_key_notification_never_delays_the_keepalive(self):
        slow = threading.Event()

        def notify(kind, value):
            if kind == 'key':
                slow.set()
                time.sleep(1)  # e.g. a busy UI pipe
        control = Controller(notify, FakeBackend(), FakeCapture, device='pv60', mode='toggle')
        self.addCleanup(control.close)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle' and control.pv60_ready)
        mark = time.monotonic()
        self.fake.incoming.put(DOWN)
        wait_for(slow.is_set)
        time.sleep(1.1)
        self.assert_keepalive_ran(mark)
        wait_for(lambda: control.phase == 'recording', timeout=3)

    def test_a_slow_key_action_never_delays_the_keepalive(self):
        core = self.core()
        core.select_device('pv60', 'hold')
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.phase == 'idle' and control.pv60_ready)
        started = threading.Event()
        original = core.keymap.pv60

        def slow(code, down):
            started.set()
            time.sleep(1)  # learning saves bindings.json; a slow disk must not stall the receiver
            return original(code, down)
        core.keymap.pv60 = slow
        mark = time.monotonic()
        self.fake.incoming.put(bytes.fromhex('0b305800101301'))
        wait_for(started.is_set)
        time.sleep(1.1)
        self.assert_keepalive_ran(mark)
        wait_for(lambda: any(entry[3] == '13' for entry in core.key_log), timeout=3)


class FakeSessionBase(Base):
    def setUp(self):
        super().setUp()
        FakeSession.instances = []
        FakeSession.auto_ready = True
        item = patch('bridge.pv60.PV60Session', FakeSession)
        item.start()
        self.addCleanup(item.stop)


class ControllerTests(FakeSessionBase):
    def controller(self, mode):
        self.backend, self.notified = FakeBackend(), []
        control = Controller(lambda *value: self.notified.append(value), self.backend, FakeCapture)
        self.addCleanup(control.close)
        control.select_device('pv60', mode)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle' and control.pv60_ready)
        return control, FakeSession.instances[-1]

    def refused(self):
        return [value for kind, value in self.notified if kind == 'refused']

    def test_a_press_while_recognising_is_told_busy_like_the_baseus_pen(self):
        # 0.12: said as a refused press with its reason ('processing'), not the generic BUSY_NOTICE.
        control, session = self.controller('toggle')
        session.press(True)
        wait_for(lambda: control.phase == 'recording')
        control._audio(b'\x01\x00' * 800)
        session.press(False)
        session.press(True)
        wait_for(lambda: control.phase == 'processing')
        session.press(False)
        session.press(True)  # busy
        wait_for(lambda: self.refused())
        session.press(False)
        self.backend.incoming.put({'type': 'result', 'text': '测试'})
        wait_for(lambda: control.phase == 'idle')
        time.sleep(0.1)
        self.assertEqual(self.backend.calls.count('start'), 1, 'the busy press never starts a recording later')
        [refused] = self.refused()
        self.assertEqual((refused['reason'], refused['key'], refused['pen']['model']), ('processing', '语音键', 'pv60'))
        self.assertEqual(refused['message'], '上一段还在识别；稍等几秒再按语音键')
        self.assertNotIn(('notice', BUSY_NOTICE), self.notified)

    def test_the_recording_hint_follows_the_pv60_mode(self):
        # 0.12 (B10): the PV60 voice key always toggles, whatever mode is handed over.
        for mode in ('hold', 'toggle'):
            control, session = self.controller(mode)
            session.press(True)
            wait_for(lambda: control.phase == 'recording')
            self.assertEqual(control.message, '正在录音；再按一次语音键结束')
            control.close()
        baseus = Controller(lambda *value: None, FakeBackend(), FakeCapture)
        self.addCleanup(baseus.close)
        baseus.command('arm')
        wait_for(lambda: baseus.phase == 'idle')
        baseus.command('start')
        wait_for(lambda: baseus.phase == 'recording')
        self.assertEqual(baseus.message, '正在录音；松开长按或再次短按结束')

    def test_a_stop_press_after_the_recording_ended_starts_nothing(self):
        control, session = self.controller('toggle')
        # Decided as a stop on the HID thread; that recording has ended meanwhile.
        control._pv60_edge(True, time.monotonic(), 'stop', 99, session.epoch)
        time.sleep(0.05)
        self.assertNotIn('start', self.backend.calls)
        self.assertEqual(control.phase, 'idle')


class CoreKeyTests(FakeSessionBase):
    def armed_pv60(self, **kwargs):
        core = self.core(**kwargs)
        core.select_device('pv60')
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle' and core.controller.pv60_ready)
        return core, FakeSession.instances[-1]

    def test_voice_and_other_pv60_keys_reach_the_key_log_and_the_probe(self):
        core, session = self.armed_pv60()
        core.set_probe(True)
        session.press(True)
        session.on_key(0x0D, True)
        session.on_key(0x0D, False)
        session.on_key(0x13, True)
        wait_for(lambda: len([e for e in core.key_log if e[2] == 'pv60']) == 4)
        entries = [(e[3], e[4], e[5]) for e in core.key_log if e[2] == 'pv60']
        self.assertEqual(entries[0], ('17', True, '语音键'))
        self.assertIn(('0D', True, '语音键长按（飞鼠）'), entries)
        self.assertIn(('13', True, '上翻键'), entries)
        probes = [value for kind, value in self.events if kind == 'probe']
        self.assertIn({'interface': 'pv60', 'code': '0D', 'down': True, 'label': '语音键长按（飞鼠）'}, probes)
        self.assertIn({'interface': 'pv60', 'code': '17', 'down': True, 'label': '语音键'}, probes)
        core.key_log_dirty = True
        core._flush_key_log()
        text = (self.base / 'runtime' / 'key-log.txt').read_text(encoding='utf-8')
        self.assertRegex(text, r'pv60\s+17\s+down  语音键')
        self.assertRegex(text, r'pv60\s+0D\s+up  语音键长按（飞鼠）')

    def test_a_bound_pv60_key_from_an_ended_connection_never_acts(self):
        core, session = self.armed_pv60()
        control = core.controller
        current, slot = control.pv60_epoch, {'name': 'quick_note'}
        core.keymap.pv60 = lambda code, down: slot['name'] if down else None
        core._device_key('pv60', 0x13, True, None, False, current - 1)  # queued before a replug
        time.sleep(0.2)
        self.assertEqual(control.phase, 'idle')
        core._device_key('pv60', 0x13, True, None, False, current)
        wait_for(lambda: control.phase == 'recording')
        slot['name'] = 'cancel'
        core._device_key('pv60', 0x13, True, None, False, current - 1)  # an old cancel: not this one
        time.sleep(0.2)
        self.assertEqual(control.phase, 'recording')

    def test_the_key_log_keeps_the_time_of_the_edge(self):
        core = self.core()
        at = core.key_log_start + 12.5
        core._device_key('pv60', 0x14, True, at)
        self.assertEqual(core.key_log[-1][:5], (12.5, core.app_mode, 'pv60', '14', True))
        core._log_key('vendor', '6A')
        core.key_log_dirty = True
        core._flush_key_log()
        lines = (self.base / 'runtime' / 'key-log.txt').read_text(encoding='utf-8').splitlines()
        self.assertTrue(lines[-1].endswith('vendor   6A     '), 'Baseus lines are unchanged: %r' % lines[-1])

    def test_a_baseus_quick_note_records_from_the_baseus_pen_beside_a_preferred_pv60(self):
        # 0.11.9 ignored ⑦ while the PV60 was the selected model. Both pens stand by now: the
        # Baseus pen's ⑦ records from its own microphone whatever device is preferred.
        captures, backend = Captures(), FakeBackend()
        core = self.core(backend=backend, capture=captures.factory, device_tree=FakeTree(PV60_PARENTS))
        core.select_device('pv60')
        core._devices_changed(found(A_HID) + [{'path': PV60_HID.upper(), 'kind': 2, 'page': 0xFF00, 'usage': 1}])
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        self.assertEqual([c.device for c in captures.opened], ['baseus', 'pv60'])
        core.on_hid(report(A_HID, 0x7a))  # ⑦ short press: Baseus microphone on
        core.on_hid(report(A_HID, 0))
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual((control.owner['model'], control.session_destination), ('baseus', 'notes'))
        self.assertEqual(len(captures.opened), 2, 'no microphone moved or reopened')
        self.assertNotIn(NOTE_IGNORED, self.notices())
        self.assertEqual(FakeSession.instances[-1].press(True), ('reject', 'other_pen'))
        core.on_hid(report(A_HID, 0x7b))
        core.on_hid(report(A_HID, 0))
        wait_for(lambda: control.phase == 'processing')
        modes = len([kind for kind, _ in self.events if kind == 'mode'])
        core.on_hid(report(A_HID, 0x7c))  # ⑦ long press still switches modes
        wait_for(lambda: len([kind for kind, _ in self.events if kind == 'mode']) == modes + 1)
        self.assertEqual(backend.calls.count('start'), 1)


class Pv60ModeTests(Base):
    def saved(self):
        return json.loads((self.base / 'runtime' / 'devices.json').read_text(encoding='utf-8'))

    def with_devices(self, content):
        runtime = self.base / 'runtime'
        runtime.mkdir(exist_ok=True)
        (runtime / 'devices.json').write_text(content, encoding='utf-8')
        return self.core()

    def test_an_older_files_hold_was_only_the_default(self):
        core = self.with_devices('{"device": "pv60", "mode": "hold"}')
        self.assertEqual((core.selected, core.mode, core.controller.mode), ('pv60', 'toggle', 'toggle'))

    def test_a_users_old_hold_choice_is_read_as_toggle(self):
        # 0.12 (B10, CONTRACT "PV60 mode"): 按住说话 cannot work on the PV60 (its key's down and up
        # arrive 20-25 ms apart at the press); an old choice of it is read as 单击切换.
        core = self.with_devices('{"device": "pv60", "mode": "hold", "pv60_mode": "hold"}')
        self.assertEqual((core.mode, core.controller.mode), ('toggle', 'toggle'))

    def test_selecting_the_pv60_uses_toggle_and_an_old_page_s_hold_is_toggle(self):
        core = self.core()
        self.assertEqual(core.select_device('pv60')['mode'], 'toggle')
        self.assertNotIn('pv60_mode', self.saved())
        self.assertEqual(core.select_device('pv60', 'hold')['mode'], 'toggle')
        self.assertEqual(self.saved().get('mode'), 'toggle')
        self.assertEqual(core.select_device('baseus')['mode'], 'toggle')
        self.assertEqual(core.select_device('pv60')['mode'], 'toggle')
        self.assertEqual(core.select_device('pv60', 'wrong'), {'error': '录音方式无效'})
        core.close()
        again = self.core()
        self.assertEqual((again.selected, again.mode), ('pv60', 'toggle'))


class ProbeTests(Base):
    def test_the_probe_observes_pv60_native_input_only_while_on(self):
        core = self.core()
        calls = []
        core.monitor.observe_pv60 = calls.append
        core._pv60_native({'kind': 1, 'vk': 0x21, 'down': True})
        self.assertEqual(len(core.key_log), 0, 'probe off: nothing')
        core.set_probe(True)
        self.assertEqual(calls, [core._pv60_native])
        for event in ({'kind': 1, 'vk': 0x42, 'down': True}, {'kind': 0, 'buttons': 0x0001},
                      {'kind': 0, 'buttons': 0x0400, 'wheel': -120}, {'kind': 2, 'hex': '02e900'}):
            core._pv60_native({**event, 'path': 'X'})
        self.assertEqual([(e[2], e[3], e[4]) for e in core.key_log],
                         [('pv60-kbd', 'VK42', True), ('pv60-mouse', 'B0001', None),
                          ('pv60-mouse', 'W-120', None), ('pv60-cc', '02e900', None)])
        probes = [value for kind, value in self.events if kind == 'probe']
        self.assertEqual(probes[0], {'interface': 'pv60-kbd', 'vk': 0x42, 'down': True})
        self.assertEqual(probes[2], {'interface': 'pv60-mouse', 'buttons': 0x0400, 'wheel': -120})
        core.set_probe(False)
        self.assertEqual(calls, [core._pv60_native, None])


class Recorder:
    """user32 stand-in for RawMonitor: records registrations; GetRawInputData fills a header."""

    def __init__(self):
        self.calls, self.header = [], None

    def RegisterRawInputDevices(self, reg, count, size):
        item = reg._obj
        self.calls.append((item.page, item.usage, item.flags))
        return 1

    def SetTimer(self, hwnd, timer, ms, proc):
        return timer

    def PostMessageW(self, *args):
        return 1

    def GetRawInputData(self, handle, command, data, size, header_size):
        kind, device = self.header
        data._obj.kind, data._obj.device = kind, device
        return 0


def hid(handle, path, kind, page, usage):
    return {'handle': handle, 'path': path.upper(), 'kind': kind, 'page': page, 'usage': usage}


BASEUS = [hid(1, r'\\?\HID#VID_ABC8&PID_CA08&MI_03#7&1&0003', 2, 0xFF03, 0),
          hid(2, r'\\?\HID#VID_ABC8&PID_CA08&MI_02&COL04#7&2&0000', 1, 1, 6),
          hid(3, r'\\?\HID#VID_ABC8&PID_CA08&MI_02&COL02#7&2&0001', 2, 0x0C, 1),
          hid(4, r'\\?\HID#VID_ABC8&PID_CA08&MI_02&COL01#7&2&0002', 0, 1, 2)]
PV60 = [hid(11, r'\\?\HID#VID_0611&PID_3001&MI_02#8&1&0000', 1, 1, 6),
        hid(12, r'\\?\HID#VID_0611&PID_3001&MI_03#8&2&0000', 0, 1, 2),
        hid(13, r'\\?\HID#VID_0611&PID_3001&MI_04&COL01#8&3&0000', 2, 0x0C, 1),
        hid(14, r'\\?\HID#VID_0611&PID_3001&MI_04&COL02#8&3&0001', 2, 1, 0x80),
        hid(15, r'\\?\HID#VID_0611&PID_3001&MI_05#8&4&0000', 2, 0xFF00, 1)]
SINK, NOTIFY, REMOVE, PAGE_ONLY = rawinput.RIDEV_INPUTSINK, rawinput.RIDEV_DEVNOTIFY, rawinput.RIDEV_REMOVE, 0x20


class RawMonitorTests(unittest.TestCase):
    def setUp(self):
        self.user32 = Recorder()
        item = patch.object(rawinput, 'user32', self.user32)
        item.start()
        self.addCleanup(item.stop)
        self.events, self.observed = [], []
        self.monitor = rawinput.RawMonitor(self.events.append)

    def register(self, found):
        with patch.object(rawinput, 'devices', return_value=found):
            self.monitor._register()
        for device in found:  # as device_name() would look them up
            self.monitor.known.setdefault(device['handle'], device['path'])

    def test_with_the_probe_off_only_the_baseus_receiver_is_registered_as_before(self):
        self.register(BASEUS + PV60)
        self.assertEqual(sorted(self.user32.calls), sorted([
            (0xFF03, 0, SINK | NOTIFY | PAGE_ONLY), (1, 6, SINK | NOTIFY), (0x0C, 1, SINK | NOTIFY)]))
        self.assertFalse(self.monitor.mouse_registered or self.monitor.probe_mouse)

    def test_the_probe_adds_the_pv60_collections_and_removes_them_again(self):
        self.register(PV60)  # no Baseus receiver
        self.assertEqual(self.user32.calls, [])
        self.monitor.observe_pv60(self.observed.append)
        self.register(PV60)
        self.assertEqual(sorted(self.user32.calls), sorted([(1, 6, SINK), (0x0C, 1, SINK), (1, 2, SINK | NOTIFY)]))
        self.assertTrue(self.monitor.probe_mouse)
        self.user32.calls.clear()
        self.monitor.observe_pv60(None)
        self.register(PV60)
        self.assertEqual(sorted(self.user32.calls), sorted([(1, 6, REMOVE), (0x0C, 1, REMOVE), (1, 2, REMOVE)]))
        self.assertEqual(self.monitor.pv60_usages, set())

    def test_baseus_registrations_are_never_removed_by_the_probe(self):
        self.monitor.observe_pv60(self.observed.append)
        self.register(PV60)
        self.register(BASEUS + PV60)  # the Baseus receiver arrives: its usages are its own now
        self.user32.calls.clear()
        self.monitor.observe_pv60(None)
        self.register(BASEUS + PV60)
        self.assertEqual(self.user32.calls, [(1, 2, REMOVE)])
        self.assertEqual(self.monitor.registered, {(0xFF03, 0), (1, 6), (0x0C, 1)})

    def feed(self, handle, kind, data):
        self.user32.header = (kind, handle)
        self.monitor._data = lambda raw: data
        self.monitor._input(99)

    def test_pv60_input_reaches_the_probe_read_only_and_baseus_input_is_unchanged(self):
        self.monitor.observe_pv60(self.observed.append)
        self.register(BASEUS + PV60)
        keyboard = struct.pack('<HHHHII', 0x49, 0, 0, 0x21, 0x100, 0)
        self.feed(11, 1, keyboard)
        self.feed(12, 0, struct.pack('<H2xHhIiiI', 0, 0x0400, -120, 0, 0, 0, 0))  # wheel
        self.feed(12, 0, struct.pack('<H2xHhIiiI', 0, 0, 0, 0, 5, 3, 0))          # movement: left out
        self.feed(13, 2, struct.pack('<II', 3, 1) + bytes.fromhex('02e900'))      # media key
        self.feed(14, 2, struct.pack('<II', 2, 1) + bytes.fromhex('0101'))        # system control: not asked for
        self.assertEqual([{k: v for k, v in e.items() if k != 'path'} for e in self.observed], [
            {'kind': 1, 'vk': 0x21, 'down': True}, {'kind': 0, 'buttons': 0x0400, 'wheel': -120},
            {'kind': 2, 'hex': '02e900'}])
        self.assertEqual(self.events, [], 'PV60 input never reaches the Baseus path')
        self.feed(4, 0, struct.pack('<H2xHhIiiI', 0, 0x0001, 0, 0, 0, 0, 0))
        self.assertEqual(self.events, [], 'the Baseus mouse stays unread while only the probe registered it')
        self.feed(2, 1, keyboard)
        self.assertEqual([e['kind'] for e in self.events], [1], 'Baseus keys as before')
        self.monitor.observe_pv60(None)
        self.register(BASEUS + PV60)
        self.feed(11, 1, keyboard)
        self.assertEqual(len(self.observed), 3, 'probe off: nothing more')

    def test_the_air_mouse_still_gets_the_baseus_mouse_while_probing(self):
        self.monitor.want_mouse = True
        self.monitor.observe_pv60(self.observed.append)
        self.register(BASEUS + PV60)
        self.assertFalse(self.monitor.probe_mouse)
        self.feed(4, 0, struct.pack('<H2xHhIiiI', 0, 0, 0, 0, 7, 0, 0))
        self.assertEqual([e['kind'] for e in self.events], [0])


class AudioLabelTests(unittest.TestCase):
    def test_messages_name_the_selected_pen(self):
        with self.assertRaisesRegex(RuntimeError, '^PV60 的音频 open 失败，Windows 错误 4$'):
            audio.check(4, 'open', 'pv60')
        with self.assertRaisesRegex(RuntimeError, '^BS-OH085 音频 open 失败，Windows 错误 4$'):
            audio.check(4, 'open')
        self.assertEqual(audio.label('pv60', '麦克风'), 'PV60 的麦克风')
        clock = [0.0]
        watch = audio.StallWatch(lambda: None, clock=lambda: clock[0], name=audio.label('pv60', '麦克风'))
        clock[0] = audio.STALL_LIMIT + 1
        with self.assertRaisesRegex(RuntimeError, '^PV60 的麦克风停止返回数据，请重连接收器$'):
            watch.check()


if __name__ == '__main__':
    unittest.main()
