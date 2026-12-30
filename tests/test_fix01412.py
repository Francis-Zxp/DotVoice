"""0.14.12: the fixes found by the 2026-12-04 review (two independent gpt-6.2-astra audits, A01-A26 and
R01-R21, and what was left over from 0.14.11), each against the code path it repairs. The pen keys,
mouse, audio and settings-recovery ones are in test_fix01412_devices.py.

Everything runs on fakes: nothing is typed, recorded, copied or sent."""
from collections import OrderedDict
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from bridge import audio, backend as backend_module, clipboard, core as core_module, notes as notes_module, rpc, secrets  # noqa: E402
from bridge.audio import NotPluggedIn  # noqa: E402
from bridge.controller import Controller  # noqa: E402
from bridge.core import Core  # noqa: E402
from bridge.elevation import UipiWatch  # noqa: E402
from bridge.engines import dashscope, hotkey  # noqa: E402
from bridge.engines.cloud import CloudBackend  # noqa: E402
from bridge.engines.llm import clean_output  # noqa: E402
from bridge.fast_insert import BATCH, KEYEVENTF_KEYUP, OpenLessSettings, type_text  # noqa: E402
from bridge.notes import NoteStore  # noqa: E402
from bridge.tidepool import TidepoolAdapter  # noqa: E402
from bridge.usage import UsageLedger  # noqa: E402
from core_fakes import FakeTree, make_core  # noqa: E402
from test_bridge import FakeBackend, FakeCapture, event, wait_for  # noqa: E402
from test_engines import FakeASR, drain  # noqa: E402
from test_fix0118_g2_voice import StuckCapture  # noqa: E402
from test_instances import A_HID, B_HID, PARENTS, found, press, report  # noqa: E402
from test_pv60_standby import Case as TwoPenCase  # noqa: E402
from test_wp2_core import FakeController  # noqa: E402


def typed_text(batches):
    """What the strokes spell."""
    units = [scan for batch in batches for _, scan, flags in batch if not flags & KEYEVENTF_KEYUP]
    return b''.join(unit.to_bytes(2, 'little') for unit in units).decode('utf-16-le')


class CoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.addCleanup(setattr, secrets, '_store', secrets._store)
        self.events, self.sounds = [], []

    def make(self, backend=None, **kwargs):
        core = make_core(self.base, backend or FakeBackend(), events=self.events, sounds=self.sounds, **kwargs)
        self.addCleanup(core.close)
        return core

    def of(self, kind):
        return [value for name, value in self.events if name == kind]


# -- typing at the cursor -----------------------------------------------------------------------
class TypingTests(unittest.TestCase):
    """A04, R03: a long text goes out in batches, and only the first was checked against the window
    in front. A cancel could not stop the rest either."""

    def cloud(self, text, front, sent, on_batch=None, **kwargs):
        def send(events):
            sent.append(events)
            if on_batch is not None:
                on_batch(backend, len(sent))
        typer = UipiWatch(own={'elevated': False, 'can_elevate': True}, foreground=lambda: (0, 0)).guard_typer(
            lambda text, keep=None: type_text(text, sender=send, pause=lambda seconds: None, keep=keep))
        backend = CloudBackend(FakeASR(final=text), None, inserter=typer, foreground=lambda: front[0], **kwargs)
        self.addCleanup(backend.close)
        backend.connect()
        return backend

    def record(self, backend, before_stop=None):
        backend.start()
        backend.feed(bytes(3200))
        if before_stop is not None:
            before_stop()
        backend.stop()

    def test_the_rest_is_not_typed_into_a_window_switched_to_meanwhile(self):
        front, sent = [101], []
        text = '长' * (BATCH * 3)
        backend = self.cloud(text, front, sent, on_batch=lambda backend, count: front.__setitem__(0, 202))
        self.record(backend)
        result = drain(backend)[-1]
        self.assertEqual(typed_text(sent), '长' * BATCH, 'only the batch that went out before the switch')
        self.assertEqual(result['not_typed'], 'switched')
        self.assertEqual(result['text'], text, 'the whole text is kept')

    def test_a_cancel_stops_between_two_batches_and_says_nothing(self):
        sent, stopped = [], threading.Event()

        def cancel(backend, count):
            backend.revoke()   # the UI's cancel, from its own thread
            stopped.set()
        backend = self.cloud('长' * (BATCH * 3), [101], sent, on_batch=cancel)
        self.record(backend)
        self.assertTrue(stopped.wait(3))
        time.sleep(.1)
        self.assertEqual(len(sent), 1)
        self.assertIsNone(backend.poll())

    def test_the_text_goes_where_the_recording_was_ended(self):
        # 0.14.11 fixed the window at the start: press ⑥, click the text box, speak - and nothing was typed.
        front, sent = [101], []
        backend = self.cloud('你好', front, sent)
        self.record(backend, before_stop=lambda: front.__setitem__(0, 202))
        self.assertNotIn('not_typed', drain(backend)[-1])
        self.assertEqual(typed_text(sent), '你好')

    def test_dotvoices_own_window_is_no_place_for_the_text(self):
        # 说完了 clicked in DotVoice's window: the text goes where the cursor is when it comes.
        front, sent = [101], []
        backend = self.cloud('你好', front, sent, target=lambda: 0)
        self.record(backend, before_stop=lambda: front.__setitem__(0, 101))
        front[0] = 202
        self.assertNotIn('not_typed', drain(backend)[-1])
        self.assertEqual(typed_text(sent), '你好')
        from bridge import elevation
        with mock.patch.object(elevation, 'foreground_window', lambda: (77, 5)):
            with mock.patch.object(elevation, 'process_name', lambda pid: 'dotvoice.exe'):
                self.assertEqual(core_module._typing_target(), 0)
            with mock.patch.object(elevation, 'process_name', lambda pid: 'notepad.exe'):
                self.assertEqual(core_module._typing_target(), 77)

    def test_text_ended_with_the_pages_button_is_never_typed_into_dotvoice(self):
        # 说完了 is in DotVoice's own window. Still in front when the text came, that took the keystrokes -
        # nothing there did anything with them - and the page said 已输入.
        front, sent = [77], []
        backend = self.cloud('你好', front, sent, target=lambda: 0 if front[0] == 77 else front[0])
        self.record(backend, before_stop=lambda: backend.stopping(button=True))
        self.assertEqual(drain(backend)[-1]['not_typed'], 'moved')
        self.assertEqual(sent, [])
        # Back at the text box by then: typed there.
        self.record(backend, before_stop=lambda: (backend.stopping(button=True), front.__setitem__(0, 202)))
        self.assertNotIn('not_typed', drain(backend)[-1])
        # Ended with the pen, the cursor in DotVoice's own text field (a note, the test box): typed there.
        front[0] = 77
        self.record(backend)
        self.assertNotIn('not_typed', drain(backend)[-1])
        self.assertEqual(typed_text(sent), '你好你好')

    def test_an_emoji_is_never_split_between_two_batches(self):
        # Gemini BUG-26a: its halves went out 8 ms apart.
        sent = []
        text = 'a' * (BATCH - 1) + '😀' + 'b' * 10
        type_text(text, sender=sent.append, pause=lambda seconds: None)
        self.assertEqual(len(sent), 2)
        for batch in sent:
            typed_text([batch]).encode('utf-8')   # each batch is whole characters
        self.assertEqual(typed_text(sent), text)

    def test_openless_text_dotvoice_types_itself_is_checked_the_same_way(self):
        front, sent, calls = [100], [], []
        client = backend_module.OpenLessBackend.__new__(backend_module.OpenLessBackend)
        client.local_window, client.revoked, client.foreground = 100, False, lambda: (front[0], 1)

        def send(events):
            sent.append(events)
            front[0] = calls[0]
        client.typer = lambda text, keep=None: type_text(text, sender=send, pause=lambda seconds: None, keep=keep)
        text = '长' * (BATCH * 2)
        calls[:] = [200]
        self.assertEqual(client._local_result({'type': 'result', 'text': text}, 'type')['not_typed'], 'switched')
        self.assertEqual(len(sent), 1)
        sent.clear()
        front[0], calls[:] = 100, [100]
        client.revoke()   # cancelled while the text was being typed: the controller's cancel follows
        self.assertIsNone(client._local_result({'type': 'result', 'text': text}, 'type'))
        self.assertEqual(sent, [])


class TargetTimeTests(TwoPenCase):
    """Which window that is, is settled by the press itself: on the thread that got it, also while the
    controller is busy, and for its own recording only."""

    def target(self):
        front, noted, backend = [101], [], self.backend
        backend.front = lambda: front[0]
        backend.stopping = lambda *window, button=False: noted.append((window, button))
        return front, noted

    def hold(self):
        """The controller thread stays in the engine's poll until the returned event is set."""
        free, held, poll = threading.Event(), threading.Event(), self.backend.poll

        def busy():
            held.set()
            free.wait(5)
            return poll()
        self.backend.poll = busy
        self.addCleanup(free.set)
        self.assertTrue(held.wait(3))
        return free

    def test_the_bs_oh085s_stop_key(self):
        front, noted = self.target()
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        free = self.hold()
        control.on_hid(event(0x77))
        front[0] = 202   # clicked elsewhere before the controller got to it
        free.set()
        wait_for(lambda: noted)
        self.assertEqual(noted, [((101,), False)])

    def test_the_pv60s_voice_key(self):
        front, noted = self.target()
        control = self.controller()
        self.session().press(True)
        wait_for(lambda: control.phase == 'recording')
        free = self.hold()
        self.assertEqual(self.session().press(True)[0], 'stop')
        front[0] = 202
        free.set()
        wait_for(lambda: noted)
        self.assertEqual(noted, [((101,), False)])

    def test_another_pens_key_settles_nothing(self):
        front, noted = self.target()
        control = self.controller()
        self.session().press(True)
        wait_for(lambda: control.phase == 'recording')
        control.on_hid(event(0x77))   # a late report of the BS-OH085
        front[0] = 202
        self.session().press(True)
        wait_for(lambda: noted)
        self.assertEqual(noted, [((202,), False)])

    def test_the_pages_button_is_told_apart(self):
        front, noted = self.target()
        control = self.controller(pv60=False)
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control.command('stop')
        wait_for(lambda: noted)
        self.assertEqual(noted, [((), True)])

    def test_the_window_is_noted_when_the_stop_key_is_pressed_not_after_the_tail(self):
        backend = self.backend
        backend.stopping = lambda: backend.calls.append('stopping')
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        control._audio(b'\x04\x00' * 800)
        with mock.patch.dict('bridge.controller.TAILS', {'baseus': 5.0}):
            control.on_hid(event(0x77))
            wait_for(lambda: 'stopping' in backend.calls)
            self.assertEqual(control.phase, 'recording', 'the tail still runs')
        self.assertNotIn('stop', backend.calls)


# -- a recognition that broke off ---------------------------------------------------------------
class BrokenOffTests(CoreCase):
    """R10, A12, A14: what was heard by then was kept, but saved and counted like a complete
    recording - "saved" before anything was written."""

    def cloud(self, asr, insert=True, keep=True):
        typed = []
        backend = CloudBackend(asr, None, inserter=typed.append)
        self.addCleanup(backend.close)
        backend.connect()
        backend.insert_text, backend.keep_heard = insert, keep
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()
        return drain(backend), typed

    def test_the_engine_says_why_and_never_that_it_is_saved(self):
        events, _ = self.cloud(FakeASR(partials=('第一句。', '第一句。第二句'), error='与豆包语音的连接中断，本段未完成'), insert=False)
        self.assertEqual([e for e in events if e.get('kind') == 'notice'], [])
        self.assertEqual(events[-1]['text'], '第一句。第二句')
        self.assertEqual(events[-1]['interrupted'], '与豆包语音的连接中断，本段未完成')
        self.assertNotIn('not_typed', events[-1])

    def test_dictation_is_kept_but_not_typed(self):
        events, typed = self.cloud(FakeASR(partials=('说到一半',), error='连接中断'))
        self.assertEqual(typed, [], 'half a sentence is never typed')
        self.assertEqual((events[-1]['text'], events[-1]['not_typed']), ('说到一半', 'interrupted'))

    def test_the_wizards_test_still_simply_fails(self):
        events, _ = self.cloud(FakeASR(partials=('说到一半',), error='连接中断'), insert=False, keep=False)
        self.assertEqual(events[-1]['kind'], 'error')

    def test_what_is_kept_is_the_newest_text_shown(self):
        # A12: the watchdog read the text before it took the lock the last partial was queued under.
        backend = CloudBackend(FakeASR(finalize=False), None, inserter=lambda text: None)
        self.addCleanup(backend.close)
        backend.connect()
        backend.keep_heard = True
        backend.start()
        job = backend.job
        job.heard = '第一句。'
        lock = backend.events_lock

        class PartialFirst:
            """The recogniser's thread gets the lock just before the watchdog does."""
            def __enter__(self):
                lock.acquire()
                job.heard = '第一句。第二句。'

            def __exit__(self, *exc):
                lock.release()
        backend.events_lock = PartialFirst()
        self.assertTrue(job._fail('没有返回结果'))
        backend.events_lock = lock
        self.assertEqual(drain(backend)[-1]['text'], '第一句。第二句。')

    def finish(self, core, backend, answer):
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control._audio(b'\x04\x00' * 800)
        control.command('stop')
        wait_for(lambda: control.phase == 'processing')
        backend.incoming.put(answer)
        wait_for(lambda: control.phase == 'idle' and self.of('result'))
        time.sleep(.05)

    def test_a_note_cut_short_is_marked_and_counted_as_such(self):
        backend = FakeBackend()
        core = self.make(backend)
        core.set_mode('notes')
        self.finish(core, backend, {'type': 'result', 'text': '只有前半段', 'interrupted': '网络太慢，豆包语音跟不上录音，本段已取消'})
        note = core.notes_store.list()['items'][0]
        self.assertTrue(note['interrupted'], 'told apart from a complete one for good')
        self.assertIn('网络太慢，豆包语音跟不上录音；已识别的部分已保存为笔记', self.of('notice'))
        self.assertEqual(core.usage_view()['recent_sessions'][-1]['outcome'], 'interrupted')
        self.assertEqual(self.sounds[-1], 'error', 'no success chime')
        self.assertNotIn('已保存', core.state['message'])

    def test_a_note_that_could_not_be_written_is_never_called_saved(self):
        backend = FakeBackend()
        core = self.make(backend)
        core.set_mode('notes')
        with mock.patch.object(NoteStore, '_save', side_effect=OSError('disk full')):
            self.finish(core, backend, {'type': 'result', 'text': '只有前半段', 'interrupted': '连接中断'})
        self.assertTrue(self.of('result')[-1]['note_error'])
        self.assertIn('连接中断；已识别的部分未能保存为笔记，请从本次结果复制', self.of('notice'))
        self.assertIn('未能保存', core.state['message'])
        self.assertNotIn('已保存', ''.join(map(str, self.of('notice'))) + core.state['message'])

    def test_dictation_cut_short_lands_on_the_clipboard_with_its_reason(self):
        backend = FakeBackend()
        core = self.make(backend)
        self.finish(core, backend, {'type': 'result', 'text': '说到一半', 'interrupted': '连接中断，本段未完成', 'not_typed': 'interrupted'})
        self.assertEqual(core.copied, ['说到一半'])
        self.assertEqual(self.of('result')[-1]['not_typed_message'],
                         '连接中断；文字没有输入。已识别的部分已复制到剪贴板，按 Ctrl+V 粘贴。')


# -- devices ------------------------------------------------------------------------------------
class MicrophoneGoneTests(CoreCase):
    """R01: the receiver pulled after the stop key took the finished recording with it."""

    def start(self, backend):
        captures = []

        class Capture(FakeCapture):
            def __init__(self, callback, error):
                super().__init__(callback, error)
                captures.append(self)
        core = self.make(backend, capture=Capture)
        core.set_mode('notes')
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control._audio(b'\x04\x00' * 800)
        return core, control, captures

    def test_a_note_being_recognised_is_still_saved(self):
        backend = FakeBackend()
        core, control, captures = self.start(backend)
        control.command('stop')
        wait_for(lambda: control.phase == 'processing')
        captures[-1].error('这支笔的接收器已拔出')
        wait_for(lambda: '这支笔的接收器已拔出' in self.of('notice'))
        self.assertEqual(control.phase, 'processing')
        self.assertNotIn('cancel', backend.calls)
        backend.incoming.put({'type': 'result', 'text': '刚说完的这条笔记'})
        wait_for(lambda: self.of('note_saved'))
        self.assertEqual(core.notes_store.list()['items'][0]['text'], '刚说完的这条笔记')

    def test_in_the_tail_what_came_in_is_recognised(self):
        backend = FakeBackend()
        core, control, captures = self.start(backend)
        with mock.patch.dict('bridge.controller.TAILS', {'baseus': 5.0}):
            control.command('stop')
            wait_for(lambda: control.owner is not None and control.owner['stop'] is not None)
            captures[-1].error('这支笔的接收器已拔出')
            wait_for(lambda: control.phase == 'processing')
        self.assertNotIn('cancel', backend.calls)

    def test_before_the_stop_key_it_is_an_error_as_before(self):
        backend = FakeBackend()
        core, control, captures = self.start(backend)
        captures[-1].error('这支笔的接收器已拔出')
        wait_for(lambda: control.phase == 'error')
        wait_for(lambda: 'cancel' in backend.calls)  # comes just after the phase


class StuckMicrophoneTests(unittest.TestCase):
    """Gemini BUG-10: a Baseus microphone whose close timed out beside a PV60 was still taken for an
    open one, and the next recording was silent; a failed move of it took the PV60 along."""

    def test_a_microphone_whose_close_timed_out_is_opened_again_for_the_next_press(self):
        opened = []
        control = Controller(lambda *value: None, FakeBackend(), StuckCapture(opened, stuck=1))
        self.addCleanup(control.close)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control._release_baseus()   # the close times out: still owned, its buffers are dropped
        self.assertIs(control.capture, opened[0])
        control.baseus_retry_at = time.monotonic() + 60   # (the standby's own retry is not due)
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(len(opened), 2, 'the press opened one that is heard')
        self.assertIsNotNone(control.capture_gens['baseus'])


class NoPenTests(TwoPenCase):
    """Seen on the real PC with the new version just installed and no receiver plugged in: 连接异常 in
    red, 语音引擎没有接通, and a capsule saying so - every start now that DotVoice comes up at logon.
    Nothing is wrong: the voice waits for a pen."""

    def setUp(self):
        super().setUp()
        self.gone, test, capture = True, self, self.captures.factory

        class Capture(capture):
            def start(inner):
                if test.gone:
                    raise NotPluggedIn('未连接所选设备：BS-OH085')
        self.captures.factory = Capture

    def states(self, since=0):
        return [value for kind, value in self.notified[since:] if kind == 'state']

    def waiting(self, since=0):
        return [value for value in self.states(since) if value.get('waiting') == 'pen']

    def test_the_voice_waits_for_a_pen_and_connects_once_one_is_here(self):
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(self.waiting)
        self.assertEqual(self.waiting()[0]['phase'], 'disconnected')
        self.assertNotIn('error', [value['phase'] for value in self.states()])
        self.assertTrue(control.want_armed, 'still on')
        self.gone = False
        control.receivers(True, None)
        control.last_retry = 0   # (it looks every five seconds)
        wait_for(lambda: control.phase == 'idle')
        self.assertNotIn('waiting', self.states()[-1])

    def test_an_engine_that_cannot_run_is_still_an_error(self):
        control = self.controller(pv60=False, baseus=False, arm=False)

        def refuse():
            raise RuntimeError('请先填写 API Key')
        self.backend.connect = refuse
        control.command('arm')
        wait_for(lambda: control.phase == 'error')
        self.assertEqual(self.states()[-1]['message'], '请先填写 API Key')

    def unplug(self, control):
        self.gone, since = True, len(self.notified)
        control.receivers(False, None)
        self.captures.of('baseus')[-1].error('这支笔的接收器已拔出')
        return since

    def test_a_pen_pulled_out_while_nothing_records_is_waited_for(self):
        self.gone = False
        control = self.controller(pv60=False)
        since = self.unplug(control)
        wait_for(lambda: self.waiting(since))
        self.assertNotIn('error', [value['phase'] for value in self.states(since)])

    def test_a_recording_lost_with_its_pen_is_an_error(self):
        self.gone = False
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        since = self.unplug(control)
        wait_for(lambda: control.phase == 'error')
        self.assertIn('已拔出', self.states(since)[-1]['message'])

    def test_a_pause_while_waiting_is_a_pause(self):
        control = self.controller(pv60=False, baseus=False, arm=False)
        control.command('arm')
        wait_for(self.waiting)
        since = len(self.notified)
        control.disarm_and_wait()
        self.assertEqual((self.states(since)[-1]['phase'], self.states(since)[-1].get('waiting')), ('disconnected', None))

    def test_the_audio_side_says_which_it_is(self):
        for failure, kind in ((NotPluggedIn('未连接所选设备：BS-OH085'), NotPluggedIn), (RuntimeError('麦克风名称冲突'), RuntimeError)):
            with mock.patch.object(audio, 'find_device', side_effect=failure):
                with self.assertRaises(RuntimeError) as raised:
                    audio.AudioCapture(lambda pcm: None, lambda message: None).start()
            self.assertIs(type(raised.exception), kind)
            self.assertEqual(str(raised.exception), str(failure))
        with mock.patch('bridge.rawinput.devices', lambda all_supported=False: []):
            with self.assertRaises(NotPluggedIn):
                audio.find_device()


class NoPenCoreTests(CoreCase):
    def test_waiting_is_passed_on_without_a_sound(self):
        control = FakeController()
        control.want_armed = True
        core = self.make(controller=control)
        self.sounds.clear()
        for _ in range(2):   # said again with every look, five seconds apart
            core.notify('state', {'phase': 'disconnected', 'message': '还没有插入翻页笔的接收器', 'waiting': 'pen', 'destination': 'input'})
        self.assertEqual(self.sounds, [])
        self.assertEqual([(s['armed'], s['waiting']) for s in self.of('state')], [(True, 'pen')] * 2)
        self.assertEqual(core.snapshot()['state']['waiting'], 'pen')


class NewReceiverTests(CoreCase):
    def test_a_second_pen_not_placed_yet_cannot_end_the_first_ones_recording(self):
        # R02: B was plugged in a moment ago and Windows has not placed it in the USB tree yet. Its ⑥,
        # let go, ended A's recording.
        backend = FakeBackend()
        known = {key: value for key, value in PARENTS.items() if '1C2D3E' not in key and '5F00D1' not in key}
        core = self.make(backend, device_tree=FakeTree(known))
        core._devices_changed(found(A_HID))
        core.controller.command('arm')
        wait_for(lambda: core.controller.phase == 'idle')
        core.on_hid(report(A_HID, 0x76))
        wait_for(lambda: core.controller.phase == 'recording')
        core.on_hid(report(B_HID, 0x76))
        core.on_hid(report(B_HID, 0x77))
        time.sleep(.3)
        self.assertEqual(core.controller.phase, 'recording')
        self.assertIsNone(core.controller.owner['stop'])
        core.on_hid(report(A_HID, 0x77))
        wait_for(lambda: core.controller.phase == 'processing')


# -- 续航 ---------------------------------------------------------------------------------------
class UsageFileTests(unittest.TestCase):
    """R04: one damaged counter in usage.json failed every recording from then on."""

    def test_a_damaged_optional_counter_counts_from_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'usage.json'
            good = UsageLedger(path)
            good.full()
            good.completed()
            good.save()
            for bad in (None, 'x', -5, True):
                data = json.loads(path.read_text(encoding='utf-8'))
                data['totals']['audio_seconds'] = data['active']['speech_seconds'] = bad
                path.write_text(json.dumps(data), encoding='utf-8')
                ledger = UsageLedger(path)
                self.assertEqual(ledger.path, path, 'the file is fine otherwise')
                ledger.audio({'audio_seconds': 2.0, 'speech_seconds': 1.0})
                self.assertEqual(ledger.data['totals']['audio_seconds'], 2.0)
                self.assertEqual(ledger.data['active']['speech_seconds'], 1.0)
                self.assertEqual(ledger.data['totals']['sessions'], 1)

    def test_a_ledger_can_be_read_while_it_is_written(self):
        # Gemini BUG-16a: "dictionary changed size during iteration" from a page's refresh.
        with tempfile.TemporaryDirectory() as folder:
            ledger = UsageLedger(Path(folder) / 'usage.json')
            entered, go = threading.Event(), threading.Event()
            copy = ledger.data

            class Slow(dict):
                def __deepcopy__(self, memo):
                    entered.set()
                    go.wait(2)
                    return dict(self)
            copy['slow'] = Slow()
            reader = threading.Thread(target=ledger.snapshot)
            reader.start()
            self.assertTrue(entered.wait(2))
            writer = threading.Thread(target=ledger.completed)
            writer.start()
            writer.join(.2)
            self.assertTrue(writer.is_alive(), 'waits until the copy is complete')
            go.set()
            reader.join(2)
            writer.join(2)
            self.assertEqual(ledger.data['totals']['sessions'], 1)


class PenLedgerTests(CoreCase):
    """R06 (B18): everything went into the preferred pen's file, whichever pen recorded."""

    def record(self, core, model, receiver=None):
        owner = {'model': model, 'receiver': receiver}
        core.notify('state', {'phase': 'starting', 'message': '', 'owner': owner})
        core.notify('state', {'phase': 'recording', 'message': '', 'owner': owner})
        core.notify('audio_usage', {'audio_seconds': 10.0, 'speech_seconds': 6.0})
        core.notify('state', {'phase': 'processing', 'message': '', 'owner': owner})
        core.notify('session_metrics', {'audio_seconds': 10.0, 'speech_seconds': 6.0, 'ended': time.time(), 'outcome': 'completed'})
        core.notify('result', {'text': '你好', 'destination': 'input'})
        core.notify('state', {'phase': 'idle', 'message': ''})

    def test_a_recording_counts_for_the_pen_it_was_made_with(self):
        core = self.make(controller=FakeController())
        self.record(core, 'pv60')
        self.record(core, 'baseus')
        self.record(core, 'pv60')
        totals = {model: ledger.data['totals'] for model, ledger in core.ledgers.items()}
        self.assertEqual((totals['baseus']['sessions'], totals['pv60']['sessions']), (1, 2))
        self.assertEqual((totals['baseus']['audio_seconds'], totals['pv60']['audio_seconds']), (10.0, 20.0))
        self.assertEqual(len(core.usage_view()['recent_sessions']), 3, 'the voice page shows the newest of either pen')
        core.close()
        for name, sessions in (('usage.json', 1), ('usage-pv60.json', 2)):
            saved = json.loads((self.base / 'runtime' / name).read_text(encoding='utf-8'))
            self.assertEqual(saved['totals']['sessions'], sessions)

    def test_the_other_pens_page_cannot_end_this_pens_cycle(self):
        control = FakeController()
        control.on_hid = lambda event: None
        core = self.make(controller=control)
        core.on_hid(report(A_HID, 0, battery=100))
        self.assertIsNotNone(core.ledgers['baseus'].data['active'])
        self.assertIn('error', core.mark('low', 'pv60'), 'the PV60 has no cycle to end')
        self.assertIsNotNone(core.ledgers['baseus'].data['active'])
        core.mark('full', 'pv60')
        core.mark('low', 'pv60')
        self.assertEqual(len(core.ledgers['pv60'].data['cycles']), 1)
        self.assertIsNotNone(core.ledgers['baseus'].data['active'])

    def test_two_pens_of_one_model_never_make_up_one_cycle(self):
        control = FakeController()
        control.on_hid = lambda event: None
        core = self.make(controller=control, device_tree=FakeTree(PARENTS))
        core._devices_changed(found(A_HID))
        core.on_hid(report(A_HID, 0, battery=100))
        core._devices_changed(found(B_HID))        # A away, B in its place
        core.on_hid(report(B_HID, 0, battery=8))
        ledger = core.ledgers['baseus'].data
        self.assertIsNotNone(ledger['active'], "B's low battery is not the end of A's cycle")
        self.assertEqual(ledger['cycles'], [])
        self.assertEqual([s['percent'] for s in core.usage_view()['battery_samples']], [8], "nor is A's curve B's")

    def test_a_pv60_never_seen_leaves_no_file(self):
        core = self.make(controller=FakeController())
        core._tick_ledger({})
        core.close()
        self.assertTrue((self.base / 'runtime' / 'usage.json').exists())
        self.assertFalse((self.base / 'runtime' / 'usage-pv60.json').exists())

    def test_a_broken_ledger_never_fails_a_recording(self):
        core = self.make(controller=FakeController())
        with mock.patch.object(core.ledger, 'audio', side_effect=TypeError('bad counter')),                 mock.patch.object(core.ledger, 'session', side_effect=KeyError('cycles')):
            core.notify('audio_usage', {'audio_seconds': 1.0, 'speech_seconds': 1.0})
            core.notify('session_metrics', {'outcome': 'completed', 'ended': 1.0})
        self.assertIn('未能保存', core.ledger.warning)


# -- notes --------------------------------------------------------------------------------------
class NoteListTests(unittest.TestCase):
    """A05-A07, A11, R07, R08, R17: 0.14.11 sent older notes as 60-character previews. Their text could
    not be searched, a second tag replaced the first, and enough of them still filled the reply."""

    def core(self, store):
        return types.SimpleNamespace(notes_store=store, note_pages=OrderedDict(), note_pages_lock=threading.Lock())

    def all(self, core):
        replies = [Core.notes(core)]
        while replies[-1].get('next'):
            replies.append(Core.notes(core, page=replies[-1]['next']))
        for reply in replies:
            line = json.dumps({'id': 1, 'result': reply}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.assertLess(len(line), rpc.MAX_OUTPUT)
        return replies

    def fill(self, folder, count, text):
        created = time.time()
        for i in range(count):
            identifier = f'{i:032x}'
            note = {'id': identifier, 'created': created - i, 'tags': ['组会'] if i % 2 else [], 'title': text[:48], 'source': text, 'text': text}
            Path(folder, identifier + '.json').write_text(json.dumps(note, ensure_ascii=False), encoding='utf-8')

    def test_every_note_arrives_whole_however_many_there_are(self):
        for count, text in ((12, '这是一段很长的会议记录。' * 4000), (1600, '一' * 100 + '结尾的词')):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as folder:
                self.fill(folder, count, text)
                replies = self.all(self.core(NoteStore(folder)))
                items = [note for reply in replies for note in reply['items']]
                self.assertEqual([note['id'] for note in items], [f'{i:032x}' for i in range(count)], 'newest first, none twice')
                self.assertTrue(all(note['text'] == note['source'] == text for note in items), 'so the page can search all of it')
                self.assertEqual(replies[0]['tags'], ['组会'])
                self.assertGreater(len(replies), 1)

    def test_a_small_library_is_one_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            store = NoteStore(folder)
            store.add('第一条')
            core = self.core(store)
            self.assertNotIn('next', Core.notes(core))
            self.assertFalse(core.note_pages, 'nothing is kept for it')

    def test_a_listing_that_is_gone_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            self.fill(folder, 12, '长' * 40000)
            core = self.core(NoteStore(folder))
            first = Core.notes(core)
            for _ in range(3):
                Core.notes(core)   # other windows, or a page that reloaded and never finished
            self.assertTrue(Core.notes(core, page=first['next'])['stale'])
            self.assertTrue(Core.notes(core, page='nonsense')['stale'])
            self.assertLessEqual(len(core.note_pages), 3)

    def test_a_note_too_long_for_any_reply_is_named_and_the_rest_still_come(self):
        with tempfile.TemporaryDirectory() as folder:
            self.fill(folder, 2, '普通的笔记')
            self.fill_one(folder, 'f' * 32, '长' * 330_000)
            replies = self.all(self.core(NoteStore(folder)))
            self.assertEqual([len(reply['items']) for reply in replies], [2])
            self.assertIn('1 条笔记过长', replies[0]['warning'])
            self.fill_one(folder, 'f' * 32, '长' * 310_000)   # 930 KB: 0.14.10 showed it, and so does this
            replies = self.all(self.core(NoteStore(folder)))
            self.assertEqual(sum(len(reply['items']) for reply in replies), 3)
            self.assertEqual(replies[0]['warning'], '')

    def fill_one(self, folder, identifier, text):
        Path(folder, identifier + '.json').write_text(json.dumps(
            {'id': identifier, 'created': time.time(), 'tags': [], 'title': text[:48], 'source': '', 'text': text}, ensure_ascii=False), encoding='utf-8')

    def test_an_edit_that_could_never_be_shown_again_is_refused_with_the_note_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            store = NoteStore(folder)
            note = store.add('短短一句')
            with self.assertRaisesRegex(ValueError, '太长'):
                store.update(note['id'], '长' * 330_000)
            self.assertEqual(store.list()['items'][0]['text'], '短短一句')
            store.update(note['id'], '长' * notes_module.TEXT_MAX)
            self.all(self.core(store))


class NoteFileTests(unittest.TestCase):
    def test_a_damaged_note_stays_in_the_trash_by_the_lists_own_rule(self):
        # A20: {"text": …} alone was moved out of the trash to a place where the list skips it.
        with tempfile.TemporaryDirectory() as folder:
            store = NoteStore(folder)
            note = store.add('一条笔记')
            store.delete(note['id'])
            in_trash = Path(folder) / '.trash' / (note['id'] + '.json')
            in_trash.write_text(json.dumps({'text': '仍能取回的文字'}, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '已损坏'):
                store.restore(note['id'])
            self.assertTrue(in_trash.exists())

    def test_half_an_emoji_never_loses_the_note(self):
        with tempfile.TemporaryDirectory() as folder:
            store = NoteStore(folder)
            store.add('说到一半\ud83d')
            self.assertTrue(store.list()['items'][0]['text'].startswith('说到一半'))


# -- keys ---------------------------------------------------------------------------------------
def fake_protect(data, entropy=b''):
    return b'P' + bytes(data)


def fake_unprotect(blob, entropy=b''):
    if not blob.startswith(b'P'):
        raise OSError('made by another account')
    return bytes(blob[1:])


class KeyTests(CoreCase):
    def setUp(self):
        super().setUp()
        for name, value in (('protect', fake_protect), ('unprotect', fake_unprotect), ('READ_RETRY', 0)):
            patcher = mock.patch.object(secrets, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_field_left_half_typed_never_replaces_a_key(self):
        # A08: the page did not know the saved key yet, and leaving the field saved over it.
        core = self.make()
        core.secret_set('dashscope.api_key', 'sk-a-key-that-works')
        before = core.secrets.revision
        answer = core.secret_set('dashscope.api_key', 'sk-half', only_new=True)
        self.assertTrue(answer['exists'])
        self.assertEqual(core.secrets.load('dashscope.api_key'), 'sk-a-key-that-works')
        self.assertEqual(answer['revision'], before)
        self.assertNotIn('exists', core.secret_set('llm.api_key', 'sk-the-first-one', only_new=True))
        self.assertEqual(core.secrets.load('llm.api_key'), 'sk-the-first-one')

    def test_a_new_key_is_told_apart_even_when_it_looks_the_same(self):
        # A10: the same last four characters, and the old key's test result stayed on screen.
        core = self.make()
        first = core.secret_set('dashscope.api_key', 'sk-first-00000000abcd')
        second = core.secret_set('dashscope.api_key', 'sk-other-11111111abcd')
        self.assertEqual(first['secrets'], second['secrets'])
        self.assertNotEqual(first['revision'], second['revision'])

    def test_a_file_of_another_shape_is_set_aside_before_a_save(self):
        # A19: {"items": …} inside a list parses, but the next save wrote over it.
        core = self.make()
        core.secret_set('volc.api_key', 'volc-key-123456')
        path = core.secrets.path
        whole = json.loads(path.read_text(encoding='utf-8'))
        for damaged in ([whole], {'version': 1, 'items': []}, {'version': 1, 'items': {'volc.api_key': 7}}):
            path.write_text(json.dumps(damaged), encoding='utf-8')
            for old in path.parent.glob('secrets.damaged-*'):
                old.unlink()
            core.secret_set('llm.api_key', 'llm-key-123456')
            kept = list(path.parent.glob('secrets.damaged-*'))
            self.assertEqual([json.loads(p.read_text(encoding='utf-8')) for p in kept], [damaged])

    def test_a_key_this_windows_account_cannot_read_counts_as_none(self):
        # Gemini BUG-28a: a portable copy from another PC offered 豆包 for good.
        core = self.make()
        core.secret_set('volc.api_key', 'volc-key-123456')
        self.assertTrue(core.volc_configured())
        data = json.loads(core.secrets.path.read_text(encoding='utf-8'))
        data['items']['volc.api_key'] = 'Zm9yZWlnbg=='
        core.secrets.path.write_text(json.dumps(data), encoding='utf-8')
        self.assertFalse(core.volc_configured())


# -- engines ------------------------------------------------------------------------------------
class BailianRegionTests(unittest.TestCase):
    """A16: no answer from the other region was taken for proof that the key belongs there."""

    def probe(self, twin_answer, twin_code=None):
        def fake(client, timeout, codes=None):
            if client.region == 'cn':
                return False, dashscope.error_message('InvalidApiKey', 'Invalid API-key provided.')
            if twin_code and codes is not None:
                codes.append(twin_code)
            return twin_answer
        with mock.patch.object(dashscope, 'probe', fake):
            return dashscope.DashScopeASR(api_key='sk-1').probe()

    def test_only_a_server_that_let_the_key_in_tells(self):
        self.assertIn('属于新加坡地域', self.probe((True, 'ok'))[1])
        self.assertIn('属于新加坡地域', self.probe((False, dashscope.error_message('Arrearage', '')), 'Arrearage')[1])
        for silent in ('阿里云百炼在 12 秒内没有响应', '无法连接阿里云百炼：域名解析失败，请检查网络'):
            ok, message = self.probe((False, silent))
            self.assertFalse(ok)
            self.assertNotIn('属于新加坡地域，', message)
            self.assertIn('API Key 无效', message)
            self.assertIn('无法判断', message)

    def test_the_session_notes_the_services_own_code(self):
        session = dashscope.DashScopeASR(api_key='sk-1').session(lambda event: None)
        with self.assertRaises(Exception):
            session.on_text(None, json.dumps({'header': {'event': 'task-failed', 'task_id': session.task_id,
                                                         'error_code': 'Arrearage', 'error_message': ''}}))
        self.assertEqual(session.code, 'Arrearage')


class SavedSettingsTests(CoreCase):
    def test_paraformer_saved_for_singapore_becomes_a_model_that_works_there(self):
        # A17: 0.14.10 offered it; the engine refuses it and the settings page kept showing it.
        runtime = self.base / 'runtime'
        runtime.mkdir(parents=True)
        (runtime / 'prefs.json').write_text(json.dumps(
            {'engine': {'kind': 'dashscope', 'dashscope': {'region': 'intl', 'model': 'paraformer-realtime-v2'}}}), encoding='utf-8')
        core = self.make()
        self.assertEqual(core.prefs.get('engine', 'dashscope'), {'model': 'fun-asr-realtime', 'region': 'intl'})
        saved = json.loads((runtime / 'prefs.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['engine']['dashscope']['model'], 'fun-asr-realtime')
        self.assertEqual(saved['engine']['kind'], 'dashscope')

    def test_a_change_that_could_not_be_saved_still_takes_effect_everywhere(self):
        # Gemini BUG-16b: the engine's error returned before the rest of the same change was applied.
        core = self.make()
        with mock.patch.object(core.prefs, 'save', side_effect=OSError('read only')):
            answer = core.prefs_set({'engine': {'polish': {'style': 'light'}}, 'voice': {'whisper': 'off'}})
        self.assertIn('设置未能保存', answer['error'])
        self.assertEqual(core.controller.whisper_mode, 'off')

    def test_the_last_settings_event_is_never_an_older_state(self):
        # Gemini BUG-16c: two changes at once, and the pages kept the first one's copy.
        core = self.make()
        emit = core._emit

        def slow(kind, value):
            if kind == 'prefs' and not done.is_set():
                done.set()
                core.prefs.update({'present': {'zoom': 300}}, persist=False)
                thread.start()
                time.sleep(.1)
            emit(kind, value)
        done = threading.Event()
        thread = threading.Thread(target=core._emit_prefs)
        core._emit = slow
        core.prefs_set({'appearance': {'theme': 'dark'}})
        thread.join(2)
        self.assertEqual(self.of('prefs')[-1]['present']['zoom'], 300)

    def test_two_engine_changes_in_a_row_leave_the_voice_on(self):
        # Gemini BUG-10: the second swap came before the first one's re-arm and took the voice for paused.
        control = FakeController()
        core = self.make(controller=control)
        control.want_armed, control.phase = True, 'idle'
        hold = threading.Event()
        arm = core._key_arm

        def late(**kwargs):
            hold.wait(2)
            arm(**kwargs)
        core._key_arm = late
        self.assertIsNone(core._swap_backend(FakeBackend(), 'openless'))
        self.assertFalse(control.want_armed, 'let go for the swap; its re-arm is on its way')
        self.assertIsNone(core._swap_backend(FakeBackend(), 'openless'))
        control.commands.clear()
        hold.set()
        wait_for(lambda: [name for name, _ in control.commands].count('arm') >= 1)
        time.sleep(.1)
        self.assertEqual([name for name, _ in control.commands].count('arm'), 2, 'the second swap re-arms as well')


class PolishQuoteTests(unittest.TestCase):
    def test_an_apostrophe_is_no_quote(self):
        # A26
        self.assertEqual(clean_output("'I'm ready'", 'I am ready'), "I'm ready")
        self.assertEqual(clean_output("'The users' files aren't here'", 'x'), "The users' files aren't here")
        self.assertEqual(clean_output("'A' and 'B'", 'x'), "'A' and 'B'")


class HotwordFileTests(unittest.TestCase):
    def test_a_dictionary_being_written_keeps_the_words_and_is_read_again(self):
        # Gemini BUG-18a: one failed read left the recogniser without hotwords until the next edit.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'dictionary.json')
            path.write_text(json.dumps([{'phrase': '点声'}], ensure_ascii=False), encoding='utf-8')
            settings = OpenLessSettings(folder)
            self.assertEqual(settings.hotwords(), ['点声'])
            stamp = path.stat().st_mtime_ns + 10**9
            path.write_text('[{"phrase": "点', encoding='utf-8')
            os.utime(path, ns=(stamp, stamp))
            self.assertEqual(settings.hotwords(), ['点声'])
            path.write_text(json.dumps([{'phrase': '点声'}, {'phrase': '气声'}], ensure_ascii=False), encoding='utf-8')
            os.utime(path, ns=(stamp, stamp))   # finished within the same tick of the file's clock
            self.assertEqual(sorted(settings.hotwords()), ['气声', '点声'])


class OtherAppTests(CoreCase):
    """R09: an app that can only be told to stop types what it heard - "本段已取消" was untrue."""

    def bridge(self, profile):
        sent = []
        return hotkey.HotkeyBackend(profile, sender=lambda events: sent.extend(events) or len(events), sleep=lambda seconds: None), sent

    def cancelled(self, profile):
        backend, _ = self.bridge(profile)
        seen = []
        control = Controller(lambda kind, value: seen.append((kind, value)), backend, FakeCapture)
        self.addCleanup(control.close)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control.want_armed = True
        control.command('cancel')
        wait_for(lambda: any(kind == 'state' and value['phase'] == 'disconnected' for kind, value in seen))
        return next(value['message'] for kind, value in seen if kind == 'state' and value['phase'] == 'disconnected')

    def test_only_an_app_that_discards_is_called_cancelled(self):
        self.assertEqual(self.cancelled('shandianshuo'), '本段已取消')
        message = self.cancelled('doubao_ime')
        self.assertNotIn('已取消', message)
        self.assertIn('可能仍会输入', message)

    def test_the_page_is_told_which_it_is(self):
        for profile, discards in (('shandianshuo', True), ('wechat', False), ('typeless', False)):
            core = self.make(engine_factory=lambda kind, engine, p=profile: self.bridge(p)[0])
            core.prefs_set({'engine': {'kind': 'hotkey', 'hotkey': {'profile': profile}}})
            self.assertIs(core.engine_view()['discards'], discards)
            core.close()

    def test_a_key_refused_as_the_retry_thread_ends_gets_one_of_its_own(self):
        # Gemini BUG-19c: the old thread's "retrying" ended only after its lock was free again.
        backend, _ = self.bridge('wechat')
        threads = []
        backend.spawn = threads.append
        backend.held = ['LCONTROL']
        with backend.lock:
            backend._schedule_retry()
        lock = backend.lock

        class Refused:
            """Another thread's refused key-up, in the moment the retry thread lets the lock go."""
            def __enter__(self):
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()
                if not backend.held and len(threads) == 1:
                    backend.held.append('LWIN')
                    backend._schedule_retry()
        backend.lock = Refused()
        with mock.patch.object(hotkey, 'RETRY_EVERY', 0):
            threads[0]()
        self.assertEqual(len(threads), 2, 'that key is retried too')


class LogTests(unittest.TestCase):
    """A03, A25: what core.log gets when OpenLess cannot be reached."""

    def log(self, reasons, endpoint='wss://127.0.0.1:8443/ws', env=None):
        client = backend_module.OpenLessBackend.__new__(backend_module.OpenLessBackend)
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), mock.patch.object(sys, 'stderr', stderr):
            for reason in reasons:
                client._log_failure(OSError(reason), endpoint)
        return stderr.getvalue()

    def test_no_part_of_a_proxy_address_or_a_configured_login(self):
        # An e-mail address as the user name has an @ of its own: the old mask ended there.
        text = self.log(['refused'], endpoint='wss://me:hidden@127.0.0.1:8443/ws',
                        env={'HTTPS_PROXY': 'http://alice@corp.example:s3cret@proxy.example:8080', 'ALL_PROXY': 'socks5://bob:pw1@10.0.0.1:1080'})
        for secret in ('s3cret', 'alice', 'corp.example', 'pw1', 'bob', 'hidden'):
            self.assertNotIn(secret, text)
        self.assertIn('HTTPS_PROXY', text, 'that one is set is worth knowing')
        self.assertIn('127.0.0.1:8443', text)

    def test_reasons_that_take_turns_are_said_once_each(self):
        self.assertEqual(len(self.log(['refused', 'timed out'] * 50).splitlines()), 2)


class ClipboardTests(unittest.TestCase):
    def test_without_an_owner_window_the_clipboard_is_not_touched(self):
        # A18: opened for nobody, it was emptied and then refused the text.
        calls, memory = [], {}

        def alloc(flags, size):
            memory['buffer'] = (clipboard.c.c_char * size)()
            return 77
        user32 = types.SimpleNamespace(CreateWindowExW=lambda *a: 0, DestroyWindow=lambda hwnd: calls.append('destroy'),
                                       OpenClipboard=lambda owner: calls.append('open') or 1, EmptyClipboard=lambda: calls.append('empty') or 1,
                                       SetClipboardData=lambda fmt, handle: None, CloseClipboard=lambda: 1)
        kernel32 = types.SimpleNamespace(GlobalAlloc=alloc, GlobalLock=lambda handle: clipboard.c.addressof(memory['buffer']),
                                         GlobalUnlock=lambda handle: None, GlobalFree=lambda handle: calls.append('free'))
        with mock.patch.object(clipboard, 'user32', user32), mock.patch.object(clipboard, 'kernel32', kernel32):
            with self.assertRaises(OSError):
                clipboard.copy_text('你好')
        self.assertEqual(calls, ['free'])


# -- Tidepool and the voice at logon ------------------------------------------------------------
class TidepoolTests(CoreCase):
    def test_a_pause_still_being_cancelled_stays_ours_until_it_can_be_resumed(self):
        # R20, A13: "still cancelling" was taken for "no longer ours", and Tidepool stayed paused.
        state = dict(ok=True, fresh=True, control_supported=True, receiver_pid=123, enabled=False,
                     cancel_pending=True, cancel_generation=5, cancel_error=None)

        def request(method, route, payload=None):
            if method == 'POST':
                state['enabled'] = payload['action'] == 'resume'
            return dict(state)
        adapter = TidepoolAdapter(self.base, request=request)
        adapter.presenter_pause = (123, 5)
        self.assertFalse(adapter.restore_presenter_pause())
        self.assertEqual(adapter.presenter_pause, (123, 5))
        state['cancel_pending'] = False
        self.assertTrue(adapter.restore_presenter_pause())
        self.assertTrue(state['enabled'])
        adapter.presenter_pause = (123, 4)   # another generation: the user's own pause since
        self.assertFalse(adapter.restore_presenter_pause())
        self.assertIsNone(adapter.presenter_pause)

    def test_handing_it_back_is_tried_again(self):
        core = self.make()
        answers = [False, RuntimeError('接收器没有响应'), True]
        tidepool = types.SimpleNamespace(presenter_pause=(1, 1), calls=0)

        def restore():
            answer = answers[min(tidepool.calls, 2)]
            tidepool.calls += 1
            if isinstance(answer, Exception):
                raise answer
            if answer:
                tidepool.presenter_pause = None
            return answer
        tidepool.restore_presenter_pause = restore
        core.tidepool = tidepool
        with mock.patch.object(core_module, 'HAND_BACK_RETRY', (0, 0, 0, 0), create=True):
            core._end_exclusive()
        self.assertEqual(tidepool.calls, 3)

    def exclusive(self, failures):
        control = FakeController()
        core = self.make(controller=control)
        core.prefs.update({'devices': {'coexist': False}}, persist=False)
        core.tidepool_state = {'control_supported': True}
        core.tidepool_polled.set()
        tries = []

        def pause(action, temporary=False):
            tries.append(action)
            if len(tries) <= failures:
                raise RuntimeError('暂时连不上 Tidepool')
            return {'ok': True}
        core.tidepool.control = pause
        return core, control, tries

    def test_the_voice_comes_back_on_although_tidepool_could_not_be_paused_at_once(self):
        # A13: one failed try at logon, and the pen stayed off until the user noticed.
        core, control, tries = self.exclusive(failures=2)
        with mock.patch.object(core_module, 'RESTORE_RETRY', (0, 0, 0), create=True):
            core._restore_arm()
        self.assertEqual(len(tries), 3)
        self.assertIn('arm', [name for name, _ in control.commands])
        self.assertEqual(len(self.of('notice')), 1, 'said once, with what happens next')
        self.assertIn('会自动重试', self.of('notice')[0])

    def test_a_pause_pressed_meanwhile_is_not_undone(self):
        # Gemini BUG-17a, 17b
        core, control, tries = self.exclusive(failures=1)
        core.closed.wait = lambda seconds=None: core.action('disarm') and False
        with mock.patch.object(core_module, 'RESTORE_RETRY', (0, 0, 0), create=True):
            core._restore_arm()
        self.assertNotIn('arm', [name for name, _ in control.commands])
        control.commands.clear()
        control.want_armed, control.phase = True, 'idle'

        def refuse(action, temporary=False):
            core.action('disarm')   # 暂停, pressed while Tidepool was asked to resume
            raise RuntimeError('Tidepool 没有恢复')
        core.tidepool.control = refuse
        self.assertIn('error', core.tidepool_action('resume'))
        self.assertNotIn('arm', [name for name, _ in control.commands])

    def test_giving_tidepool_the_voice_ends_the_retries(self):
        # Tidepool could not be paused at logon; the user gave it the voice (恢复收音) meanwhile, and the
        # next try took it away again.
        core, control, tries = self.exclusive(failures=1)
        asked = []

        def meanwhile(seconds=None):
            if not asked:
                core.tidepool = types.SimpleNamespace(
                    control=lambda action, temporary=False: asked.append(action), snapshot=lambda: {'control_supported': True})
                self.assertNotIn('error', core.tidepool_action('resume'))
            return False
        core.closed.wait = meanwhile
        with mock.patch.object(core_module, 'RESTORE_RETRY', (0, 0, 0), create=True):
            core._restore_arm()
        self.assertEqual(asked, ['resume'], 'not paused again')
        self.assertNotIn('arm', [name for name, _ in control.commands])


class ToolPreviewTests(CoreCase):
    def test_the_next_preview_takes_the_lens_away(self):
        # A21: the magnifier stayed on the desktop when another tool was tried within its 3 seconds.
        core = self.make()
        core.preview_tool('magnifier')
        core.preview_tool('laser')
        core.preview_tool('laser')
        shown = [(p['tool'], p['active']) for p in self.of('pointer')]
        self.assertEqual(shown, [('magnifier', True), ('magnifier', False), ('laser', True), ('laser', True)])
        timer = core.tool_preview[0]
        timer.cancel()
        timer.function()
        self.assertEqual(self.of('pointer')[-1]['active'], False)
        self.assertIsNone(core.tool_preview)


if __name__ == '__main__':
    unittest.main()
