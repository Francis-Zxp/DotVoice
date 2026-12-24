"""0.12 WP2: refused presses on the capsule, the Baseus latch, cues, latency, the slow-channel
hint, the keep-awake policy, fewer disk writes and the retired PV60 hold mode.

The core is built with a stand-in controller: every controller notification here is a fake one
(build/audit-0.12/CONTRACT.md), so nothing depends on bridge.controller's own state machine.
No device, microphone, audio output or network is touched.
"""
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from bridge import core as core_module
from bridge.backend import BackendBusy
from bridge.controller import EXTERNAL_NOTES_NOTICE, MIC_OFF_NOTICE, QUICK_MIC_OFF_NOTICE, TESTED_MIC_OFF_NOTICE
from bridge.core import LATCH_HINT, refusal_text
from bridge.devices import PROFILES
from bridge.instances import InstanceRegistry
from bridge.pv60_trace import PV60Trace
from bridge.sounds import NOTE, SOUNDS, Sounds, render
from bridge.tidepool import CANCEL_FAILED, CANCEL_UNCONFIRMED, TidepoolAdapter, TidepoolRefused
from bridge.usage import SAVE_EVERY, UsageLedger

try:
    from .test_bridge import FakeBackend, event, wait_for
    from .core_fakes import FakeTree, make_core
    from .test_instances import A_HID, A_ID, B_HID, B_ID, PARENTS, capture_log, found, press
except ImportError:
    from test_bridge import FakeBackend, event, wait_for
    from core_fakes import FakeTree, make_core
    from test_instances import A_HID, A_ID, B_HID, B_ID, PARENTS, capture_log, found, press

PV60 = {'model': 'pv60', 'receiver': None}
A = {'model': 'baseus', 'receiver': A_ID}
B = {'model': 'baseus', 'receiver': B_ID}


class FakeController:
    """What the core reads from bridge.controller, and nothing else."""

    def __init__(self):
        self.phase, self.want_armed, self.owner = 'disconnected', False, None
        self.destination = self.session_destination = 'input'
        self.session_source, self.last_source = 'key', None
        self.backend = FakeBackend()
        self.commands, self.unused, self.selected = [], [], []
        self.shutdown_released = False
        self.pv60_epoch = 0

    def set_destination(self, destination, category='idea'):
        self.destination = destination
        return destination

    def command(self, action, **kwargs):
        self.commands.append((action, kwargs))

    def is_owner(self, model, receiver=None, epoch=None):
        owner = self.owner
        return bool(owner) and owner['model'] == model and (
            model == 'pv60' or owner.get('id') == (receiver or {}).get('id'))

    def busy_elsewhere(self, model, receiver=None, epoch=None):
        if self.owner is None and self.phase not in ('starting', 'recording', 'processing'):
            return False
        return not self.is_owner(model, receiver, epoch)

    def latch_unused(self, receiver, reason='refused'):
        self.unused.append((receiver, reason))

    def select_device(self, device, mode='toggle'):
        self.selected.append((device, mode))

    def disarm_and_wait(self, timeout=4):
        self.commands.append(('disarm_and_wait', {}))
        self.want_armed, self.phase = False, 'disconnected'

    def close(self):
        pass


class CoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.events, self.sounds = [], []

    def make(self, pens=(), tree=True):
        self.control = FakeController()
        core = make_core(self.base, events=self.events, sounds=self.sounds, controller=self.control,
                         device_tree=FakeTree(PARENTS) if tree else None)
        self.addCleanup(core.close)
        if pens:
            core._devices_changed(found(*pens))
        self.events.clear()
        return core

    def of(self, kind):
        return [value for event, value in self.events if event == kind]

    @staticmethod
    def state(core, phase, **extra):
        core.notify('state', {'phase': phase, 'message': '', 'destination': 'input', **extra})


# -- 1. refused presses ---------------------------------------------------------------------
class RefusalTextTests(unittest.TestCase):
    def test_each_reason_says_who_and_what_to_do(self):
        self.assertEqual(refusal_text('other_pen', 'BS-OH085', 'PV60', '⑥'),
                         ('BS-OH085 · 请稍候', 'PV60 正在录音，说完再按 ⑥'))
        self.assertEqual(refusal_text('starting', 'PV60', 'BS-OH085', '语音键'),
                         ('PV60 · 请稍候', 'BS-OH085 正在接入，说完再按语音键'))
        self.assertEqual(refusal_text('tail', 'BS-OH085', 'PV60', '⑥'),
                         ('BS-OH085 · 请稍候', 'PV60 正在收尾，稍后再按 ⑥'))
        self.assertEqual(refusal_text('processing', 'BS-OH085', None, '⑦'), ('上一段还在识别', '稍等几秒，识别完再按 ⑦'))
        self.assertEqual(refusal_text('paused', 'PV60', None, '语音键'),
                         ('语音输入已暂停', '点托盘图标或主窗口的「启用语音」后再按'))
        self.assertEqual(refusal_text('reconnecting', 'BS-OH085', None, '⑥', engine='豆包语音'),
                         ('正在重新连接 豆包语音', '连上后会响一声，再按 ⑥'))
        self.assertEqual(refusal_text('pv60_not_ready', 'PV60', None, '语音键'),
                         ('PV60 还没准备好', '正在连接接收器，几秒后再按语音键'))
        self.assertEqual(refusal_text('pv60_retrying', 'PV60', None, '语音键'),
                         ('PV60 还没准备好', '接收器连接失败，正在自动重试'))
        self.assertEqual(refusal_text('unknown_receiver', '这支笔', None, '⑥'), ('还认不出是哪支笔', '接收器刚插上？等几秒再按'))
        self.assertEqual(refusal_text('engine_busy', 'BS-OH085', None, '⑥'), ('另一台设备正在说话', '等它说完再按 ⑥'))
        self.assertEqual(refusal_text('external_notes', 'BS-OH085', None, '⑦'), ('该软件只能输入到光标处', '笔记请用豆包、百炼或 OpenLess'))
        self.assertEqual(refusal_text('other_pen', 'BS-OH085 #1', None, '⑥'), ('BS-OH085 #1 · 请稍候', '另一支笔正在录音，说完再按 ⑥'))

    def test_a_press_from_no_pen_names_none(self):
        # The UI, the tray or a hotkey: '这支笔 · 请稍候' would point at a pen nobody pressed.
        self.assertEqual(refusal_text('other_pen', '', 'PV60', '录音键'), ('请稍候', 'PV60 正在录音，说完再按录音键'))
        self.assertEqual(refusal_text('pv60_not_ready', '', None, '语音键')[0], 'PV60 还没准备好')
        self.assertEqual(refusal_text('something_new', '', None, '录音键'), ('请稍候', '稍等几秒再按录音键'))

    def test_a_refused_baseus_latch_is_told_how_to_put_its_led_out(self):
        self.assertEqual(LATCH_HINT, 'BS-OH085 笔灯在闪，再按一下 ⑥ 可熄灭')
        self.assertEqual(refusal_text('other_pen', 'BS-OH085', 'PV60', '⑥', latched=True), ('PV60 正在录音', LATCH_HINT))
        self.assertEqual(refusal_text('processing', 'BS-OH085', None, '⑦', latched=True), ('上一段还在识别', LATCH_HINT))

    def test_titles_and_hints_stay_short_enough_for_the_capsule(self):
        def width(text):  # in CJK characters: Latin letters, digits and spaces are about half as wide
            return sum(1 if ord(c) > 0x2e80 else .5 for c in text)
        for reason in ('other_pen', 'starting', 'tail', 'processing', 'paused', 'reconnecting', 'pv60_not_ready',
                       'pv60_retrying', 'unknown_receiver', 'engine_busy', 'external_notes'):
            for latched in (False, True):
                title, hint = refusal_text(reason, 'PV60', 'PV60', '语音键', latched)
                self.assertLessEqual(width(title), 14, title)
                self.assertLessEqual(width(hint), 26, hint)


class RefusalTests(CoreCase):
    def test_a_refused_press_reaches_the_capsule_not_only_the_main_window(self):
        # B37: the PV60 records, the Baseus ⑥ is refused. Before 0.12 a plain 'notice' went to the
        # main window only (hidden in the tray) and no cue played.
        core = self.make([A_HID])
        self.state(core, 'recording', owner=PV60)
        core.notify('refused', {'reason': 'other_pen', 'pen': A, 'owner': PV60, 'key': '⑥', 'latched': False})
        [refusal] = self.of('refusal')
        self.assertEqual({k: refusal[k] for k in ('reason', 'title', 'hint', 'pen_label', 'owner_label', 'latched', 'quiet')},
                         {'reason': 'other_pen', 'title': 'BS-OH085 · 请稍候', 'hint': 'PV60 正在录音，说完再按 ⑥',
                          'pen_label': 'BS-OH085', 'owner_label': 'PV60', 'latched': False, 'quiet': True})
        self.assertIsInstance(refusal['at'], float)
        self.assertNotIn('busy', self.sounds, 'someone records: a cue could reach their microphone')
        self.assertEqual(self.of('notice'), [], 'the capsule is on: no second message in the main window')

    def test_with_nobody_recording_the_busy_cue_plays_at_most_every_1_2_s(self):
        core = self.make([A_HID])
        self.state(core, 'processing', owner=A)
        refused = {'reason': 'processing', 'pen': A, 'owner': A, 'key': '⑥', 'latched': False}
        core.notify('refused', refused)
        core.notify('refused', refused)  # pressed again at once: shown again (the capsule counts ×2), no second cue
        self.assertEqual([r['quiet'] for r in self.of('refusal')], [False, False])
        self.assertEqual(self.of('refusal')[0]['title'], '上一段还在识别')
        self.assertEqual(self.sounds.count('busy'), 1)
        core.busy_cue_at -= 1.3
        core.sounds.last.clear()  # (Sounds' own 80 ms double-trigger guard)
        core.notify('refused', refused)
        self.assertEqual(self.sounds.count('busy'), 2)

    def test_a_recording_that_starts_meanwhile_silences_the_cue(self):
        # Codex final review: decided once more right before the cue - it must never reach a
        # microphone that opened in between.
        core = self.make([A_HID])
        self.state(core, 'processing', owner=A)
        asked = []

        def recording_now():
            asked.append(1)
            return len(asked) > 1  # a recording started after the refusal was worded
        with patch.object(core, '_recording_now', side_effect=recording_now):
            core.notify('refused', {'reason': 'processing', 'pen': A, 'owner': A, 'key': '⑥', 'latched': False})
        self.assertFalse(self.of('refusal')[-1]['quiet'])
        self.assertEqual(len(asked), 2)
        self.assertNotIn('busy', self.sounds)

    def test_two_pens_of_one_model_are_told_apart_and_a_given_name_wins(self):
        core = self.make([A_HID, B_HID])
        self.state(core, 'recording', owner=B)
        core.notify('refused', {'reason': 'other_pen', 'pen': A, 'owner': B, 'key': '⑥', 'latched': False})
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['pen_label'], refusal['owner_label']), ('BS-OH085 #1', 'BS-OH085 #2'))
        self.assertEqual(refusal['hint'], 'BS-OH085 #2 正在录音，说完再按 ⑥')
        core.rename_instance(B_ID, '小王的笔')
        core.notify('refused', {'reason': 'other_pen', 'pen': A, 'owner': B, 'key': '⑥', 'latched': False})
        self.assertEqual(self.of('refusal')[-1]['hint'], '小王的笔正在录音，说完再按 ⑥')

    def test_without_the_capsule_the_main_window_says_it(self):
        core = self.make()
        core.prefs_set({'overlay': {'enabled': False}})
        core.notify('refused', {'reason': 'pv60_not_ready', 'pen': PV60, 'owner': None, 'key': '语音键', 'latched': False})
        self.assertEqual(self.of('notice'), ['PV60 还没准备好：正在连接接收器，几秒后再按语音键'])
        self.assertEqual(len(self.of('refusal')), 1)
        self.assertIn('busy', self.sounds)

    def test_the_wizard_key_test_shows_nothing_extra(self):
        core = self.make()
        core.notify('refused', {'reason': 'key_test', 'pen': A, 'owner': None, 'key': '⑥', 'latched': True})
        self.assertEqual((self.of('refusal'), self.of('notice'), self.sounds), ([], [], []))
        self.assertEqual(core.latches, {})

    def test_openless_busy_is_one_refusal_and_never_a_cue(self):
        # OpenLess is busy because another client (Tidepool's pen, its own hotkey on the PC
        # microphone) is in a session: someone may be talking, so only the capsule says it (plan
        # revision 6). Before: the 'busy' taps played through the speakers into that recording.
        core = self.make()
        self.control.last_source = 'pv60'
        self.state(core, 'starting', owner=PV60)  # the press that OpenLess turns down
        core.notify('busy', {'message': '另一台设备正在说话，请等它说完再按录音键', 'destination': 'input'})
        core.notify('refused', {'reason': 'engine_busy', 'pen': PV60, 'owner': None, 'key': '语音键', 'latched': False})
        [refusal] = self.of('refusal')
        self.assertEqual((refusal['reason'], refusal['title'], refusal['hint'], refusal['quiet']),
                         ('engine_busy', '另一台设备正在说话', '等它说完再按语音键', True))
        self.state(core, 'idle')
        core.notify('refused', {'reason': 'engine_busy', 'pen': PV60, 'owner': None, 'key': '语音键', 'latched': False})
        self.assertTrue(self.of('refusal')[-1]['quiet'])
        self.assertEqual(self.sounds, [], 'neither the busy taps nor the error cue')

    def test_two_presses_turned_down_by_openless_are_two_refusals(self):
        # The 0.12 controller says it once per press ('refused' only): a quick second press is
        # shown again (the capsule counts ×2), never taken for the same press told twice.
        core = self.make()
        refused = {'reason': 'engine_busy', 'pen': PV60, 'owner': None, 'key': '语音键', 'latched': False}
        core.notify('refused', refused)
        core.notify('refused', refused)
        self.assertEqual(len(self.of('refusal')), 2)
        core.notify('busy', {'message': '另一台设备正在说话'})  # an older controller's pair for one press
        core.notify('refused', refused)
        core.notify('refused', refused)  # and then a new press
        self.assertEqual(len(self.of('refusal')), 4)

    def test_a_ui_or_hotkey_press_names_no_pen(self):
        core = self.make([A_HID])
        self.state(core, 'recording', owner=PV60)
        core.notify('refused', {'reason': 'other_pen', 'pen': {'model': None, 'receiver': None}, 'owner': PV60,
                                'key': None, 'latched': False})
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['title'], refusal['hint'], refusal['pen_label']),
                         ('请稍候', 'PV60 正在录音，说完再按录音键', ''))
        self.state(core, 'idle')
        core.notify('refused', {'reason': 'pv60_retrying', 'pen': {'model': None, 'receiver': None}, 'owner': None,
                                'key': None, 'latched': False})
        self.assertEqual(self.of('refusal')[-1]['title'], 'PV60 还没准备好')

    def test_a_press_refused_before_it_started_is_said_on_the_capsule_too(self):
        # B14: a note with the hotkey bridge, or the Baseus receiver failing to open beside the
        # PV60, is refused before 'starting' (no reason given): no card was up, and the plain
        # notice reached only the main window. Still the error cue: pressing again will not help.
        core = self.make([A_HID])
        self.control.last_source = 'baseus'
        core.notify('refused', {'message': EXTERNAL_NOTES_NOTICE, 'destination': 'notes'})
        [refusal] = self.of('refusal')
        self.assertEqual({k: refusal[k] for k in ('reason', 'title', 'hint', 'pen_label', 'latched', 'quiet')},
                         {'reason': 'external_notes', 'title': '该软件只能输入到光标处', 'hint': '笔记请用豆包、百炼或 OpenLess',
                          'pen_label': 'BS-OH085', 'latched': False, 'quiet': False})
        self.assertEqual(self.of('notice'), [], 'the capsule is on: no second message in the main window')
        self.assertEqual(self.sounds, ['error'])
        core.notify('refused', {'message': 'BS-OH085 接收器的麦克风打不开', 'destination': 'input'})
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['reason'], refusal['title'], refusal['hint']), ('refused', '没有开始录音', 'BS-OH085 接收器的麦克风打不开'))
        core.prefs_set({'overlay': {'enabled': False}})
        core.notify('refused', {'message': EXTERNAL_NOTES_NOTICE, 'destination': 'notes'})
        self.assertEqual(self.of('notice'), [EXTERNAL_NOTES_NOTICE], 'without the capsule: the main window, in its own words')

    def test_with_the_real_controller_a_quick_note_with_the_hotkey_bridge(self):
        class Typing(FakeBackend):
            external, name = True, '闪电说'
        core = make_core(self.base, Typing(), events=self.events, sounds=self.sounds)
        self.addCleanup(core.close)
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle')
        for code in (0x7a, 0x00):  # ⑦: the other app cannot keep a note
            core.on_hid(event(code))
        wait_for(lambda: self.of('refusal'))
        self.assertEqual(self.of('refusal')[-1]['reason'], 'external_notes')
        self.assertNotIn('starting', [s['phase'] for s in self.of('state')], 'refused before any card was up')
        self.assertEqual(self.of('notice'), [])


class QuickNoteRefusalTests(CoreCase):
    """⑦ is decided in the core: its refusals take the same route as the controller's."""

    def test_paused_and_reconnecting(self):
        core = self.make([A_HID])
        core._quick_note(0x7a, {'id': A_ID, 'parent': None}, 'baseus')
        paused = self.of('refusal')[-1]
        self.assertEqual((paused['reason'], paused['title'], paused['hint'], paused['latched']),
                         ('paused', '语音输入已暂停', LATCH_HINT, True))
        self.assertEqual(self.control.unused, [({'id': A_ID, 'parent': None}, 'refused')])
        self.control.want_armed = True  # switched on, still connecting
        core._quick_note(None, None, 'pv60')
        self.assertEqual(self.of('refusal')[-1]['reason'], 'reconnecting')
        self.control.phase = 'error'
        core._quick_note(None, None, 'pv60')
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['title'], refusal['hint'], refusal['latched']),
                         ('正在重新连接 OpenLess', '连上后会响一声，再按这个键', False))
        self.assertEqual(self.of('notice'), [])
        self.assertEqual(self.control.commands, [], 'nothing was started')

    def test_busy_at_the_press_names_the_recording_pen_and_its_tail(self):
        core = self.make([A_HID])
        self.control.phase = 'recording'
        self.control.owner = {'model': 'pv60', 'id': None, 'stop': 12.5}  # its stop key was pressed
        busy = core._busy_elsewhere('baseus', {'id': A_ID, 'parent': None})
        self.assertEqual(busy, {'reason': 'tail', 'owner': PV60})
        self.control.phase, self.control.owner = 'idle', None  # over by the time the action runs
        core._quick_note(0x7a, {'id': A_ID, 'parent': None}, 'baseus', busy)
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['title'], refusal['hint'], refusal['quiet']), ('PV60 正在收尾', LATCH_HINT, True))
        self.assertEqual(self.control.commands, [])

    def test_the_controllers_own_reason_at_the_press_wins(self):
        # bridge.controller.busy_elsewhere says why under its lock (e.g. a cut tail is already
        # 'processing'); the core's guess from its fields only fills in the owner.
        core = self.make([A_HID])
        self.control.phase = 'recording'
        self.control.owner = {'model': 'pv60', 'id': None, 'stop': 12.5, 'cut': (1, 12.9)}
        self.control.busy_elsewhere = lambda model, receiver=None, epoch=None: 'processing'
        self.assertEqual(core._busy_elsewhere('baseus', {'id': A_ID, 'parent': None}),
                         {'reason': 'processing', 'owner': PV60})
        self.control.busy_elsewhere = lambda model, receiver=None, epoch=None: False
        self.assertFalse(core._busy_elsewhere('baseus', {'id': A_ID, 'parent': None}))

    def test_while_the_last_one_is_recognised(self):
        core = self.make([A_HID, B_HID])
        self.control.phase, self.control.owner = 'processing', {'model': 'baseus', 'id': B_ID, 'stop': 3.0}
        core._quick_note(0x7a, {'id': A_ID, 'parent': None}, 'baseus')
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['reason'], refusal['title'], refusal['pen_label']), ('processing', '上一段还在识别', 'BS-OH085 #1'))
        self.assertIn('busy', self.sounds)


# -- 2. the Baseus latch ----------------------------------------------------------------------
class LatchTests(CoreCase):
    def refuse_latch(self, core):
        core.notify('refused', {'reason': 'other_pen', 'pen': A, 'owner': PV60, 'key': '⑥', 'latched': True})

    def test_led_still_on_after_the_recording_is_pointed_out_once(self):
        core = self.make([A_HID])
        self.state(core, 'recording', owner=PV60)
        self.refuse_latch(core)
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['title'], refusal['hint']), ('PV60 正在录音', LATCH_HINT))
        self.assertTrue({i['id']: i for i in core.snapshot()['instances']}[A_ID]['latched'])
        self.assertTrue(self.of('instances')[-1][0]['latched'], 'the device list is told')
        self.state(core, 'processing', owner=PV60)
        self.assertEqual(self.of('latch'), [], 'still busy: not yet')
        self.state(core, 'idle')
        self.assertEqual(self.of('latch'), [{'kind': 'reminder', 'title': 'BS-OH085 笔灯还亮着', 'hint': '按一下 ⑥ 熄灭',
                                             'pen_label': 'BS-OH085'}])
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'idle')
        self.assertEqual(len(self.of('latch')), 1, 'only once')

    def test_refused_while_a_pv60_press_reserves_its_recording_is_pointed_out_too(self):
        # The PV60 press reserved the recording on its HID thread; the core still says idle.
        core = self.make([A_HID])
        self.state(core, 'idle')
        self.control.owner = {'model': 'pv60'}
        core.notify('refused', {'reason': 'starting', 'pen': A, 'owner': PV60, 'key': '⑥', 'latched': True})
        self.assertTrue(self.of('refusal')[-1]['quiet'])
        self.assertEqual(self.of('latch'), [], 'not before that recording')
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'recording', owner=PV60, mic='live')
        self.state(core, 'processing', owner=PV60)
        self.state(core, 'idle')
        self.assertEqual([e['kind'] for e in self.of('latch')], ['reminder'])

    def test_a_refusal_handled_after_that_recording_ended_is_not_pointed_out_again(self):
        # Codex final review: the refused press was handled only once the PV60's recording was over
        # (nothing records, the controller owns nothing). Before, its reminder waited for the next
        # recording's end. The refusal, shown now, already says how to put the LED out.
        core = self.make([A_HID])
        self.state(core, 'idle')
        self.refuse_latch(core)
        self.assertEqual(self.of('refusal')[-1]['hint'], LATCH_HINT)
        self.assertEqual(self.of('latch'), [])
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'recording', owner=PV60, mic='live')
        self.state(core, 'idle')
        self.assertEqual(self.of('latch'), [], 'never after the next recording')
        self.assertEqual(core.latches, {A_ID: 'BS-OH085'}, 'its own 75 is still confirmed')
        core.notify('latch_off', {'pen': A, 'idle': True, 'key': '⑥'})
        self.assertEqual([e['kind'] for e in self.of('latch')], ['off'])

    def test_an_older_controllers_openless_busy_pair_still_remembers_the_latch(self):
        # Codex final review: the second of the pair ('busy', then 'refused' latched) is not shown
        # again - but before, it returned before its latch was remembered, so the pen's 75 that
        # puts the LED out was taken for a lost start.
        core = self.make([A_HID])
        self.control.last_source = 'baseus'
        core.notify('busy', {'message': '另一台设备正在说话'})
        core.notify('refused', {'reason': 'engine_busy', 'pen': A, 'owner': None, 'key': '⑥', 'latched': True})
        self.assertEqual(len(self.of('refusal')), 1, 'one press told twice: shown once')
        self.assertEqual(core.latches, {A_ID: 'BS-OH085'})
        self.assertTrue({i['id']: i for i in core.snapshot()['instances']}[A_ID]['latched'])
        core.notify('latch_off', {'pen': A, 'idle': True, 'key': '⑥'})
        self.assertEqual([e['kind'] for e in self.of('latch')], ['off'])

    def test_the_pens_own_mic_off_report_is_confirmed_with_a_soft_tick(self):
        core = self.make([A_HID])
        self.state(core, 'recording', owner=PV60)
        self.refuse_latch(core)
        self.state(core, 'idle')
        core.notify('latch_off', {'pen': A, 'idle': True})
        self.assertEqual(self.of('latch')[-1], {'kind': 'off', 'title': 'BS-OH085 笔麦已关闭', 'hint': '再按 ⑥ 开始说话',
                                                'pen_label': 'BS-OH085'})
        self.assertEqual(self.sounds[-1], 'latch_off')
        self.assertFalse({i['id']: i for i in core.snapshot()['instances']}[A_ID]['latched'])
        self.assertEqual(core.latches, {})

    def test_mic_off_while_another_pen_records_is_silent(self):
        core = self.make([A_HID])
        self.state(core, 'recording', owner=PV60)
        self.refuse_latch(core)
        core.notify('latch_off', {'pen': A, 'idle': False, 'key': '⑥'})
        self.assertEqual(self.of('latch')[-1]['hint'], '')
        self.assertNotIn('latch_off', self.sounds)
        self.state(core, 'idle')
        self.assertEqual([e['kind'] for e in self.of('latch')], ['off'], 'switched off: no reminder')

    def test_with_the_real_controller_two_baseus_pens(self):
        # End to end through bridge.controller: B records, A's ⑥ (74) is refused and its latch is
        # on; once B's recording is over that is pointed out; A's 75 confirms it with the soft tick.
        from bridge.controller import Controller
        capture, opened = capture_log()
        backend = FakeBackend()
        core = make_core(self.base, backend, events=self.events, sounds=self.sounds, capture=capture,
                         device_tree=FakeTree(PARENTS))
        self.addCleanup(core.close)
        self.assertIsInstance(core.controller, Controller)
        core._devices_changed(found(A_HID, B_HID))
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle')
        press(core, B_HID, 0x74)
        wait_for(lambda: core.controller.phase == 'recording')
        press(core, A_HID, 0x74)
        wait_for(lambda: self.of('refusal'))
        refusal = self.of('refusal')[-1]
        self.assertEqual({k: refusal[k] for k in ('reason', 'title', 'hint', 'pen_label', 'owner_label', 'latched', 'quiet')},
                         {'reason': 'other_pen', 'title': 'BS-OH085 #2 正在录音', 'hint': LATCH_HINT, 'pen_label': 'BS-OH085 #1',
                          'owner_label': 'BS-OH085 #2', 'latched': True, 'quiet': True})
        self.assertNotIn('busy', self.sounds)
        self.assertTrue({i['id']: i for i in core.snapshot()['instances']}[A_ID]['latched'])
        opened[-1].callback(b'\x01\x00' * 800)
        press(core, B_HID, 0x75)
        wait_for(lambda: core.controller.phase == 'processing')
        backend.incoming.put({'type': 'result', 'text': '好'})
        wait_for(lambda: self.of('latch'))
        self.assertEqual(self.of('latch')[-1]['kind'], 'reminder')
        press(core, A_HID, 0x75)
        wait_for(lambda: len(self.of('latch')) == 2)
        self.assertEqual(self.of('latch')[-1], {'kind': 'off', 'title': 'BS-OH085 笔麦已关闭', 'hint': '再按 ⑥ 开始说话',
                                                'pen_label': 'BS-OH085 #1'})
        wait_for(lambda: 'latch_off' in self.sounds)
        self.assertFalse({i['id']: i for i in core.snapshot()['instances']}[A_ID]['latched'])
        self.assertEqual(self.of('notice'), [], 'the capsule is on: nothing for the main window')

    def test_a_latch_openless_turns_down_is_not_pointed_out_again_at_once(self):
        # Tidepool talks into OpenLess; ⑥ (74) is refused as engine_busy after its own 'starting'.
        # Nothing of ours was recording: the refusal already says how to put the LED out, and the
        # end of the other device's recording is not seen here. Before, the idle right after the
        # refusal repeated it as the "LED still on" reminder.
        core = self.make([A_HID])
        self.control.last_source = 'baseus'
        self.state(core, 'starting', owner=A)
        core.notify('refused', {'reason': 'engine_busy', 'pen': A, 'owner': None, 'key': '⑥', 'latched': True})
        self.state(core, 'idle')
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['title'], refusal['hint'], refusal['latched']), ('另一台设备正在说话', LATCH_HINT, True))
        self.assertEqual(self.of('latch'), [])
        self.assertEqual(core.latches, {A_ID: 'BS-OH085'}, 'its own 75 is still confirmed')
        core.notify('latch_off', {'pen': A, 'idle': True, 'key': '⑥'})
        self.assertEqual([e['kind'] for e in self.of('latch')], ['off'])

    def test_with_the_real_controller_openless_busy_is_silent_and_reminds_of_nothing(self):
        class Busy(FakeBackend):
            def start(inner):
                inner.calls.append('start')
                raise BackendBusy('OpenLess 正忙')
        core = make_core(self.base, Busy(), events=self.events, sounds=self.sounds)
        self.addCleanup(core.close)
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle')
        self.sounds.clear()
        for code in (0x74, 0x00):  # ⑥ while Tidepool is talking: the firmware latches the microphone on
            core.on_hid(event(code))
        wait_for(lambda: self.of('refusal'))
        wait_for(lambda: core.controller.phase == 'idle' and self.of('state')[-1]['phase'] == 'idle')
        refusal = self.of('refusal')[-1]
        self.assertEqual((refusal['reason'], refusal['latched'], refusal['quiet']), ('engine_busy', True, True))
        time.sleep(.1)
        self.assertEqual(self.of('latch'), [])
        self.assertNotIn('busy', self.sounds)
        for code in (0x75, 0x00):  # the user puts the LED out
            core.on_hid(event(code))
        wait_for(lambda: self.of('latch'))
        self.assertEqual(self.of('latch')[-1]['kind'], 'off')

    def test_cleared_when_that_pen_records_or_is_unplugged(self):
        core = self.make([A_HID])
        self.state(core, 'processing', owner=PV60)
        self.refuse_latch(core)
        self.state(core, 'starting', owner=A)  # its latch was reset some other way and it records now
        self.assertEqual(core.latches, {})
        self.state(core, 'idle')
        self.assertEqual(self.of('latch'), [])
        self.state(core, 'recording', owner=PV60)
        self.refuse_latch(core)
        core._devices_changed(found())
        self.assertEqual(core.latches, {})
        self.state(core, 'idle')
        self.assertEqual(self.of('latch'), [])


class MicOffTests(CoreCase):
    """A pen's 75 / 7b while nothing records and no refusal is remembered for it: its start report
    was lost, or the setup wizard's key test switched the microphone on (controller 'mic_off')."""

    def test_a_lost_start_is_said_on_the_capsule(self):
        # B37: the pen's 74 was lost, so its next ⑥ (75) only switched its microphone off. The stop
        # cue said the press arrived; why nothing records reached only the main window (a toast,
        # in the tray most of the time).
        core = self.make([A_HID])
        core.notify('mic_off', MIC_OFF_NOTICE)
        self.assertEqual(self.of('latch'), [{'kind': 'off', 'title': 'BS-OH085 笔麦已关闭', 'hint': '再按 ⑥ 开始说话',
                                             'pen_label': 'BS-OH085'}])
        self.assertEqual(self.sounds, ['stop'])
        self.assertEqual(self.of('notice'), [], 'the capsule is on: no second message in the main window')
        core.notify('mic_off', QUICK_MIC_OFF_NOTICE)
        self.assertEqual(self.of('latch')[-1]['hint'], '再短按 ⑦ 记闪念笔记')
        core.notify('mic_off', TESTED_MIC_OFF_NOTICE)  # the wizard's key test had switched it on
        self.assertEqual(self.of('latch')[-1]['hint'], '再按 ⑥ 开始说话')

    def test_without_the_capsule_the_main_window_keeps_the_whole_explanation(self):
        core = self.make()
        core.prefs_set({'overlay': {'enabled': False}})
        core.notify('mic_off', MIC_OFF_NOTICE)
        self.assertEqual(self.of('notice'), [MIC_OFF_NOTICE])
        self.assertEqual(len(self.of('latch')), 1)

    def test_a_mic_off_and_a_latch_off_are_one_press_only_within_0_3_s(self):
        # Codex final review: within a second, another pen's 75 lost its tick.
        core = self.make([A_HID, B_HID])
        core.notify('mic_off', MIC_OFF_NOTICE)
        core.notify('latch_off', {'pen': A, 'idle': True, 'key': '⑥'})
        self.assertEqual(self.sounds, ['stop'], 'one press, one cue')
        core.mic_off_at -= .5  # another pen's 75, half a second on
        core.notify('latch_off', {'pen': B, 'idle': True, 'key': '⑥'})
        self.assertEqual(self.sounds, ['stop', 'latch_off'])

    def test_with_the_real_controller_a_lone_75(self):
        core = make_core(self.base, FakeBackend(), events=self.events, sounds=self.sounds)
        self.addCleanup(core.close)
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle')
        for code in (0x75, 0x00):
            core.on_hid(event(code))
        wait_for(lambda: self.of('latch'))
        self.assertEqual(self.of('latch')[-1], {'kind': 'off', 'title': 'BS-OH085 笔麦已关闭', 'hint': '再按 ⑥ 开始说话',
                                                'pen_label': 'BS-OH085'})
        wait_for(lambda: 'stop' in self.sounds)
        self.assertEqual(self.of('notice'), [])


# -- 3. cues -----------------------------------------------------------------------------------
class CueTests(unittest.TestCase):
    def test_busy_is_two_short_taps_at_one_pitch_and_latch_off_one_tick(self):
        busy = SOUNDS['busy']
        self.assertEqual(len(busy), 2)
        self.assertEqual({part[0] for part in busy}, {NOTE['E5']})
        self.assertTrue(all(part[2] <= .12 for part in busy), 'shorter than the whisper syllable length')
        self.assertEqual(len(SOUNDS['latch_off']), 1)
        for name in ('busy', 'latch_off'):
            with wave.open(io.BytesIO(render(name, 'low'))) as file:
                self.assertEqual((file.getnchannels(), file.getsampwidth()), (1, 2))
                self.assertLess(file.getnframes() / file.getframerate(), 1.5)
        self.assertNotEqual(render('busy', 'low'), render('error', 'low'))
        self.assertNotEqual(render('busy', 'low'), render('stop', 'low'))

    def test_play_takes_a_volume_for_one_cue(self):
        with tempfile.TemporaryDirectory() as folder:
            played = []
            sounds = Sounds(folder, lambda: {'enabled': True, 'volume': 'high'}, player=lambda path: played.append(path.name))
            sounds._path = lambda name, volume: Path(folder) / ('%s-%s.wav' % (name, volume))
            self.assertTrue(sounds.play('busy', volume='low'))
            self.assertTrue(sounds.play('latch_off'))
            self.assertTrue(sounds.play('tool', volume='deafening'))  # not a volume: the user's
            self.assertEqual(played, ['busy-low.wav', 'latch_off-high.wav', 'tool-high.wav'])
            self.assertGreater(sounds.last_played, time.monotonic() - 5)


# -- 4. the PV60 start cue waits for its microphone --------------------------------------------
class StartCueTests(CoreCase):
    def test_a_pv60_recording_is_cued_when_its_microphone_is_heard(self):
        core = self.make()
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'recording', owner=PV60, mic='warming')
        self.state(core, 'recording', owner=PV60, mic='slow')  # still opening: honestly no cue
        self.assertNotIn('start_input', self.sounds)
        self.state(core, 'recording', owner=PV60, mic='live')
        self.assertEqual(self.sounds, ['start_input'])
        self.state(core, 'recording', owner=PV60, mic='live', tail=True)
        self.state(core, 'processing', owner=PV60)
        self.assertEqual(self.sounds, ['start_input', 'stop'])
        states = self.of('state')
        self.assertEqual(states[1]['mic'], 'warming')
        self.assertEqual(states[3]['mic'], 'live')
        self.assertTrue(states[4]['tail'])
        self.assertEqual({s.get('owner_label') for s in states}, {'PV60'})

    def test_heard_before_the_stop_it_is_cued_as_usual(self):
        core = self.make()
        self.control.owner = {'model': 'pv60', 'id': None, 'stop': None}
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'recording', owner=PV60, mic='warming')
        self.state(core, 'recording', owner=PV60, mic='live')
        self.control.owner['stop'] = 12.5
        self.state(core, 'recording', owner=PV60, mic='live', tail=True)
        self.state(core, 'processing', owner=PV60)
        self.assertEqual(self.sounds, ['start_input', 'stop'])

    def test_a_pv60_microphone_first_heard_after_the_stop_gets_no_start_cue(self):
        # Pressed again ~0.5 s after the first press, before the cold microphone was heard: its
        # first audio comes in during the tail. 'start' after the stop key would be backwards; the
        # stop cue alone answers the second press.
        core = self.make()
        self.control.owner = {'model': 'pv60', 'id': None, 'stop': None}
        self.state(core, 'starting', owner=PV60)
        self.state(core, 'recording', owner=PV60, mic='warming')
        self.control.owner['stop'] = 12.5
        self.state(core, 'recording', owner=PV60, mic='warming', tail=True)
        self.state(core, 'recording', owner=PV60, mic='live', tail=True)
        self.state(core, 'processing', owner=PV60)
        self.assertEqual(self.sounds, ['stop'])

    def test_nor_when_the_heard_buffer_and_the_cut_come_together(self):
        # A capture burst: the heard buffer and the one that cuts are handled before the 'live'
        # state goes out, so it carries no tail. Or the stop was pressed while the engine started
        # and the tail was cut before it was ready. Its stop key was pressed all the same.
        for burst in (True, False):
            with self.subTest(burst=burst):
                self.sounds.clear()
                core = self.make()
                self.control.owner = {'model': 'pv60', 'id': None, 'stop': None}
                self.state(core, 'starting', owner=PV60)
                if burst:
                    self.state(core, 'recording', owner=PV60, mic='warming')
                    self.control.owner['stop'] = 12.5
                    self.state(core, 'recording', owner=PV60, mic='warming', tail=True)
                    self.control.owner['cut'] = (1, 13.05)
                else:
                    self.control.owner.update(stop=12.5, cut=(1, 13.05))
                self.state(core, 'recording', owner=PV60, mic='live')
                self.state(core, 'processing', owner=PV60)
                self.assertEqual(self.sounds, ['stop'])

    def test_other_pens_are_cued_when_the_engine_confirmed_as_before(self):
        core = self.make([A_HID])
        self.state(core, 'starting', owner=A)
        self.state(core, 'recording', owner=A)
        self.state(core, 'recording', owner=A, tail=True)
        self.assertEqual(self.sounds, ['start_input'])
        self.assertEqual(self.of('state')[0]['owner_label'], 'BS-OH085')
        self.state(core, 'idle')
        self.assertNotIn('owner_label', self.of('state')[-1])


# -- 5. latency kept --------------------------------------------------------------------------
LATENCY = {'stop_to_text_ms': 1012.37, 'tail_ms': 550, 'start_ms': 180, 'mic_ms': 420, 'partials': 4,
           'first_partial_ms': None, 'engine': 'OpenLess'}


class LatencyTests(CoreCase):
    def test_each_recordings_latency_reaches_usage_and_status_json(self):
        core = self.make()
        core.notify('session_metrics', {'audio_seconds': 4.2, 'speech_seconds': 3.1, 'ended': 1000.0,
                                        'outcome': 'completed', 'latency': LATENCY})
        session = core.snapshot()['usage']['recent_sessions'][-1]
        self.assertEqual(session, {'audio_seconds': 4.2, 'speech_seconds': 3.1, 'ended': 1000.0, 'outcome': 'completed',
                                   'latency': {**LATENCY, 'stop_to_text_ms': 1012.4}})
        core._write_status()
        status = json.loads((self.base / 'runtime' / 'status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['recent_sessions'][-1]['latency'], session['latency'])
        self.assertEqual(status['latency'], session['latency'])
        self.assertEqual(self.of('session_metrics'), [], 'bookkeeping only')

    def test_the_ledger_keeps_numbers_only(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = UsageLedger(Path(folder) / 'usage.json', lambda: 1000, lambda: 1000)
            ledger.session({'audio_seconds': 1, 'speech_seconds': 1, 'ended': 1, 'outcome': 'completed',
                            'latency': {'partials': 0, 'engine': 'x' * 80, 'text': '说的话', 'flag': True,
                                        'Bad-Key': 3, 'asr_ms': 512.04}})
            ledger.session({'audio_seconds': 2, 'outcome': 'empty'})
            first, second = ledger.data['recent_sessions']
            self.assertEqual(first['latency'], {'partials': 0, 'engine': 'x' * 40, 'asr_ms': 512.0})
            self.assertEqual(second, {'audio_seconds': 2, 'speech_seconds': None, 'ended': None, 'outcome': 'empty'})
            reopened = UsageLedger(Path(folder) / 'usage.json', lambda: 1000, lambda: 1000)
            self.assertEqual(reopened.warning, '')
            self.assertEqual(reopened.data['recent_sessions'][0]['latency']['asr_ms'], 512.0)


# -- 6. the OpenLess slow channel ----------------------------------------------------------------
def metrics(took, partials=0, audio=4.0, speech=3.0, outcome='completed', tail=None):
    latency = {} if took is None else {'stop_to_text_ms': took, 'tail_ms': tail, 'partials': partials, 'engine': 'OpenLess'}
    return {'audio_seconds': audio, 'speech_seconds': speech, 'ended': 1.0, 'outcome': outcome, 'latency': latency}


class SlowChannelTests(CoreCase):
    def make(self, *args, supported=True, **kwargs):
        core = super().make(*args, **kwargs)
        if supported:
            core.upstream.supported()  # this OpenLess forwards live text (openless-live-text.json)
        return core

    def recording(self, core, took, live=0, final=False, **kwargs):
        """One OpenLess recording: `live` partials while it records, `final` its closing words.
        The metrics count both, as bridge.controller does."""
        self.state(core, 'starting')
        for n in range(live):
            core.notify('partial', {'session': 's', 'text': '说' * (n + 1), 'final': False, 'source': 'remote'})
        if final:
            core.notify('partial', {'session': 's', 'text': '说完了', 'final': True, 'source': 'remote'})
        core.notify('session_metrics', metrics(took, partials=live + final, **kwargs))

    def test_two_slow_recordings_in_a_row_give_one_notice_per_run(self):
        core = self.make()
        self.recording(core, 3000)  # 1.5 s + 0.15 × 4 s = 2.1 s < 3.0 s, no live text
        self.assertEqual(self.of('notice'), [])
        core.notify('session_metrics', metrics(None))  # not measured: no evidence, so the run is broken
        self.recording(core, 2900)
        self.assertEqual(self.of('notice'), [], '"twice in a row" must be true of the last two recordings')
        self.recording(core, 2800)
        [notice] = self.of('notice')
        self.assertIn('录音期间没有收到 OpenLess 的流式文字', notice)
        self.assertIn('2.9 秒和 2.8 秒', notice)
        self.assertIn('「语音识别渠道」', notice)
        self.assertIn('内置豆包', notice)
        for _ in range(3):
            self.recording(core, 5000)
        self.assertEqual(len(self.of('notice')), 1)

    def test_live_text_short_speech_or_a_fast_answer_breaks_the_run(self):
        core = self.make()
        for between in ({'live': 2}, {'speech': 2.0}, {'took': 2000}, {'took': 2100}):
            self.recording(core, 3000)
            self.recording(core, **{'took': 3000, **between})
        self.recording(core, 3000)
        self.recording(core, 3000, outcome='empty')  # not a finished recording: breaks the run too
        self.recording(core, 3000)
        self.assertEqual(self.of('notice'), [])

    def test_no_notice_while_this_openless_sends_no_live_text_at_all(self):
        # OpenLess without #1147 forwards no live text whatever its channel: "none while recording"
        # tells nothing apart, and the user may be on the streaming channel already.
        core = self.make(supported=False)
        for _ in range(3):
            self.recording(core, 4000)
        self.assertEqual(self.of('notice'), [])

    def test_the_tail_wait_is_not_counted_against_openless(self):
        # The PV60's 0.55 s tail is DotVoice's own wait: OpenLess answering 1.75 s and 1.7 s after
        # the cut is under its 1.5 s + 0.15 × 3.4 s = 2.01 s. The notice still says stop -> text.
        core = self.make()
        self.recording(core, 2300, tail=550, audio=3.4, speech=2.8)
        self.recording(core, 2250, tail=550, audio=3.4, speech=2.8)
        self.assertEqual(self.of('notice'), [])
        self.recording(core, 2400, tail=150, audio=3.4, speech=2.8)
        self.recording(core, 2300, tail=150, audio=3.4, speech=2.8)
        [notice] = self.of('notice')
        self.assertIn('2.4 秒和 2.3 秒', notice)

    def test_openless_own_final_words_are_not_live_text(self):
        # With live text forwarded, OpenLess sends its final words on every channel; a file
        # channel or 停止后再识别 still sends nothing while the user speaks.
        core = self.make()
        self.recording(core, 3000, final=True)
        self.recording(core, 2900, final=True)
        self.assertEqual(len(self.of('notice')), 1)

    def test_only_for_openless(self):
        core = self.make()
        core.engine_kind = 'volc'
        core.notify('session_metrics', metrics(4000))
        core.notify('session_metrics', metrics(4000))
        self.assertEqual(self.of('notice'), [])
        core.engine_kind = 'openless'  # OpenLess, another engine, OpenLess: never "two in a row"
        core.notify('session_metrics', metrics(4000))
        core.engine_kind = 'volc'
        core.notify('session_metrics', metrics(4000))
        core.engine_kind = 'openless'
        core.notify('session_metrics', metrics(4000))
        self.assertEqual(self.of('notice'), [])


# -- 7. keep-awake ---------------------------------------------------------------------------
class FakeAwake:
    def __init__(self, wanted=True):
        self.wanted, self.calls = wanted, []

    @property
    def running(self):
        return self.wanted

    def awake(self, settle=1.0):
        return self.wanted

    def start(self):
        self.wanted = True
        self.calls.append('start')

    def stop(self):
        self.wanted = False
        self.calls.append('stop')

    def refresh(self):
        pass

    def feed(self):
        return True


class SlowAwake(FakeAwake):
    """A reopen that takes a while (waveOutOpen on a sleeping Bluetooth speaker)."""

    def __init__(self):
        super().__init__(wanted=False)
        self.opening, self.release = threading.Event(), threading.Event()

    def start(self):
        self.opening.set()
        self.release.wait(2)
        super().start()


class KeepAwakeTests(CoreCase):
    def make_awake(self, battery=True):
        core = self.make()
        fake = patch.object(core_module, 'sound_player_is_fake', lambda sounds: False)
        fake.start()
        self.addCleanup(fake.stop)
        core.keep_awake = FakeAwake()
        core.power = (lambda: battery) if not callable(battery) else battery
        self.plug(core)
        return core

    @staticmethod
    def plug(core, model='baseus'):
        """These are about a pen that is plugged in (0.14.14: without one the stream does not play)."""
        core.device_options = [{**d, 'present': d['id'] == model} for d in core.device_options]

    def test_on_battery_it_stops_after_30_idle_minutes_and_a_pen_press_restarts_it(self):
        core = self.make_awake()
        core.pen_active_at = time.monotonic() - 29 * 60
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [])
        core.pen_active_at = time.monotonic() - 31 * 60
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, ['stop'])
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, ['stop'], 'stopped once')
        core.on_hid({'kind': 0, 'mouse': {'dx': 3, 'dy': 0}})  # the pen moves
        wait_for(lambda: core.keep_awake.calls == ['stop', 'start'])
        self.assertFalse(core.keep_awake_idle)

    def test_pen_reports_while_it_reopens_start_one_thread(self):
        # The air mouse reports ~100 times a second; before, each report during the reopen started
        # another 'keep-awake' thread (the flags only said "awake" once the open had returned).
        core = self.make_awake()
        core.keep_awake = slow = SlowAwake()
        self.addCleanup(slow.release.set)
        core.pen_active_at = time.monotonic() - 3600
        core.keep_awake_idle = True  # stopped on battery for idleness
        earlier = {t for t in threading.enumerate() if t.name == 'keep-awake'}
        core._pen_active()
        self.assertTrue(slow.opening.wait(1))
        for _ in range(30):
            core._pen_active()
        self.assertEqual(len({t for t in threading.enumerate() if t.name == 'keep-awake'} - earlier), 1)
        slow.release.set()
        wait_for(lambda: slow.calls == ['start'] and not core.keep_awake_waking)
        self.assertFalse(core.keep_awake_idle)
        core._pen_active()
        self.assertEqual(slow.calls, ['start'])

    def test_a_press_while_the_idle_stream_stops_starts_it_again(self):
        # The ticker decided "idle" a moment before a press: the stream it stops is wanted again
        # at once (that press saw it still running and woke nothing).
        core = self.make_awake()
        core.pen_active_at = time.monotonic() - 31 * 60
        stop = core.keep_awake.stop

        def stop_as_a_pen_is_pressed():
            stop()
            core._pen_active()
        core.keep_awake.stop = stop_as_a_pen_is_pressed
        core._tick_keep_awake({})
        wait_for(lambda: core.keep_awake.calls == ['stop', 'start'])
        self.assertFalse(core.keep_awake_idle)

    def test_kept_while_recording_or_a_cue_plays_and_an_arm_restarts_it(self):
        core = self.make_awake()
        core.pen_active_at = time.monotonic() - 3600
        self.state(core, 'recording', owner=PV60)
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [])
        self.state(core, 'idle')
        core.sounds.last_played = time.monotonic()
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [])
        core.sounds.last_played -= 10
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, ['stop'])
        core.smoke = False
        with patch.object(self.control, 'command'):
            core._action('arm')
        wait_for(lambda: core.keep_awake.calls == ['stop', 'start'])

    def test_a_cue_keeps_a_running_stream_but_never_starts_a_stopped_one(self):
        core = self.make_awake()
        core.pen_active_at = time.monotonic() - 3600
        core.keep_awake.wanted = False  # stopped for idleness
        core.keep_awake_idle = True
        core.sounds.last_played = time.monotonic()  # e.g. the engine reconnected: its cue just played
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, [], 'too late to wake the device for that cue anyway')

    def test_a_refresh_keeps_the_time_the_device_has_been_awake(self):
        from bridge.sounds import KeepAwake
        awake = KeepAwake()
        awake.wanted, awake.handle, awake.started_at = True, object(), time.monotonic() - 600

        def reopen():
            awake.handle, awake.started_at = object(), time.monotonic()
            return True
        awake._close = lambda: setattr(awake, 'handle', None)
        awake._start = reopen
        awake.refresh()  # the 10-minute follow of the default output device
        self.assertTrue(awake.awake(), 'no lead-in silence after a refresh of a running stream')

    def test_on_mains_or_when_the_power_state_is_unknown_it_stays_on(self):
        def broken():
            raise OSError('no power API')
        for power in (False, broken):
            with self.subTest(power=power):
                core = self.make_awake(battery=power)
                core.pen_active_at = time.monotonic() - 10 * 3600
                core._tick_keep_awake({})
                self.assertEqual(core.keep_awake.calls, [])

    def test_switched_off_in_settings_it_never_starts_on_a_press(self):
        core = self.make_awake()
        core.prefs.update({'sounds': {'keep_awake': False}})
        core._tick_keep_awake({})
        self.assertEqual(core.keep_awake.calls, ['stop'])
        self.assertFalse(core.keep_awake_idle)
        core.on_hid({'kind': 0, 'mouse': {'dx': 3, 'dy': 0}})
        time.sleep(.1)
        self.assertEqual(core.keep_awake.calls, ['stop'])


# -- 8. disk writes ----------------------------------------------------------------------------
class UsageWriteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'usage.json'
        self.now = 1000.0
        self.ledger = UsageLedger(self.path, lambda: self.now, lambda: self.now)

    def step(self, seconds, phase=None, **kwargs):
        self.now += seconds
        self.ledger.tick(phase, **kwargs)

    def test_saved_every_10_minutes_while_armed_and_at_once_on_a_switch_or_a_recordings_end(self):
        self.step(1, 'idle')  # switched on: kept at once
        saved = self.path.read_text(encoding='utf-8')
        for phase in ('starting', 'recording', 'processing', 'idle'):
            self.step(30, phase)  # the phases of one recording are not each a write
        self.assertEqual(self.path.read_text(encoding='utf-8'), saved)
        self.ledger.session({'audio_seconds': 1, 'speech_seconds': 1, 'ended': 1, 'outcome': 'completed'})
        saved = self.path.read_text(encoding='utf-8')
        self.step(2)
        self.step(SAVE_EVERY - 30)
        self.assertEqual(self.path.read_text(encoding='utf-8'), saved, 'not 30 s any more')
        self.step(31)
        self.assertNotEqual(self.path.read_text(encoding='utf-8'), saved)
        saved = self.path.read_text(encoding='utf-8')
        self.step(1, 'disconnected')  # paused: kept at once
        self.assertNotEqual(self.path.read_text(encoding='utf-8'), saved)

    def test_a_deferred_switch_is_saved_by_save_pending_and_the_file_is_compact(self):
        self.step(1, 'idle', defer=True)
        self.assertFalse(self.path.exists())
        self.ledger.save_pending()
        text = self.path.read_text(encoding='utf-8')
        self.assertNotIn('\n', text)
        self.assertNotIn('": ', text)
        self.assertEqual(json.loads(text)['version'], 1)
        self.assertFalse(self.ledger.pending)


class StatusWriteTests(CoreCase):
    def test_written_when_it_changes_and_as_a_60_s_heartbeat(self):
        core = self.make()
        self.assertTrue(core._write_status(only_changed=True))
        self.assertFalse(core._write_status(only_changed=True), 'only its time moved')
        core.ledger.data['battery'] = {'percent': 80, 'reported_at': 1.0, 'source': 'baseus_hid'}
        self.assertTrue(core._write_status(only_changed=True))
        core.ledger.data['battery'] = {'percent': 80, 'reported_at': 2.0, 'source': 'baseus_hid'}
        core.pv60_status = {'state': 'ready', 'pen_at': 5.0}
        self.assertTrue(core._write_status(only_changed=True), 'the PV60 standby changed')
        core.pv60_status = {'state': 'ready', 'pen_at': 6.0, 'pen_what': 'reply', 'reply': '00 18 / 01'}
        self.assertFalse(core._write_status(only_changed=True),
                         'a re-reported battery and the pen in use (time, replies) are no change')
        self.state(core, 'idle')
        self.assertTrue(core._write_status(only_changed=True))
        core.status_at -= 61
        self.assertTrue(core._write_status(only_changed=True), 'heartbeat')
        self.assertTrue(core._write_status(), 'a direct call always writes')


IDLE = 'keepalive since %s: ping ×%d · ret 33 · write ≤%.1f ms · ping interval ≤%d ms · no replies'


class TraceMergeTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_790_000_000.0
        self.trace = PV60Trace(wall=lambda: self.now)

    def minute(self, n, since, pings, write=4.5, gap=219, text=None):
        self.now += 60
        self.trace.write(text or IDLE % (since, pings, write, gap), key=('keepalive', n))

    def lines(self):
        return self.trace.text().splitlines()

    def test_idle_minutes_share_one_line_with_a_time_range(self):
        self.trace.write('ready 640 ms after start')
        self.minute(1, '10:00:00.000', 100)
        self.trace.write(IDLE % ('10:00:00.000', 276, 15.8, 235), key=('keepalive', 1))  # the minute goes on
        self.minute(2, '10:01:00.100', 277, write=4.3, gap=234)
        self.minute(3, '10:02:00.200', 10, write=3.0, gap=200)
        lines = self.lines()
        self.assertEqual(len(lines), 2, lines)  # before 0.12: one line per minute
        merged = lines[1]
        self.assertIn('keepalive since 10:00:00.000–', merged)
        self.assertIn('(3 min idle)', merged)
        self.assertIn('ping ×563', merged)
        self.assertIn('ret 33', merged)
        self.assertIn('write ≤15.8 ms', merged)
        self.assertIn('ping interval ≤235 ms', merged)
        self.assertTrue(merged.endswith('no replies'))

    def test_a_minute_that_hears_the_pen_gets_its_own_line(self):
        self.minute(1, '10:00:00.000', 276)
        self.minute(2, '10:01:00.000', 276)
        self.minute(3, '10:02:00.000', 0, text='keepalive since 10:02:00.000: ping ×40 · ret 33 · write ≤4.0 ms · '
                                               'replies 00 00 / 00 ×5')
        self.minute(4, '10:03:00.000', 276)
        lines = self.lines()
        self.assertEqual(len(lines), 3, lines)
        self.assertIn('(2 min idle)', lines[0])
        self.assertIn('ping ×552', lines[0])
        self.assertIn('replies', lines[1])
        self.assertIn('keepalive since 10:03:00.000: ping ×276', lines[2])

    def test_idle_minutes_keep_their_line_when_the_next_one_turns_busy_midway(self):
        self.minute(1, '10:00:00.000', 276)
        self.minute(2, '10:01:00.000', 100)
        self.trace.write('keepalive since 10:01:00.000: ping ×120 · ret 33 · write ≤4.0 ms · replies 01 02 / 18 ×1',
                         key=('keepalive', 2))
        lines = self.lines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn('keepalive since 10:00:00.000', lines[0])
        self.assertIn('ping ×276', lines[0])
        self.assertIn('replies 01 02', lines[1])

    def test_other_lines_between_minutes_are_never_swallowed(self):
        self.minute(1, '10:00:00.000', 276)
        self.trace.rx(b'\x01\x02')
        self.minute(2, '10:01:00.000', 276)
        self.assertEqual(len(self.lines()), 3)


# -- 9. the PV60 hold mode is retired ------------------------------------------------------------
class Pv60HoldTests(CoreCase):
    def test_a_saved_hold_mode_is_read_and_saved_as_toggle(self):
        runtime = self.base / 'runtime'
        runtime.mkdir(parents=True)
        (runtime / 'devices.json').write_text(json.dumps({'device': 'pv60', 'mode': 'hold', 'pv60_mode': 'hold'}),
                                              encoding='utf-8')
        core = self.make()
        self.assertEqual((core.preference, core.mode, core.pv60_mode), ('pv60', 'toggle', 'toggle'))
        saved = json.loads((runtime / 'devices.json').read_text(encoding='utf-8'))
        self.assertEqual(saved, {'device': 'pv60', 'mode': 'toggle', 'pv60_mode': 'toggle'})

    def test_select_device_takes_an_older_pages_hold_as_toggle(self):
        core = self.make()
        self.assertIn('selected', core.select_device('pv60', 'hold'))
        self.assertEqual((core.mode, core.pv60_mode), ('toggle', 'toggle'))
        self.assertEqual(self.control.selected, [('pv60', 'toggle')])
        saved = json.loads((self.base / 'runtime' / 'devices.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['pv60_mode'], 'toggle')
        self.assertEqual(core.select_device('pv60', 'push'), {'error': '录音方式无效'})
        self.assertEqual(PROFILES['pv60']['modes'], ['toggle'])


class TidepoolResumeTests(CoreCase):
    """恢复收音 in exclusive mode (devices.coexist off) pauses the pen first: never so that
    neither voice input is left on. The real bridge.tidepool adapter, its HTTP faked."""

    def make_exclusive(self, post=None, **status):
        core = self.make()
        core.prefs_set({'devices': {'coexist': False}})
        self.control.want_armed, self.control.phase = True, 'idle'
        self.status = {'ok': True, 'fresh': True, 'control_supported': True, 'enabled': False,
                       'cancel_pending': False, 'cancel_error': None, **status}
        self.requests = []

        def request(method, route, payload=None):
            self.requests.append(method)
            if method == 'POST':
                if post is not None:
                    raise post
                return {'ok': True, 'cancel_generation': 1}
            return dict(self.status)
        core.tidepool = TidepoolAdapter(install_root=self.base / 'Tidepool', request=request)
        return core

    def test_a_resume_tidepool_would_refuse_never_pauses_the_pen(self):
        # B41 left over: Tidepool's last cancel failed (or is unconfirmed), so it refuses to resume.
        # Before, the pen was paused first and the refusal came after: both were off.
        for status, message in (({'cancel_error': 'socket closed'}, CANCEL_FAILED),
                                ({'cancel_pending': True}, CANCEL_UNCONFIRMED)):
            with self.subTest(status=status):
                core = self.make_exclusive(**status)
                self.assertEqual(core.tidepool_action('resume'), {'error': message})
                self.assertTrue(self.control.want_armed, 'the pen stays on')
                self.assertEqual(self.control.commands, [])
                self.assertNotIn('POST', self.requests)

    def test_a_resume_tidepool_turns_down_brings_the_pen_back(self):
        core = self.make_exclusive(post=TidepoolRefused('Tidepool 接收器正忙，请稍后重试', 409, 'USB control busy'))
        self.assertEqual(core.tidepool_action('resume'), {'error': 'Tidepool 接收器正忙，请稍后重试'})
        self.assertEqual(self.control.commands, [('disarm_and_wait', {}), ('arm', {})],
                         'Tidepool is still paused: the pen is switched on again')
        self.assertFalse(core.switch_lock.locked())

    def test_and_when_the_pen_could_not_be_released_in_time(self):
        core = self.make_exclusive()

        def stuck(timeout=4):
            self.control.want_armed = False  # the pause was asked for, its confirmation timed out
            raise RuntimeError('翻页笔尚未完全释放，请稍后再试')
        self.control.disarm_and_wait = stuck
        self.assertEqual(core.tidepool_action('resume'), {'error': '翻页笔尚未完全释放，请稍后再试'})
        self.assertEqual(self.control.commands, [('arm', {})])
        self.assertNotIn('POST', self.requests)

    def test_but_not_when_tidepool_took_the_slot_after_all(self):
        core = self.make_exclusive()

        def late(action, temporary=False):
            self.status['enabled'] = True  # its confirmation came after control() gave up
            raise RuntimeError('Tidepool 恢复尚未获得新状态确认；请刷新状态后重试')
        with patch.object(core.tidepool, 'control', side_effect=late):
            self.assertIn('error', core.tidepool_action('resume'))
        self.assertEqual(self.control.commands, [('disarm_and_wait', {})], 'Tidepool has the voice: the pen stays off')

    def unreadable_then(self, core, after_a_second):
        """A resume control() gives up on, with Tidepool's state unreadable right after; the one
        wait before reading it again runs `after_a_second` (other threads sleep as usual)."""
        main, real_sleep, waits = threading.current_thread(), time.sleep, []

        def unconfirmed(action, temporary=False):
            self.status['fresh'] = False
            raise RuntimeError('Tidepool 恢复尚未获得新状态确认；请刷新状态后重试')

        def sleep(seconds):
            if threading.current_thread() is not main:
                return real_sleep(seconds)
            waits.append(seconds)
            after_a_second()
        with patch.object(core.tidepool, 'control', side_effect=unconfirmed), \
                patch('bridge.core.time.sleep', side_effect=sleep):
            self.assertIn('error', core.tidepool_action('resume'))
        return waits

    def test_unreadable_it_is_read_once_more_and_then_the_pen_comes_back_and_says_so(self):
        # Codex final review: unreadable was taken as "not enabled" at once and said nothing.
        core = self.make_exclusive()
        self.assertEqual(self.unreadable_then(core, lambda: None), [1])
        self.assertEqual(self.control.commands, [('disarm_and_wait', {}), ('arm', {})])
        self.assertEqual(self.of('notice'), ['读不到 Tidepool 的状态；已恢复笔的语音输入，若 Tidepool 也在收音，请在其中暂停'])

    def test_read_once_more_it_can_turn_out_tidepool_has_the_voice(self):
        core = self.make_exclusive()
        self.unreadable_then(core, lambda: self.status.update(fresh=True, enabled=True))
        self.assertEqual(self.control.commands, [('disarm_and_wait', {})], 'Tidepool has the voice: the pen stays off')
        self.assertEqual(self.of('notice'), [])

    def test_a_resume_that_works_still_pauses_the_pen_first(self):
        core = self.make_exclusive()

        def resume(action, temporary=False):
            self.assertEqual(self.control.commands, [('disarm_and_wait', {})])
            self.status['enabled'] = True
            return {'ok': True, 'action': action, 'enabled': True, 'cancel_pending': False}
        with patch.object(core.tidepool, 'control', side_effect=resume):
            self.assertTrue(core.tidepool_action('resume')['ok'])
        self.assertFalse(self.control.want_armed)
        self.assertEqual(self.control.commands, [('disarm_and_wait', {})])


class OpenUrlTests(CoreCase):
    def test_elevated_the_link_goes_through_the_systems_explorer_not_systemroot(self):
        # WP4: an elevated core must not start the explorer.exe a user-set %SystemRoot% names.
        core = self.make()
        core.smoke = False
        core.uipi = type('Uipi', (), {'own': staticmethod(lambda: {'elevated': True})})()
        with patch.dict(core_module.os.environ, {'SystemRoot': r'D:\planted'}), \
                patch.object(core_module.subprocess, 'Popen') as popen:
            self.assertEqual(core.open_url('https://github.com/x/y'), {'ok': True})
        program = Path(popen.call_args[0][0][0])
        self.assertEqual(program, core_module.windows_directory() / 'explorer.exe')
        self.assertNotIn('planted', str(program))
        self.assertTrue(program.is_file())
        with patch.object(core_module, 'windows_directory', lambda: None), \
                patch.object(core_module.subprocess, 'Popen') as popen:
            self.assertIn('error', core.open_url('https://github.com/x/y'))
        popen.assert_not_called()


class InstanceLabelTests(unittest.TestCase):
    def test_pen_labels_and_the_latched_flag(self):
        with tempfile.TemporaryDirectory() as folder:
            registry = InstanceRegistry(Path(folder) / 'instances.json', tree=FakeTree(PARENTS))
            registry.update_present(found(A_HID))
            self.assertEqual(registry.pen_label('baseus', A_ID), 'BS-OH085')
            self.assertEqual(registry.pen_label('baseus'), 'BS-OH085')
            self.assertEqual(registry.pen_label('pv60'), 'PV60')
            self.assertEqual(registry.pen_label(None), '这支笔')
            registry.update_present(found(A_HID, B_HID))
            self.assertEqual((registry.pen_label('baseus', A_ID), registry.pen_label('baseus', B_ID)), ('BS-OH085 #1', 'BS-OH085 #2'))
            self.assertEqual(registry.pen_label('baseus'), 'BS-OH085', 'which one is unknown')
            registry.rename(A_ID, '我的 BS-OH085')
            self.assertEqual(registry.pen_label('baseus', A_ID), '我的 BS-OH085')
            self.assertTrue(registry.set_latched(B_ID, True))
            self.assertFalse(registry.set_latched(B_ID, True))
            self.assertFalse(registry.set_latched('baseus:unknown', True))
            self.assertEqual({i['id']: i['latched'] for i in registry.snapshot()}, {A_ID: False, B_ID: True})
            self.assertTrue(registry.update_present(found(A_HID)))  # B unplugged: nothing to point out
            self.assertEqual(registry.latched, set())


if __name__ == '__main__':
    unittest.main()
