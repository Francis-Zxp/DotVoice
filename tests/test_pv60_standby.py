"""Dual standby (design/PV60.md): the Baseus pen and the Hanvon PV60 stand by at once, one
controller arbitrates, each recording keeps one owner. Fake sessions, captures, transports and
clocks only: no HID device, microphone or input injection."""
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import pv60
from bridge.audio import SETTLE
from bridge.backend import BackendBusy
from bridge.controller import PV60_GONE, PV60_METER_NOTICE, Controller, Pen, Preroll
from bridge.pv60_trace import PV60Trace

try:
    from .core_fakes import FakeTree, make_core
    from .test_bridge import FakeBackend, event, wait_for
    from .test_instances import A_HID, A_USB, PARENTS, found, report
    from .test_pv60 import DEVICE, DOWN, UP, FakeHid
except ImportError:
    from core_fakes import FakeTree, make_core
    from test_bridge import FakeBackend, event, wait_for
    from test_instances import A_HID, A_USB, PARENTS, found, report
    from test_pv60 import DEVICE, DOWN, UP, FakeHid

PV60_USB = r'USB\VID_0611&PID_3001\6&2B4C9E1&0&4'
PV60_HID = r'\\?\HID#VID_0611&PID_3001&MI_05#8&1F2E3D4&0&0000#{4D1E55B2-F16F-11CF-88CB-001111000030}'
PV60_PARENTS = {**PARENTS,
                r'HID\VID_0611&PID_3001&MI_05\8&1F2E3D4&0&0000': r'USB\VID_0611&PID_3001&MI_05\7&3A2B1C&0&0005',
                r'USB\VID_0611&PID_3001&MI_05\7&3A2B1C&0&0005': PV60_USB}
PV60_TARGET = {'id': 'pv60:5ca1ab1e', 'parent': PV60_USB}
SPEECH = b'\x10\x27\xf0\xd8' * 400   # 50 ms, loud
READ_FAILED = pv60.READ_FAILED


def closed(session):
    """close() returns once the handle is released; its last trace flush may still follow."""
    session.close()
    if session.thread:
        session.thread.join(2)


class FakeClock:
    def __init__(self, now=1000.0):
        self.now, self.lock = now, threading.Lock()

    def __call__(self):
        with self.lock:
            return self.now

    def advance(self, seconds):
        with self.lock:
            self.now += seconds


class FakeSession:
    """A PV60 session without HID. begin() is ready at once unless auto_ready is off. press()
    plays its HID thread: the controller's answer decides the microphone writes, recorded in
    `writes` as the real worker would make them ('on' / 'resend' / 'off')."""
    instances = []
    auto_ready = True

    def __init__(self, on_voice, on_error, transport_factory=None, trace=None, on_ready=None, epoch=0,
                 active=None, clock=None, off_backstop=None, on_backstop=None):
        self.on_voice, self.on_error, self.on_ready = on_voice, on_error, on_ready
        self.trace, self.epoch = trace, epoch
        self.active = active or (lambda recording: True)
        self.off_backstop = off_backstop
        self.on_backstop = on_backstop
        self.receiver = None
        self.on_key = None
        self.writes, self.verdicts, self.resends, self.close_reasons, self.heard = [], [], [], [], []
        self.begun = self.closed = self.close_error = self.handshaken = self.missing = False
        self.error = None
        self.battery = None
        type(self).instances.append(self)

    def begin(self):
        self.begun = True
        if type(self).auto_ready:
            self.ready()

    def ready(self):
        self.handshaken = True  # as the real worker: set before on_ready
        self.on_ready()

    def fail(self, message=READ_FAILED):
        self.on_error(message)

    def press(self, down=True):
        answer = self.on_voice(down, time.monotonic())
        self.verdicts.append(answer)
        verdict, value = answer
        if verdict == 'start':
            self.writes.append(('on', value, 'key'))
            self.resends.append(value)
        elif verdict in ('stop', 'finish'):
            self.resends = [r for r in self.resends if r != value]
        return answer

    def mic_refresh(self, recording, why):
        self.writes.append(('refresh', recording, why))

    def run_resends(self):
        """The worker's +300 / +600 ms resends, now: only while that recording is active."""
        for recording in self.resends:
            if self.active(recording):
                self.writes.append(('resend', recording))
        self.resends = []

    def mic_on(self, recording):
        self.writes.append(('on', recording, 'queued'))

    def mic_off(self, recording, reason):
        self.resends = [r for r in self.resends if r != recording]
        self.writes.append(('off', recording, reason))

    def audio_heard(self, recording, peak):
        self.heard.append((recording, peak))
        self.resends = [r for r in self.resends if r != recording]

    def offs(self, recording):
        return [w for w in self.writes if w[0] == 'off' and w[1] == recording]

    def close(self, reason=None):
        self.close_reasons.append(reason)
        if self.close_error:
            raise RuntimeError('PV60 HID 线程尚未退出，请勿启动第二个会话')
        if not self.closed:
            self.writes.append(('off', None, 'close'))
        self.closed = True

    def status(self):
        mv, at = self.battery or (None, None)
        return {'ready': not self.closed, 'reply': None, 'reply_at': None, 'pen_at': None, 'pen_what': None,
                'battery_mv': mv, 'battery_at': at}


class Captures:
    """A capture factory remembering each capture: its pen, receiver and settle time."""

    def __init__(self):
        self.opened = []
        captures = self

        class Capture:
            def __init__(inner, callback, error, target=None, device='baseus', settle=None):
                inner.callback, inner.error, inner.target = callback, error, target
                inner.device, inner.settle, inner.closed = device, settle, False
                inner.endpoint = ({'index': 3, 'name': '麦克风 (Ai Pointer)', 'path': None} if device == 'pv60'
                                  else {'index': 1, 'name': '麦克风 (BaseusPresent)', 'path': None})
                captures.opened.append(inner)

            def start(inner):
                pass

            def close(inner):
                inner.closed = True

        self.factory = Capture

    def of(self, device):
        return [c for c in self.opened if c.device == device]


class Case(unittest.TestCase):
    def setUp(self):
        FakeSession.instances = []
        FakeSession.auto_ready = True
        patcher = patch('bridge.pv60.PV60Session', FakeSession)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.captures = Captures()
        self.backend = FakeBackend()
        self.notified = []

    def controller(self, mode='toggle', device='auto', pv60=True, baseus=True, arm=True, clock=None, ready=True):
        control = Controller(lambda *value: self.notified.append(value), self.backend, self.captures.factory,
                             device=device, mode=mode)
        self.addCleanup(control.close)
        control.whisper_mode = 'off'  # audio passes the front end untouched: what is sent is what was heard
        if clock is not None:
            control.clock = clock
        control.receivers(baseus, dict(PV60_TARGET) if pv60 else None)
        if arm:
            control.command('arm')
            wait_for(lambda: control.phase == 'idle')
            if pv60 and ready:
                wait_for(lambda: control.pv60_ready)
        return control

    def session(self):
        return FakeSession.instances[-1]

    def notices(self):
        return [value for kind, value in self.notified if kind == 'notice']

    def refusals(self):
        """The reasons of the refused presses said so far (('refused', {...}) events)."""
        return [value['reason'] for kind, value in self.notified if kind == 'refused']

    def sent(self):
        return [call[1] for call in self.backend.calls if isinstance(call, tuple)]

    def complete(self, control, text='好'):
        self.backend.incoming.put({'type': 'result', 'text': text})
        wait_for(lambda: control.phase == 'idle')

    def pv60_record(self, control, audio=(SPEECH,)):
        """A whole PV60 recording (toggle): press, speak, press. Returns its recording id."""
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        wait_for(lambda: control.phase == 'recording')
        for pcm in audio:
            self.captures.of('pv60')[-1].callback(pcm)
        session.press(False)
        self.assertEqual(session.press(True), ('stop', recording))
        wait_for(lambda: control.phase in ('processing', 'idle'))
        return recording


class StandbyTests(Case):
    def test_both_pens_stand_by_and_each_records_from_its_own_microphone(self):
        control = self.controller()
        baseus, pv60_mic = self.captures.of('baseus'), self.captures.of('pv60')
        self.assertEqual((len(baseus), len(pv60_mic)), (1, 1), 'two captures, one per pen')
        self.assertEqual((baseus[0].settle, pv60_mic[0].settle), (SETTLE, 0))
        self.assertEqual(pv60_mic[0].target, PV60_TARGET)
        session = self.session()
        self.assertTrue(session.begun)
        self.assertEqual(session.receiver, PV60_TARGET)
        self.assertEqual([w for w in session.writes if w[0] == 'on'], [], 'no microphone ON while standing by')
        a, b = b'\x01\x00' * 800, b'\x02\x00' * 800
        control.on_hid(event(0x76))  # Baseus ⑥ held
        wait_for(lambda: control.phase == 'recording')
        baseus[0].callback(a)
        pv60_mic[0].callback(b)
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [a])
        self.complete(control)
        recording = self.pv60_record(control, audio=())
        baseus[0].callback(a)
        self.assertEqual(self.sent(), [a], 'the Baseus microphone never feeds a PV60 recording')
        self.complete(control)
        self.assertEqual(session.writes[0], ('on', recording, 'key'))
        self.assertEqual(self.backend.calls.count('start'), 2)
        self.assertEqual(self.backend.calls.count('connect'), 1, 'one engine, one controller')

    def test_the_first_audible_pv60_buffer_stops_its_microphone_resends(self):
        control = self.controller()
        mic = self.captures.of('pv60')[0]
        session = self.session()
        verdict, recording = session.press(True)
        mic.callback(b'\x01\x00\xff\xff' * 400)  # digital silence (±1): the pen microphone is not on yet
        self.assertEqual(session.heard, [])
        mic.callback(SPEECH)
        mic.callback(SPEECH)
        self.assertEqual(session.heard, [(recording, 10000)], 'said once, with the recording it belongs to')
        session.press(False)
        session.press(True)
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        control.on_hid(event(0x76))  # a Baseus recording never tells the PV60 anything
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        mic.callback(SPEECH)
        self.assertEqual(session.heard, [(recording, 10000)])

    def test_the_pv60_records_audio_while_its_press_is_still_queued(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        b1, b2 = b'\x03\x00' * 800, b'\x04\x00' * 800
        mic = self.captures.of('pv60')[0]
        mic.callback(b1)  # pre-roll, from before the press
        self.assertEqual(self.session().press(True)[0], 'start')
        mic.callback(b2)  # the HID thread already opened this pen's buffer
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'recording')
        wait_for(lambda: self.sent() == [b1, b2])

    def test_starting_the_pv60_never_waits_for_its_handshake(self):
        FakeSession.auto_ready = False
        control = self.controller(ready=False)
        self.assertEqual(control.phase, 'idle', 'armed while the PV60 handshake still runs')
        self.assertFalse(control.pv60_ready)
        session = self.session()
        self.assertEqual(session.press(True), ('reject', 'pv60_not_ready'))
        wait_for(lambda: 'pv60_not_ready' in self.refusals())
        self.assertEqual(session.writes, [], 'a refused press never switches the microphone on')
        session.press(False)
        control.on_hid(event(0x76))  # the Baseus pen does not wait for it
        wait_for(lambda: control.phase == 'recording')
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        self.assertEqual(self.captures.of('pv60'), [])
        session.ready()
        wait_for(lambda: control.pv60_ready)
        self.assertEqual(len(self.captures.of('pv60')), 1, 'its microphone opens once it is ready')
        self.pv60_record(control)
        self.assertEqual(self.backend.calls.count('start'), 2)

    def test_a_pv60_failure_drops_only_the_pv60_and_is_tried_again_later(self):
        clock = FakeClock()
        control = self.controller(clock=clock)
        first, baseus = self.session(), self.captures.of('baseus')[0]
        calls = list(self.backend.calls)
        first.fail(READ_FAILED)
        wait_for(lambda: control.pv60_state == 'retrying')
        self.assertTrue(first.closed)
        self.assertTrue(self.captures.of('pv60')[0].closed)
        self.assertFalse(baseus.closed, 'the Baseus microphone stays open')
        self.assertEqual(self.backend.calls, calls, 'the engine is not touched')
        self.assertEqual((control.phase, control.pv60_message), ('idle', READ_FAILED))
        self.assertEqual(self.notices(), [READ_FAILED])
        time.sleep(0.3)
        self.assertEqual(len(FakeSession.instances), 1, 'not before its delay')
        clock.advance(2.1)
        wait_for(lambda: len(FakeSession.instances) == 2)
        second = self.session()
        self.assertEqual(second.epoch, first.epoch + 1, 'a new connection epoch')
        wait_for(lambda: control.pv60_ready)
        second.fail('PV60 接收器写入失败（可能已拔出或休眠）')
        wait_for(lambda: control.pv60_state == 'retrying')
        clock.advance(2.1)
        time.sleep(0.3)
        self.assertEqual(len(FakeSession.instances), 2, 'the next failure waits longer')
        clock.advance(3.0)
        wait_for(lambda: len(FakeSession.instances) == 3)
        self.assertEqual(self.notices(), [READ_FAILED], 'said once per run of failures')
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.assertIs(self.captures.of('baseus')[0], baseus)

    def test_a_pv60_failure_during_its_recording_fails_only_that_recording(self):
        control = self.controller()
        session, baseus = self.session(), self.captures.of('baseus')[0]
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        session.fail(READ_FAILED)
        wait_for(lambda: control.phase == 'idle' and control.pv60_state == 'retrying')
        failed = [value for kind, value in self.notified if kind == 'failed']
        self.assertEqual([f['message'] for f in failed], [READ_FAILED])
        self.assertEqual(session.offs(recording)[0][2], 'failed: ' + READ_FAILED)
        self.assertIn('cancel', self.backend.calls)
        self.assertNotIn('close', self.backend.calls, 'no reconnect cycle')
        self.assertFalse(baseus.closed)
        self.assertNotIn(READ_FAILED, self.notices(), 'the failed recording already said it')

    def test_unplugging_the_pv60_ends_only_its_standby(self):
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        control.receivers(True, None)  # the core saw its receiver go
        wait_for(lambda: session.closed)
        self.assertEqual(session.close_reasons[-1], 'unplugged')
        self.assertEqual([value['message'] for kind, value in self.notified if kind == 'failed'], [PV60_GONE])
        self.assertTrue(session.offs(recording), 'its microphone is told to switch off')
        self.assertTrue(self.captures.of('pv60')[0].closed)
        wait_for(lambda: control.pv60_state == 'absent')
        self.assertFalse(self.captures.of('baseus')[0].closed)
        control.receivers(True, dict(PV60_TARGET))  # plugged in again: a new session at once
        wait_for(lambda: len(FakeSession.instances) == 2 and control.pv60_ready)

    def test_a_press_whose_receiver_went_before_its_start_was_handled_records_nothing(self):
        class Parked(FakeBackend):
            """poll() waits while `hold`: the controller thread is parked at the end of a pass."""
            def __init__(inner):
                super().__init__()
                inner.hold, inner.parked, inner.release = False, threading.Event(), threading.Event()

            def poll(inner):
                if inner.hold:
                    inner.hold = False
                    inner.parked.set()
                    inner.release.wait(2)
                return super().poll()
        self.backend = Parked()
        control = self.controller()
        session = self.session()
        self.backend.hold = True
        self.assertTrue(self.backend.parked.wait(2))
        control.receivers(True, None)  # unplugged; the controller has not looked yet
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        self.backend.release.set()
        wait_for(lambda: session.closed)
        time.sleep(0.2)
        self.assertNotIn('start', self.backend.calls, 'its start, still queued, found no owner')
        self.assertEqual(session.offs(recording)[0][:2], ('off', recording))
        self.assertEqual((control.owner, control.phase), (None, 'idle'))

    def test_plugging_in_a_pen_never_overrides_the_users_pause(self):
        control = self.controller(arm=False)
        control.receivers(True, dict(PV60_TARGET))
        time.sleep(0.4)
        self.assertEqual((FakeSession.instances, self.captures.opened), ([], []))
        self.assertFalse(control.want_armed)
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        control.command('disarm')
        wait_for(lambda: control.phase == 'disconnected')
        session = self.session()
        self.assertTrue(session.closed)
        self.assertEqual(session.close_reasons[-1], None)
        self.assertTrue(all(c.closed for c in self.captures.opened), 'pausing stops everything as before')
        control.receivers(True, dict(PV60_TARGET))
        time.sleep(0.4)
        self.assertEqual(len(FakeSession.instances), 1)

    def test_only_a_pv60_receiver_is_plugged_in(self):
        control = self.controller(baseus=False)
        self.assertEqual(self.captures.of('baseus'), [], 'no Baseus receiver: none of its microphone')
        self.pv60_record(control)
        self.complete(control)
        control.receivers(True, dict(PV60_TARGET))  # a Baseus receiver arrives
        wait_for(lambda: len(self.captures.of('baseus')) == 1)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')

    def test_a_baseus_microphone_that_fails_beside_the_pv60_drops_alone(self):
        control = self.controller()
        baseus = self.captures.of('baseus')[0]
        baseus.error('BS-OH085 麦克风停止返回数据，请重连接收器')
        wait_for(lambda: baseus.closed)
        self.assertEqual(control.phase, 'idle')
        self.assertTrue(control.pv60_ready, 'the PV60 still stands by')
        self.assertIn('BS-OH085 麦克风停止返回数据，请重连接收器', self.notices())
        self.pv60_record(control)
        self.complete(control)

    def test_without_a_pv60_a_baseus_microphone_failure_is_an_error_as_before(self):
        control = self.controller(pv60=False)
        self.captures.of('baseus')[0].error('BS-OH085 麦克风停止返回数据，请重连接收器')
        wait_for(lambda: control.phase == 'error')
        self.assertIn('close', self.backend.calls)
        self.assertEqual(FakeSession.instances, [])


class ArbitrationTests(Case):
    def test_toggle_start_stop_and_a_press_while_recognising(self):
        control = self.controller()
        session = self.session()
        recording = self.pv60_record(control)
        self.assertEqual(control.phase, 'processing')
        self.assertEqual(session.press(True), ('reject', 'processing'))
        wait_for(lambda: 'processing' in self.refusals())
        session.press(False)
        self.complete(control)
        time.sleep(0.1)
        self.assertEqual(self.backend.calls.count('start'), 1, 'a refused press never starts later')
        self.assertEqual([w for w in session.writes if w[0] == 'on'], [('on', recording, 'key')])

    def test_a_stop_pressed_while_the_engine_still_starts_is_kept(self):
        control = self.controller()
        session = self.session()
        self.backend.gate = threading.Event()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'starting')
        session.press(False)
        self.assertEqual(session.press(True), ('stop', recording), 'decided at once')
        self.assertEqual(session.resends, [], 'its microphone resends are cancelled')
        session.run_resends()
        self.assertNotIn(('resend', recording), session.writes)
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual((self.backend.calls.count('start'), self.backend.calls.count('stop')), (1, 1))

    def test_the_wizard_key_test_never_records(self):
        control = self.controller()
        session = self.session()
        control.meter(5)
        wait_for(lambda: any(kind == 'meter' for kind, _ in self.notified))
        self.assertEqual(session.press(True), ('reject', 'key_test'))
        wait_for(lambda: ('key', 'start') in self.notified)
        time.sleep(0.1)
        self.assertEqual((session.writes, self.notices()), ([], []))
        self.assertNotIn('start', self.backend.calls)

    def test_a_press_of_another_pen_while_one_starts_is_refused_and_not_queued(self):
        control = self.controller()
        session = self.session()
        self.backend.gate = threading.Event()
        control.on_hid(event(0x74))  # Baseus short press: starting
        wait_for(lambda: control.phase == 'starting')
        self.assertEqual(session.press(True), ('reject', 'starting'))
        self.assertEqual(session.writes, [])
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'recording')
        control.on_hid(event(0))
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        time.sleep(0.2)
        self.assertEqual(self.backend.calls.count('start'), 1)
        self.assertEqual(control.owner, None)

    def test_a_baseus_press_while_the_pv60_starts_is_refused_and_its_latch_remembered(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.session().press(True)
        wait_for(lambda: control.phase == 'starting')
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        self.backend.gate.set()
        wait_for(lambda: 'starting' in self.refusals())
        refused = [value for kind, value in self.notified if kind == 'refused'][-1]
        self.assertEqual((refused['key'], refused['latched'], refused['owner']['model']), ('⑥', True, 'pv60'))
        self.assertEqual(control.owner['model'], 'pv60')
        self.assertEqual(control.latch_hint(None), 'refused', 'its 75 later is no lost start')
        self.assertEqual(self.backend.calls.count('start'), 1)

    def test_two_pens_pressed_at_once_never_both_record(self):
        control = self.controller()
        session = self.session()
        for round_ in range(3):
            self.backend.gate = threading.Event()
            barrier, answers = threading.Barrier(2), []
            ons = len([w for w in session.writes if w[0] == 'on'])
            presses = [lambda: answers.append(session.press(True)), lambda: control.on_hid(event(0x74))]
            threads = [threading.Thread(target=lambda p=p: (barrier.wait(), p())) for p in presses]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.backend.gate.set()
            wait_for(lambda: control.phase == 'recording')
            wait_for(lambda: self.refusals(), timeout=3)  # the other pen was told to wait
            self.assertEqual(self.backend.calls.count('start'), round_ + 1, 'exactly one recording')
            session.press(False)
            control.on_hid(event(0))
            if control.owner['model'] == 'pv60':
                self.assertEqual(answers[0][0], 'start')
                session.press(True)  # its own second press ends it
                session.press(False)
            else:
                self.assertEqual(answers[0][0], 'reject')
                self.assertIn(answers[0][1], ('starting', 'other_pen'))
                self.assertEqual(len([w for w in session.writes if w[0] == 'on']), ons,
                                 'the pen that lost never switched its microphone on')
                control.on_hid(event(0x75))
                control.on_hid(event(0))
            wait_for(lambda: control.phase == 'processing')
            self.complete(control)
            self.notified.clear()

    def test_another_pen_can_neither_end_nor_steal_a_recording(self):
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        for code in (0x77, 0x75, 0x74):  # a Baseus pen: releases, short stops, a start
            control.on_hid(event(code))
            control.on_hid(event(0))
        time.sleep(0.3)
        self.assertEqual(control.phase, 'recording')
        self.assertEqual(control.owner['recording'], recording)
        self.assertEqual(len(self.captures.of('baseus')), 1, 'its microphone never moved')
        self.assertEqual(control._pv60_voice(session.epoch - 1, True, 0.0), ('reject', 'other_pen'),
                         'an old connection epoch is another pen')
        control.command('stop')  # the UI's own stop: explicit, ends whatever records
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(session.press(True), ('reject', 'other_pen'))
        session.press(False)
        time.sleep(0.2)
        self.assertEqual((control.phase, control.owner['model']), ('recording', 'baseus'))
        self.assertEqual([w for w in session.writes if w[0] == 'on'], [('on', recording, 'key')])

    def test_hardware_keys_without_an_owner_match_never_stop(self):
        control = self.controller()
        self.assertTrue(control._from_owner(None), 'the UI')
        self.assertFalse(control._from_owner(Pen('baseus', None, None)), 'no recording: nothing to stop')
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.assertTrue(control._from_owner(Pen('baseus', None, None)))
        self.assertFalse(control._from_owner(Pen('baseus', {'id': 'baseus:other'}, None)))
        self.assertFalse(control._from_owner(Pen('pv60', None, None)))

    def test_the_pv60_voice_key_always_toggles_even_with_hold_chosen(self):
        # 0.12 (B10): the firmware sends the voice key's up edge 19-25 ms after its down edge at the
        # press, so 'hold' (按住说话) ended every recording at once with ~0.2 s of audio. The up edge
        # now decides nothing; an old 'hold' setting records like 单击切换.
        self.assertEqual(Controller.__init__.__defaults__[-1], 'toggle', 'the default is 单击切换')
        control = self.controller(mode='hold')
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(session.press(False), ('ignore', None), 'the up edge 25 ms later ends nothing')
        time.sleep(0.2)
        self.assertEqual(control.phase, 'recording')
        self.assertEqual(control.message, '正在录音；再按一次语音键结束')
        self.assertEqual(session.press(True), ('stop', recording))
        wait_for(lambda: control.phase == 'processing')


class MicrophoneOffTests(Case):
    def test_a_normal_end_switches_it_off_at_the_cutoff(self):
        control = self.controller()
        session = self.session()
        recording = self.pv60_record(control)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        session.run_resends()
        self.assertNotIn(('resend', recording), session.writes, 'no ON after its OFF')
        self.complete(control)
        self.assertEqual(len(session.offs(recording)), 1, 'once per recording')

    def test_cancel_switches_it_off_at_once_and_keeps_the_standby(self):
        control = self.controller()
        session = self.session()
        self.backend.gate = threading.Event()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'starting')
        control.command('cancel')  # the engine is still starting: not waited for
        self.assertEqual(session.offs(recording), [('off', recording, 'cancel')])
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'idle')
        self.assertFalse(session.closed, 'a cancelled recording leaves the PV60 standing by')
        self.assertIs(self.session(), session)
        self.pv60_record(control)

    def test_refused_presses_switch_it_off(self):
        class Busy(FakeBackend):
            def start(self):
                super().start()
                raise BackendBusy('busy')
        self.backend = Busy()
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: session.offs(recording))
        self.assertEqual(session.offs(recording), [('off', recording, 'busy')])
        wait_for(lambda: control.phase == 'idle' and control.owner is None)

    def test_a_note_the_hotkey_bridge_cannot_keep_switches_it_off(self):
        class Typing(FakeBackend):
            external, name = True, '闪电说'
        self.backend = Typing()
        control = self.controller()
        control.set_destination('notes')
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: session.offs(recording))
        self.assertEqual(session.offs(recording), [('off', recording, 'refused')])
        self.assertNotIn('start', self.backend.calls)

    def test_a_silent_recording_switches_it_off_once(self):
        control = self.controller()
        session = self.session()
        recording = self.pv60_record(control, audio=[bytes(1600)] * 16)
        wait_for(lambda: control.phase == 'idle')
        self.assertIn('empty', [kind for kind, _ in self.notified])
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_a_failed_recording_switches_it_off(self):
        class Cloud(FakeBackend):
            partial_source = 'cloud'
        self.backend = Cloud()
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        self.backend.incoming.put({'kind': 'error', 'message': '网络中断'})
        wait_for(lambda: session.offs(recording))
        self.assertEqual(session.offs(recording), [('off', recording, 'failed: 网络中断')])

    def test_pause_and_quit_switch_it_off(self):
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        control.command('disarm')
        self.assertEqual(session.offs(recording), [('off', recording, 'disarm')])
        wait_for(lambda: session.closed)
        self.assertEqual(session.writes[-1], ('off', None, 'close'), 'and the session closes with one')
        control.command('arm')
        wait_for(lambda: len(FakeSession.instances) == 2 and control.pv60_ready)
        second = self.session()
        verdict, recording = second.press(True)
        wait_for(lambda: control.phase == 'recording')
        control.close()
        self.assertTrue(second.closed)
        self.assertEqual(second.offs(recording)[0][1], recording)
        self.assertEqual(second.writes[-1], ('off', None, 'close'))


class AudioTests(Case):
    def test_preroll_is_kept_per_pen_by_duration(self):
        roll = Preroll(0.2)
        for n in range(6):
            roll.append(bytes([n, 0]) * 800)  # 50 ms each
        self.assertEqual([c[0] for c in roll.take()], [2, 3, 4, 5], '200 ms')
        for n in range(3):
            roll.append(bytes([n, 0]) * 1600)  # 100 ms each
        self.assertEqual([c[0] for c in roll.take()], [1, 2])
        control = self.controller()
        a, b = b'\x05\x00' * 800, b'\x06\x00' * 800
        self.captures.of('baseus')[0].callback(a)
        self.captures.of('pv60')[0].callback(b)
        self.session().press(True)
        wait_for(lambda: control.phase == 'recording')
        wait_for(lambda: self.sent() == [b])
        time.sleep(0.1)
        self.assertEqual(self.sent(), [b], "the Baseus pen's pre-roll never reaches a PV60 recording")

    def test_late_buffers_from_a_replaced_capture_are_dropped(self):
        control = self.controller()
        old = self.captures.of('pv60')[0]
        self.session().fail(READ_FAILED)
        wait_for(lambda: control.pv60_state == 'retrying')
        control.pv60_retry_at = 0
        wait_for(lambda: control.pv60_ready)
        new = self.captures.of('pv60')[1]
        self.assertIsNot(old, new)
        self.session().press(True)
        wait_for(lambda: control.phase == 'recording')
        stale, fresh = b'\x07\x00' * 800, b'\x08\x00' * 800
        old.callback(stale)  # a buffer still on its way from the closed capture
        new.callback(fresh)
        wait_for(lambda: fresh in self.sent())
        time.sleep(0.1)
        self.assertNotIn(stale, self.sent())
        self.assertEqual(len(control.prerolls['pv60'].chunks), 0)

    def test_audio_queued_before_the_cutoff_goes_out_before_the_engine_stops(self):
        entered, gate = threading.Event(), threading.Event()
        c2, c3, c4, c5 = (bytes([n, 0]) * 800 for n in (2, 3, 4, 5))

        class Slow(FakeBackend):
            def feed(self, data):
                if data == c2:
                    entered.set()
                    gate.wait(2)
                super().feed(data)
        self.backend = Slow()
        control = self.controller(pv60=False)
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control.command('stop')
        wait_for(lambda: control.stop_at is not None)
        control._audio(c2)
        self.assertTrue(entered.wait(2))
        control._audio(c3)  # captured before the cutoff point, queued behind c2
        time.sleep(0.3)  # the tail runs out while the controller is still busy with c2
        control._audio(c4)  # captured after the cutoff point: not part of the recording
        gate.set()
        wait_for(lambda: control.phase == 'processing')
        control._audio(c5)
        time.sleep(0.1)
        audio = [call for call in self.backend.calls if isinstance(call, tuple) or call == 'stop']
        self.assertEqual(audio, [('pcm', c2), ('pcm', c3), 'stop'])

    def test_a_pv60_stop_pressed_while_the_engine_starts_cuts_at_the_press(self):
        # The engine took long to start: what was said after the second press (plus its tail) is
        # not part of the recording, and the pen microphone goes off as soon as the engine is up.
        control = self.controller()
        self.backend.gate = threading.Event()
        mic, session = self.captures.of('pv60')[0], self.session()
        a1, a2 = bytes([1, 0]) * 800, bytes([2, 0]) * 800
        verdict, recording = session.press(True)
        mic.callback(a1)
        session.press(False)
        self.assertEqual(session.press(True), ('stop', recording))
        mic.callback(a2, control.owner['stop'] + 0.6)  # captured after the 0.55 s PV60 tail
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [a1])
        self.assertEqual([w[2] for w in session.offs(recording)], ['cutoff'])

    def test_the_meter_names_its_pen_and_reuses_the_open_capture(self):
        control = self.controller()
        self.session().press(True)  # the pen pressed last
        wait_for(lambda: control.phase == 'recording')
        control.command('cancel')
        wait_for(lambda: control.phase == 'idle')
        self.notified.clear()
        control.meter(5)
        wait_for(lambda: any(kind == 'meter' for kind, _ in self.notified))
        self.assertEqual([v for k, v in self.notified if k == 'meter'], [{'ok': True, 'message': '', 'source': 'pv60'}])
        control.last_meter_idle = 0
        self.captures.of('baseus')[-1].callback(SPEECH)  # the open Baseus capture (reopened by the cancel)
        self.assertEqual([k for k, _ in self.notified if k == 'level'], [], 'only the named pen is metered')
        self.captures.of('pv60')[0].callback(SPEECH)
        self.assertEqual(len([k for k, _ in self.notified if k == 'level']), 1)
        self.assertEqual(len(self.captures.of('pv60')), 1, 'never a second capture on the same endpoint')
        control.command('disarm')
        wait_for(lambda: control.phase == 'disconnected')
        self.notified.clear()
        control.meter(5)
        wait_for(lambda: any(kind == 'meter' for kind, _ in self.notified))
        self.assertEqual([v for k, v in self.notified if k == 'meter'],
                         [{'ok': False, 'message': PV60_METER_NOTICE, 'source': 'pv60'}])
        self.assertEqual(len(self.captures.of('pv60')), 1, 'no capture of a silent endpoint')
        opened = len(self.captures.of('baseus'))
        control.on_hid(event(0x6a))  # a Baseus key: now that pen is the one pressed last
        control.meter_retry = 0
        control.meter(5)
        wait_for(lambda: len(self.captures.of('baseus')) == opened + 1)
        self.assertEqual(self.captures.of('baseus')[-1].callback, control._meter_audio, 'a capture for the meter alone')
        self.assertEqual([v for k, v in self.notified if k == 'meter'][-1], {'ok': True, 'message': '', 'source': 'baseus'})


class TraceAndLabelTests(Case):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.trace = PV60Trace(Path(folder.name) / 'pv60-trace.txt')

    def test_a_pv60_recording_is_traced_and_labelled_by_its_owner(self):
        control = self.controller(arm=False, device='baseus')
        control.pv60_trace = self.trace
        diagnostics = []

        class Diagnostics:
            def __getattr__(self, name):
                return lambda *args: diagnostics.append((name, args))
        control.diagnostics = Diagnostics()
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(control.message, '正在录音；再按一次语音键结束', 'the owner, not the preferred device')
        for _ in range(3):
            self.captures.of('pv60')[0].callback(SPEECH)
        session.press(False)
        session.press(True)
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        begin = next(args[0] for name, args in diagnostics if name == 'begin')
        self.assertEqual(begin['device'], 'pv60')
        text = self.trace.text()
        for want in ("standby ready: capture #3 '麦克风 (Ai Pointer)' for receiver " + PV60_USB,
                     'settle 0', 'voice key mode toggle',
                     'recording #%d: start (pv60, receiver pv60:5ca1ab1e, epoch 1' % recording,
                     'recording #%d: engine ready after' % recording,
                     'recording #%d: cutoff' % recording,
                     'recording #%d end: completed · pcm before DSP: 3 blocks, 0.15 s, RMS max' % recording):
            self.assertIn(want, text)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(control.message, '正在录音；松开长按或再次短按结束')


def refuse(control, matches):
    """Make the command queue refuse (as if full) the items `matches(item)` picks."""
    put = control.commands.put_nowait

    def put_nowait(item):
        if matches(item):
            raise queue.Full
        return put(item)
    control.commands.put_nowait = put_nowait


class BackpressureAndTimingTests(Case):
    """Review findings of 2026-10-26: decisions at the press, lost queue items, slow engine calls."""

    def test_a_press_made_while_busy_never_starts_once_the_controller_is_idle(self):
        gate, blocked = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        def notify(kind, value=None):
            self.notified.append((kind, value))
            if kind == 'state' and value['phase'] == 'processing' and not gate.is_set():
                blocked.set()
                gate.wait(2)  # the controller thread is held up right after the stop
        control = Controller(notify, self.backend, self.captures.factory)
        self.addCleanup(control.close)
        control.whisper_mode = 'off'
        control.receivers(True, None)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control.command('stop')
        self.assertTrue(blocked.wait(2))
        control.on_hid(event(0x74))  # a Baseus press while the last one is being recognised
        self.backend.incoming.put({'type': 'result', 'text': '好'})
        gate.set()  # the result is handled before the press comes up
        wait_for(lambda: 'processing' in self.refusals())
        time.sleep(0.2)
        self.assertEqual(control.phase, 'idle', 'refused, never started as the next recording')
        self.assertEqual(self.backend.calls.count('start'), 1)

    def test_a_pv60_stop_whose_queued_edge_was_lost_still_ends_the_recording(self):
        control = self.controller()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        refuse(control, lambda item: item[0] == 'pv60_button' and item[1][2] == 'stop')
        session.press(False)
        self.assertEqual(session.press(True), ('stop', recording))
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual([w[2] for w in session.offs(recording)], ['cutoff'])

    def test_a_full_queue_at_the_cutoff_still_sends_the_audio_captured_before_it(self):
        control = self.controller(pv60=False)
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        refused = []
        refuse(control, lambda item: item[0] == 'cutoff' and not refused and not refused.append(item))
        c1, c2 = bytes([1, 0]) * 800, bytes([2, 0]) * 800
        control._audio(c1)
        control.command('stop')
        control._audio(c2)  # before the cutoff point, still queued when the marker is refused
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(len(refused), 1)
        audio = [call for call in self.backend.calls if isinstance(call, tuple) or call == 'stop']
        self.assertEqual(audio, [('pcm', c1), ('pcm', c2), 'stop'])

    def test_quitting_switches_the_pv60_microphone_off_before_a_slow_engine_returns(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: self.backend.calls.count('start') == 1)  # the engine is still starting
        quitting = threading.Thread(target=control.close)
        quitting.start()
        wait_for(lambda: session.offs(recording))
        self.assertEqual(session.offs(recording)[0][2], 'quit')
        self.backend.gate.set()
        quitting.join(5)
        self.assertTrue(session.closed)

    def test_a_pv60_failure_with_the_queue_full_never_cancels_a_baseus_recording(self):
        control = self.controller()
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        refuse(control, lambda item: item[0] == 'side_events')
        self.session().fail()
        wait_for(lambda: control.pv60_state == 'retrying')
        self.assertFalse(control.overflow.is_set())
        self.assertEqual(control.phase, 'recording', 'the Baseus recording carries on')

    def test_a_pv60_key_from_an_earlier_connection_never_acts_on_a_later_one(self):
        control = self.controller()
        old = control.pv60_epoch
        control.receivers(True, None)  # unplugged...
        wait_for(lambda: control.hardware is None)
        control.receivers(True, dict(PV60_TARGET))  # ...plugged in again: a new connection
        wait_for(lambda: control.pv60_ready and control.pv60_epoch == old + 1)
        control.command('start_note', model='pv60', epoch=old)  # a bound key queued before that
        wait_for(lambda: 'pv60_not_ready' in self.refusals())
        time.sleep(0.2)
        self.assertEqual(control.phase, 'idle')
        control.command('start_note', model='pv60', epoch=old + 1)
        wait_for(lambda: control.phase == 'recording')

    def test_busy_elsewhere_counts_a_reservation_made_before_its_start_has_run(self):
        control = self.controller()
        self.assertFalse(control.busy_elsewhere('baseus', {'id': 'baseus:a', 'parent': None}))
        with control.owner_lock:  # a PV60 press reserved it; the controller has not started it yet
            control.owner = control._new_owner('pv60', control.pv60_target, control.pv60_epoch)
        self.assertEqual(control.phase, 'idle')
        self.assertTrue(control.busy_elsewhere('baseus', {'id': 'baseus:a', 'parent': None}))
        self.assertFalse(control.busy_elsewhere('pv60'), 'its own pen is not "elsewhere"')
        with control.owner_lock:
            control.owner = None

    def test_a_press_is_judged_before_its_notice_and_routing_run(self):
        hold = {'on': False}

        def notify(kind, value=None):
            self.notified.append((kind, value))
            if kind == 'key' and hold['on']:  # on the pressing thread, after the snapshot
                hold['on'] = False
                self.backend.incoming.put({'type': 'result', 'text': '好'})
                wait_for(lambda: control.phase == 'idle')  # the recognition ends meanwhile
        control = Controller(notify, self.backend, self.captures.factory)
        self.addCleanup(control.close)
        control.whisper_mode = 'off'
        control.receivers(True, None)
        control.command('arm')
        wait_for(lambda: control.phase == 'idle')
        control.command('start')
        wait_for(lambda: control.phase == 'recording')
        control.command('stop')
        wait_for(lambda: control.phase == 'processing')
        hold['on'] = True
        control.on_hid(event(0x74))  # pressed while recognising, handed over once idle
        wait_for(lambda: 'processing' in self.refusals())
        time.sleep(0.2)
        self.assertEqual(control.phase, 'idle')
        self.assertEqual(self.backend.calls.count('start'), 1)

    def test_a_key_from_a_receiver_nobody_could_tell_neither_starts_nor_ends(self):
        from bridge.controller import UNKNOWN_RECEIVER_NOTICE
        control = self.controller(pv60=False)
        target = {'id': 'baseus:a', 'parent': None}
        control.route_of = lambda event: None  # wired, but this path is not mapped (yet)
        control.on_hid(event(0x76))
        wait_for(lambda: 'unknown_receiver' in self.refusals())
        self.assertEqual([v['message'] for k, v in self.notified if k == 'refused'], [UNKNOWN_RECEIVER_NOTICE])
        time.sleep(0.2)
        self.assertEqual(control.phase, 'idle')
        control.on_hid(event(0))
        control.route_of = lambda event: target
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        control.route_of = lambda event: None
        control.on_hid(event(0x77))  # an unknown receiver's stop: maybe another pen's
        time.sleep(0.3)
        self.assertEqual(control.phase, 'recording')
        control.route_of = lambda event: target
        control.on_hid(event(0))
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing')

    def test_a_pv60_capture_error_with_the_queue_full_never_cancels_a_baseus_recording(self):
        control = self.controller()
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        refuse(control, lambda item: item[0] == 'side_events')
        self.captures.of('pv60')[0].error('PV60 的麦克风停止返回数据')
        wait_for(lambda: control.pv60_state == 'retrying')
        self.assertFalse(control.overflow.is_set())
        self.assertEqual(control.phase, 'recording')

    def test_audio_after_a_stop_is_not_queued_while_the_engine_still_starts(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        mic, session = self.captures.of('pv60')[0], self.session()
        verdict, recording = session.press(True)
        session.press(False)
        session.press(True)  # stopped while the engine starts
        stopped = control.owner['stop']
        before = control.commands.qsize()
        for n in range(20):
            mic.callback(SPEECH, stopped + 0.6 + n * 0.05)  # past the 0.55 s tail
        # 0.12: the first of them cuts and queues the one cutoff marker; none of the audio is queued.
        self.assertEqual(control.commands.qsize(), before + 1, 'a full queue would cancel the recording')

    def test_the_news_handled_before_a_command_never_raises_and_keeps_baseus_errors(self):
        # Before a command only the PV60's news is handled: a Baseus capture error may raise, and
        # the command already taken from the queue (a pause with its completion) would be lost.
        control = self.controller(pv60=False)
        control.close()  # its thread is gone: the lane is driven by hand here
        control.side_events.extend([('audio_error', ('坏了', 'baseus', 1)), ('pv60_failed', (99, '旧'))])
        control._drain_side_events(pv60_only=True)
        self.assertEqual(list(control.side_events), [('audio_error', ('坏了', 'baseus', 1))])
        control._drain_side_events()  # after the command: handled (that capture is gone)
        self.assertEqual(list(control.side_events), [])

    def test_a_cancel_racing_a_pv60_reservation_still_cuts_that_recording(self):
        # The HID thread has passed its abort check and is reserving (it holds owner_lock) when
        # the cancel sets abort: the cancel waits for the lock and then sees that recording.
        control = self.controller()
        session = self.session()
        control.owner_lock.acquire()
        cancelling = threading.Thread(target=control.command, args=('cancel',))
        cancelling.start()
        wait_for(lambda: control.abort.is_set())
        owner = control.owner = control._new_owner('pv60', control.pv60_target, control.pv60_epoch)
        with control.audio_lock:
            control._enable_recording('pv60')
        control.owner_lock.release()
        cancelling.join(2)
        self.assertFalse(control.accept_audio, 'no more of its audio is taken')
        self.assertFalse(control._pv60_active(owner['recording']), 'no resend for it either')
        self.assertEqual([w[2] for w in session.offs(owner['recording'])], ['cancel'])

    def test_buffers_are_cut_by_when_they_were_captured_not_when_they_came_in(self):
        control = self.controller()
        mic, session = self.captures.of('pv60')[0], self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'recording')
        session.press(False)
        session.press(True)
        stopped = control.owner['stop']
        # A burst handed over together (the capture thread was held up), before the cutoff runs:
        mic.callback(bytes([7, 0]) * 800, stopped + 0.50)  # captured inside the 0.55 s tail: kept
        mic.callback(bytes([8, 0]) * 800, stopped + 0.60)  # captured after it: dropped
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [bytes([7, 0]) * 800])

    def test_a_failing_pv60_drop_never_turns_into_a_global_failure(self):
        control = self.controller()
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')

        def broken(message):
            raise OSError('trace disk gone')
        control._pv60_drop = broken
        control._pv60_up = lambda epoch: broken('x')
        control._pv60_event('pv60_ready', control.pv60_epoch)
        wait_for(lambda: not control.pv60_ready)
        time.sleep(0.2)
        self.assertEqual(control.phase, 'recording', 'the Baseus recording carries on')

    def test_a_hardware_toggle_ends_only_its_own_recording(self):
        control = self.controller()
        verdict, recording = self.session().press(True)
        wait_for(lambda: control.phase == 'recording')
        control.command('toggle', model='baseus', receiver={'id': 'baseus:other', 'parent': None})
        time.sleep(0.3)
        self.assertEqual(control.phase, 'recording')
        control.command('toggle')  # the UI's own toggle ends whatever records
        wait_for(lambda: control.phase == 'processing')


class SessionMicrophoneTests(unittest.TestCase):
    """The real worker with a fake transport and a fake clock: resends, cancellation, OFF."""

    def setUp(self):
        for name, value in (('WARMUP_SECONDS', 0.0), ('OPEN_DELAY_SECONDS', 0), ('ACK_SECONDS', 0.3)):
            item = patch.object(pv60, name, value)
            item.start()
            self.addCleanup(item.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.trace = PV60Trace(Path(folder.name) / 'pv60-trace.txt')
        self.clock = FakeClock()
        self.answers = queue.Queue()
        self.active = set()
        self.errors = []

    def session(self, fake=None, **kwargs):
        self.fake = fake or FakeHid()
        session = pv60.PV60Session(lambda down, at: self.answers.get_nowait() if down else ('ignore', None),
                                   self.errors.append, lambda: (DEVICE, self.fake), trace=self.trace,
                                   clock=self.clock, active=lambda recording: recording in self.active, **kwargs)
        self.addCleanup(closed, session)
        session.start()
        return session

    def ons(self):
        return [w for w in list(self.fake.writes) if w == pv60.MIC_ON]

    def switches(self):
        """The microphone writes only (ON / OFF), without the keepalive pings."""
        return [w for w in list(self.fake.writes) if w in (pv60.MIC_ON, pv60.MIC_OFF)]

    def wait_writes(self, count):
        wait_for(lambda: len(self.fake.writes) >= count)

    def press(self, answer):
        self.answers.put(answer)
        self.fake.incoming.put(DOWN)
        self.fake.incoming.put(UP)

    def test_the_handshake_ends_with_the_microphone_off_and_the_pings_never_switch_it_on(self):
        session = self.session()
        self.assertEqual(self.fake.writes[-1], pv60.MIC_OFF, 'start clean')
        self.assertNotIn(pv60.MIC_ON, self.fake.writes)
        for _ in range(5):
            self.clock.advance(pv60.KEEPALIVE_SECONDS)
            time.sleep(0.03)
        self.assertGreaterEqual(self.fake.writes.count(pv60.SESSION_PING), 4)
        self.assertNotIn(pv60.MIC_ON, self.fake.writes)
        self.assertNotIn(pv60.MIC_REFRESH, self.fake.writes)
        self.assertTrue(session.status()['ready'])

    def test_a_start_switches_it_on_at_once_and_resends_until_a_stop(self):
        session = self.session()
        self.active.add(7)
        self.press(('start', 7))
        wait_for(lambda: len(self.ons()) == 1)
        self.clock.advance(0.06)  # 0.12: the first resends come 50 ms apart
        wait_for(lambda: len(self.ons()) == 2)
        self.press(('stop', 7))  # the next press: its remaining resends are cancelled
        wait_for(lambda: 'ON resend #7 +5000 ms cancelled (stop key)' in self.trace.text())
        self.clock.advance(6.0)
        time.sleep(0.1)
        self.assertEqual(len(self.ons()), 2)
        text = self.trace.text()
        self.assertIn('voice key down → start #7 (epoch 0)', text)
        self.assertIn('ON written #7 (key,', text)
        self.assertIn('ON resend #7 +50 ms', text)
        self.assertIn('ON resend #7 +100 ms cancelled (stop key)', text)
        self.assertTrue(session.status()['ready'])

    def test_no_on_ever_lands_after_its_off(self):
        session = self.session()
        self.active.add(3)
        self.press(('start', 3))
        wait_for(lambda: len(self.ons()) == 1)
        session.mic_off(3, 'cutoff')
        wait_for(lambda: self.fake.writes[-1] == pv60.MIC_OFF)
        self.clock.advance(1.0)
        time.sleep(0.1)
        writes = list(self.fake.writes)
        last_off = len(writes) - 1 - writes[::-1].index(pv60.MIC_OFF)
        self.assertGreater(last_off, writes.index(pv60.MIC_ON))
        self.assertNotIn(pv60.MIC_ON, writes[last_off:], 'no resend after the OFF')
        text = self.trace.text()
        self.assertIn('OFF requested #3 (cutoff)', text)
        self.assertIn('OFF written #3 (cutoff,', text)
        self.assertIn('ON resend #3 +300 ms cancelled (OFF)', text)

    def test_a_start_cancelled_before_its_on_writes_no_on(self):
        # Cancelled between the arbitration and the write (its OFF may already be out): an ON
        # now would leave the pen microphone on with nothing to switch it off.
        self.session()
        self.press(('start', 5))  # 5 is not active
        wait_for(lambda: 'ON #5 not written: the recording already ended' in self.trace.text())
        self.clock.advance(6.0)
        time.sleep(0.1)
        self.assertEqual(self.ons(), [])

    def test_resends_go_on_until_the_pen_is_heard(self):
        session = self.session()
        self.active.add(6)
        self.press(('start', 6))
        wait_for(lambda: len(self.ons()) == 1)
        self.clock.advance(0.06)
        wait_for(lambda: len(self.ons()) == 2)
        self.clock.advance(0.05)
        wait_for(lambda: len(self.ons()) == 3)
        session.audio_heard(6, 1200)
        wait_for(lambda: 'ON resend #6 +5000 ms cancelled (audio heard)' in self.trace.text())
        self.assertIn('ON resend #6 +150 ms cancelled (audio heard)', self.trace.text())
        self.clock.advance(6.0)
        time.sleep(0.1)
        self.assertEqual(len(self.ons()), 3)
        self.assertIn('audio heard #6: peak 1200, ', self.trace.text())

    def test_an_on_after_its_off_is_never_written_even_if_still_active(self):
        # The session keeps it on its own: recordings only grow, an OFF ends it for good.
        session = self.session()
        self.active.add(9)  # the caller still says active
        self.press(('start', 9))
        wait_for(lambda: len(self.ons()) == 1)
        session.mic_off(9, 'cutoff')
        session.mic_on(9)  # late
        wait_for(lambda: 'ON #9 not written: it was switched off' in self.trace.text())
        self.clock.advance(6.0)
        time.sleep(0.1)
        writes = list(self.fake.writes)
        self.assertEqual(len(self.ons()), 1)
        last_off = len(writes) - 1 - writes[::-1].index(pv60.MIC_OFF)
        self.assertNotIn(pv60.MIC_ON, writes[last_off:])

    def test_an_off_for_whatever_is_on_also_ends_that_recording_for_good(self):
        session = self.session()
        self.active.add(13)
        self.press(('start', 13))
        wait_for(lambda: len(self.ons()) == 1)
        session.mic_off(None, 'test')
        session.mic_on(13)  # late, still "active"
        wait_for(lambda: 'ON #13 not written: it was switched off' in self.trace.text())
        self.assertEqual(len(self.ons()), 1)

    def test_once_a_close_is_asked_for_nothing_more_is_switched_on(self):
        session = self.session()
        self.active.add(10)
        self.press(('start', 10))
        wait_for(lambda: len(self.ons()) == 1)
        session.closing.set()  # close() asked (it would also wait for the handle)
        self.clock.advance(6.0)  # every resend is due
        wait_for(lambda: session.stopped.is_set())
        self.assertEqual(len(self.ons()), 1)
        self.assertEqual(self.fake.writes[-1], pv60.MIC_OFF, 'the last write is the OFF')

    def test_a_pen_heard_before_its_on_was_written_gets_no_resends(self):
        session = self.session()
        self.active.add(11)
        session.audio_heard(11, 500)  # queued before the press is served
        self.press(('start', 11))
        wait_for(lambda: len(self.ons()) == 1)
        self.clock.advance(6.0)
        time.sleep(0.1)
        self.assertEqual(len(self.ons()), 1)
        self.assertIn('audio heard #11: peak 500, before its ON was written', self.trace.text())

    def test_a_stop_key_schedules_only_a_backstop_off_after_the_controllers_cut(self):
        # 0.12 (B11 / the tail): the OFF comes from the controller once its tail was cut. The HID
        # thread's own OFF after a stop key is a backstop at +1.5 s (it used to switch the pen off
        # at +150 ms, losing the audio still on its way).
        session = self.session(off_backstop=1.5)
        self.active.add(12)
        self.press(('start', 12))
        wait_for(lambda: len(self.ons()) == 1)
        self.press(('stop', 12))
        wait_for(lambda: 'voice key down → stop #12' in self.trace.text())
        self.clock.advance(0.6)
        time.sleep(0.1)
        writes = list(self.fake.writes)
        self.assertEqual(writes[writes.index(pv60.MIC_ON):].count(pv60.MIC_OFF), 0, 'not at the old +150 ms')
        session.mic_off(12, 'cutoff')  # the controller's, right after its cut
        wait_for(lambda: 'OFF written #12 (cutoff,' in self.trace.text())
        self.clock.advance(1.0)
        wait_for(lambda: 'OFF #12 (backstop: stop key + 1500 ms): already off' in self.trace.text())
        writes = list(self.fake.writes)
        self.assertEqual(writes[writes.index(pv60.MIC_ON):].count(pv60.MIC_OFF), 1)
        self.assertNotIn('by the backstop', self.trace.text())

    def test_a_backstop_off_fires_when_the_controller_never_asks(self):
        session = self.session(off_backstop=1.5)
        self.active.add(14)
        self.press(('start', 14))
        wait_for(lambda: len(self.ons()) == 1)
        self.press(('stop', 14))
        wait_for(lambda: 'voice key down → stop #14' in self.trace.text())
        self.clock.advance(1.51)
        wait_for(lambda: 'OFF written #14 (backstop: stop key + 1500 ms' in self.trace.text())
        self.assertIn('OFF #14 by the backstop: no OFF was asked for by then - a hard close', self.trace.text())
        self.assertEqual(self.switches()[-1], pv60.MIC_OFF)
        self.assertTrue(session.status()['ready'])

    def test_a_late_backstop_off_never_silences_a_newer_recording(self):
        # The stop of #1, its OFF from the controller at the cut, then #2 starts 1 s after that key:
        # #1's backstop at +1.5 s finds it off and leaves #2's microphone on.
        session = self.session(off_backstop=1.5)
        self.active.update({1, 2})
        self.press(('start', 1))
        wait_for(lambda: len(self.ons()) == 1)
        self.press(('stop', 1))
        wait_for(lambda: 'voice key down → stop #1' in self.trace.text())
        self.clock.advance(0.6)
        session.mic_off(1, 'cutoff')
        wait_for(lambda: 'OFF written #1 (cutoff,' in self.trace.text())
        self.clock.advance(0.4)
        self.press(('start', 2))
        wait_for(lambda: len(self.ons()) == 2)
        session.audio_heard(2, 900)  # no resends of #2 in the way
        self.clock.advance(0.6)  # #1's backstop is due
        wait_for(lambda: 'OFF #1 (backstop: stop key + 1500 ms): already off' in self.trace.text())
        self.assertEqual(self.switches()[-1], pv60.MIC_ON, '#2 stays on')

    def test_a_lost_cut_off_and_a_newer_recording_still_beat_the_backstop(self):
        # The controller never asked for #1's OFF (its request was lost) and #2 started: #1's
        # backstop is skipped - it would switch #2's microphone off - and #1 never comes back on.
        session = self.session(off_backstop=1.5)
        self.active.update({1, 2})
        self.press(('start', 1))
        wait_for(lambda: len(self.ons()) == 1)
        self.press(('stop', 1))
        wait_for(lambda: 'voice key down → stop #1' in self.trace.text())
        self.clock.advance(1.0)
        self.press(('start', 2))
        wait_for(lambda: len(self.ons()) == 2)
        session.audio_heard(2, 900)
        self.clock.advance(0.6)
        wait_for(lambda: 'OFF #1 skipped: #2 switched the microphone on since' in self.trace.text())
        self.assertEqual(self.switches()[-1], pv60.MIC_ON)
        session.mic_refresh(1, 'late')
        wait_for(lambda: 'ON refresh #1 not written: it was switched off' in self.trace.text())

    def test_a_refresh_switches_it_on_once_and_never_after_its_off(self):
        session = self.session()
        self.active.add(15)
        self.press(('start', 15))
        wait_for(lambda: len(self.ons()) == 1)
        session.audio_heard(15, 800)
        wait_for(lambda: 'audio heard #15' in self.trace.text())
        session.mic_refresh(15, 'refresh 1/3 after 1500 ms of digital zero')
        wait_for(lambda: len(self.ons()) == 2)
        self.assertIn('ON refresh #15 (refresh 1/3 after 1500 ms of digital zero,', self.trace.text())
        self.clock.advance(6.0)
        time.sleep(0.1)
        self.assertEqual(len(self.ons()), 2, 'a refresh schedules no resends')
        session.mic_off(15, 'cutoff')
        session.mic_refresh(15, 'late')
        wait_for(lambda: 'ON refresh #15 not written: it was switched off' in self.trace.text())
        self.assertEqual(self.switches()[-1], pv60.MIC_OFF, 'no ON after its OFF')

    def test_a_pen_that_wakes_slowly_gets_every_resend(self):
        self.session()
        self.active.add(8)
        self.press(('start', 8))
        wait_for(lambda: len(self.ons()) == 1)
        for step in range(1, len(pv60.MIC_RESEND) + 1):
            self.clock.advance(pv60.MIC_RESEND[step - 1] - (pv60.MIC_RESEND[step - 2] if step > 1 else 0) + 0.01)
            wait_for(lambda: len(self.ons()) == step + 1)
        self.assertGreaterEqual(pv60.MIC_RESEND[-1], 3.0, 'a slow radio wake-up is still covered')

    def test_resends_stop_once_the_recording_is_no_longer_active(self):
        self.session()
        self.active.add(4)
        self.press(('start', 4))
        wait_for(lambda: len(self.ons()) == 1)
        self.active.discard(4)  # ended on the controller side
        self.clock.advance(1.0)
        wait_for(lambda: 'ON resend #4 +600 ms cancelled (recording ended)' in self.trace.text())
        self.assertEqual(len(self.ons()), 1)

    def test_an_older_recordings_off_never_silences_a_newer_one(self):
        session = self.session()
        self.active.update({1, 2})
        self.press(('start', 1))
        wait_for(lambda: len(self.ons()) == 1)
        session.mic_off(1, 'cutoff')
        self.press(('start', 2))  # the queued OFF of #1 goes before #2's ON
        wait_for(lambda: len(self.ons()) == 2)
        session.mic_off(1, 'ended')  # late and stale
        wait_for(lambda: 'OFF #1 (ended): already off' in self.trace.text())
        writes = list(self.fake.writes)
        self.assertEqual(writes[-1], pv60.MIC_ON)
        self.assertEqual(writes.count(pv60.MIC_OFF), 2, 'the handshake OFF and #1 OFF')

    def test_a_reply_to_the_off_is_traced_with_it(self):
        session = self.session()
        session.mic_off(None, 'test')
        wait_for(lambda: 'OFF written #- (test' in self.trace.text())
        self.fake.incoming.put(bytes.fromhex('060000000008041000'))
        wait_for(lambda: 'audio switch reply 10 00 · reply to OFF #-' in self.trace.text())

    def test_close_writes_one_off_then_releases_the_handle(self):
        session = self.session()
        writes = len(self.fake.writes)
        session.close('pause')
        self.assertEqual(self.fake.writes[writes:], [pv60.MIC_OFF])
        self.assertTrue(self.fake.closed and session.stopped.is_set())
        self.assertIn('OFF written #- (close: pause', self.trace.text())

    def test_closing_mid_handshake_still_switches_the_microphone_off(self):
        # An earlier program may have left the pen microphone on.
        self.fake = FakeHid(acknowledge=False)
        with patch.object(pv60, 'ACK_SECONDS', 5):
            session = pv60.PV60Session(lambda down, at: ('ignore', None), self.errors.append,
                                       lambda: (DEVICE, self.fake), trace=self.trace, clock=self.clock)
            self.addCleanup(closed, session)  # its last trace flush follows close(): join before the folder goes
            session.begin()
            wait_for(lambda: self.fake.writes)  # the handshake is out; its ACK never comes
            session.close('pause')
        self.assertEqual(self.fake.writes[-1], pv60.MIC_OFF)
        self.assertTrue(self.fake.closed and session.stopped.is_set())
        self.assertEqual(self.errors, [], 'a close is no failure')

    def test_a_slow_trace_flush_never_holds_up_close(self):
        session = self.session()
        gate, flush = threading.Event(), self.trace.flush
        self.addCleanup(gate.set)

        def slow(force=False):
            if force:
                gate.wait(5)  # the disk hangs
            return flush(force)
        self.trace.flush = slow
        began = time.monotonic()
        session.close('pause', timeout=1)
        self.assertLess(time.monotonic() - began, 0.9)
        self.assertTrue(self.fake.closed and session.stopped.is_set())

    def test_a_worker_that_does_not_exit_keeps_the_session(self):
        release = threading.Event()

        class Stuck(FakeHid):
            def read(self, size, timeout_ms):
                if self.hang:
                    release.wait(5)
                return super().read(size, timeout_ms)
        fake = Stuck()
        fake.hang = False
        session = self.session(fake)
        fake.hang = True
        time.sleep(0.05)
        with self.assertRaisesRegex(RuntimeError, '请勿启动第二个会话'):
            session.close('pause', timeout=0.1)
        self.assertFalse(session.stopped.is_set())
        release.set()
        fake.hang = False
        session.close()
        self.assertTrue(session.stopped.is_set())

    def test_a_failed_microphone_write_ends_the_session_once(self):
        session = self.session()
        self.active.add(9)
        self.fake.fail_write = True
        self.press(('start', 9))
        wait_for(lambda: session.stopped.is_set())
        self.assertEqual(self.errors, [pv60.WRITE_FAILED])


class AsyncBeginTests(unittest.TestCase):
    def test_begin_returns_at_once_and_ready_comes_later(self):
        gate, ready, errors = threading.Event(), threading.Event(), []
        fake = FakeHid()

        def transport():
            gate.wait(2)  # a slow open: the caller never waits for it
            return DEVICE, fake
        with patch.object(pv60, 'WARMUP_SECONDS', 0.0), patch.object(pv60, 'OPEN_DELAY_SECONDS', 0):
            session = pv60.PV60Session(lambda down, at: ('ignore', None), errors.append, transport,
                                       on_ready=ready.set)
            self.addCleanup(closed, session)
            began = time.monotonic()
            session.begin()
            self.assertLess(time.monotonic() - began, 0.1)
            self.assertFalse(ready.is_set())
            gate.set()
            self.assertTrue(ready.wait(2))
        self.assertTrue(session.status()['ready'])
        self.assertEqual(errors, [])

    def test_a_failed_start_is_reported_through_on_error(self):
        errors = []

        def transport():
            raise OSError('busy')
        with patch.object(pv60, 'conflicting_programs', return_value=[]):
            session = pv60.PV60Session(lambda down, at: ('ignore', None), errors.append, transport)
            session.begin()
            wait_for(lambda: errors)
        self.assertEqual(errors, [pv60.OPEN_FAILED])
        self.assertTrue(session.stopped.wait(1))
        self.assertFalse(session.status()['ready'])


class QuietHid(FakeHid):
    """As measured on 2026-10-25: the receiver acknowledges the handshake, then no ping gets a
    reply while the pen is not linked."""

    def write(self, report):
        if report == pv60.SESSION_PING and len(self.writes) > 1:
            if self.closed or self.fail_write:
                raise OSError('fake disconnected')
            self.writes.append(report)
            return len(report)
        return super().write(report)


class KeepaliveStatusTests(unittest.TestCase):
    def setUp(self):
        for name, value in (('WARMUP_SECONDS', 0.0), ('OPEN_DELAY_SECONDS', 0), ('ACK_SECONDS', 0.3),
                            ('KEEPALIVE_SECONDS', 0.02)):
            item = patch.object(pv60, name, value)
            item.start()
            self.addCleanup(item.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.trace = PV60Trace(Path(folder.name) / 'pv60-trace.txt')

    def session(self, fake):
        errors = []
        session = pv60.PV60Session(lambda down, at: ('ignore', None), errors.append, lambda: (DEVICE, fake),
                                   trace=self.trace)
        self.addCleanup(closed, session)
        session.start()
        return session, errors

    def test_replies_are_parsed_by_category_and_command(self):
        self.assertEqual(pv60.keepalive_reply(bytes.fromhex('0188600000031811')), ('88 60', 0x11))
        self.assertEqual(pv60.keepalive_reply(bytes.fromhex('000100000000031801')), ('00 00', 0x01))
        self.assertIsNone(pv60.keepalive_reply(bytes.fromhex('0688600000031811')), 'another category')
        self.assertIsNone(pv60.keepalive_reply(bytes.fromhex('0188600000030a11')), 'another command')
        self.assertEqual(pv60.audio_reply(bytes.fromhex('060000000008041001')), b'\x10\x01')
        self.assertIsNone(pv60.audio_reply(bytes.fromhex('0600000000080410')), 'too short')
        self.assertEqual(pv60.pen_activity(bytes.fromhex('0188600000031811')), 'reply')
        self.assertIsNone(pv60.pen_activity(bytes.fromhex('0100000000031801')), '00 00 / 01 proves no pen')
        self.assertEqual(pv60.pen_activity(DOWN), 'key')
        self.assertEqual(pv60.pen_activity(bytes.fromhex('0b0000007b770d')), 'voltage')
        self.assertEqual(pv60.pen_activity(bytes.fromhex('0b8860000b018860')), 'pickup')
        self.assertIsNone(pv60.pen_activity(bytes.fromhex('0b0000007c01')), 'a status beat is not known to be the pen')

    def test_the_receiver_and_the_pen_are_reported_apart(self):
        fake = FakeHid()
        session, errors = self.session(fake)
        wait_for(lambda: session.status()['reply'] == '00 00 / 01')
        status = session.status()
        self.assertTrue(status['ready'])
        self.assertIsNotNone(status['reply_at'])
        self.assertIsNone(status['pen_at'], 'the receiver answering says nothing about the pen')
        fake.incoming.put(bytes.fromhex('0188600000031811'))
        wait_for(lambda: session.status()['pen_what'] == 'reply')
        self.assertEqual(session.status()['reply'], '88 60 / 11')
        fake.incoming.put(bytes.fromhex('0b0000007b770d'))
        wait_for(lambda: session.status()['battery_mv'] == 3447)
        self.assertEqual(session.status()['pen_what'], 'voltage')
        text = self.trace.text()
        self.assertIn('keepalive reply id=00 00 status=01 (first)', text)
        self.assertIn('keepalive reply id=88 60 status=11 (was 00 00 / 01)', text)
        session.close('pause')
        self.assertRegex(self.trace.text(), r'last reply [0-9a-f]{2} [0-9a-f]{2} / [0-9a-f]{2}, reply max interval \d+ ms')
        self.assertEqual(errors, [])

    def test_a_linked_pen_and_its_receiver_both_answering_is_not_a_change_each_ping(self):
        # Measured 2026-10-26: while the pen is linked every ping gets two answers, the receiver's
        # (00 00 / 01) and the pen's (a0 bd / 11). The shown reply stays the pen's; the trace says
        # when it came and went, not twice a ping (which filled the 2000-line trace in minutes).
        class LinkedHid(FakeHid):
            linked = True

            def write(self, report):
                written = super().write(report)
                if report == pv60.SESSION_PING and self.linked:
                    self.incoming.put(bytes.fromhex('01a0bd0000031811'))
                return written
        fake = LinkedHid()
        with patch.object(pv60, 'PEN_REPLY_FRESH', 0.15):
            session, errors = self.session(fake)
            wait_for(lambda: fake.writes.count(pv60.SESSION_PING) >= 30)
            self.assertEqual(session.status()['reply'], 'a0 bd / 11')
            text = self.trace.text()
            self.assertEqual(text.count('keepalive reply id=a0 bd status=11'), 1, text[-2000:])
            fake.linked = False  # the pen goes to sleep: only the receiver answers
            wait_for(lambda: session.status()['reply'] == '00 00 / 01')
            self.assertEqual(self.trace.text().count('keepalive reply id=00 00 status=01 (was a0 bd / 11)'), 1)
        self.assertEqual(errors, [])

    def test_no_reply_to_the_pings_is_no_failure_and_no_new_handshake(self):
        fake = QuietHid()
        session, errors = self.session(fake)
        wait_for(lambda: fake.writes.count(pv60.SESSION_PING) >= 25)
        status = session.status()
        self.assertTrue(status['ready'] and session.thread.is_alive())
        self.assertIsNone(status['pen_at'])
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for w in fake.writes if w[:9] == pv60.dynamic_report(0)[:9]), 1, 'one handshake')
        self.assertIn('no replies', self.trace.text())


class CoreStandbyTests(unittest.TestCase):
    def setUp(self):
        FakeSession.instances = []
        FakeSession.auto_ready = True
        patcher = patch('bridge.pv60.PV60Session', FakeSession)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.events, self.backend, self.captures = [], FakeBackend(), Captures()

    def core(self):
        core = make_core(self.base, self.backend, events=self.events, capture=self.captures.factory,
                         device_tree=FakeTree(PV60_PARENTS))
        self.addCleanup(core.close)
        return core

    def test_both_receivers_plugged_in_both_pens_record_with_no_setting_changed(self):
        core = self.core()
        self.assertEqual((core.preference, core.selected, core.mode), ('auto', 'baseus', 'toggle'))
        core._devices_changed(found(A_HID) + [{'path': PV60_HID.upper(), 'kind': 2, 'page': 0xFF00, 'usage': 1}])
        control = core.controller
        self.assertTrue(control.receivers_known and control.baseus_present)
        pv60_id = core.instances.first_present('pv60')
        self.assertEqual(control.pv60_receiver, {'id': pv60_id, 'parent': PV60_USB})
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        session = FakeSession.instances[-1]
        self.assertEqual(self.captures.of('baseus')[0].target['parent'], A_USB)
        core.on_hid(report(A_HID, 0x76))
        wait_for(lambda: control.phase == 'recording')
        core.on_hid(report(A_HID, 0x77))
        wait_for(lambda: control.phase == 'processing')
        self.backend.incoming.put({'type': 'result', 'text': 'BS-OH085'})
        wait_for(lambda: control.phase == 'idle')
        session.press(True)
        wait_for(lambda: control.phase == 'recording')
        listed = {item['id']: item for item in core.snapshot()['instances']}
        self.assertTrue(listed[pv60_id]['active'], 'the PV60 is the pen recording now')
        session.press(False)
        session.press(True)
        wait_for(lambda: control.phase == 'processing')
        self.backend.incoming.put({'type': 'result', 'text': 'PV60'})
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual([v['text'] for k, v in self.events if k == 'result'], ['BS-OH085', 'PV60'])
        core._tick_pv60({})
        devices = [v for k, v in self.events if k == 'devices'][-1]
        standby = next(d for d in devices['devices'] if d['id'] == 'pv60')['standby']
        self.assertEqual((standby['state'], devices['preference']), ('ready', 'auto'))
        self.assertEqual(core.snapshot()['preference'], 'auto')

    def test_a_pv60_voltage_is_an_estimate_on_its_receiver(self):
        core = self.core()
        core._devices_changed([{'path': PV60_HID.upper(), 'kind': 2, 'page': 0xFF00, 'usage': 1}])
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        pv60_id = core.instances.first_present('pv60')
        listed = {item['id']: item for item in core.snapshot()['instances']}
        self.assertIsNone(listed[pv60_id]['battery'], 'unknown until a voltage event')
        FakeSession.instances[-1].battery = (3650, 1234.5)
        core._tick_pv60({})
        listed = {item['id']: item for item in core.snapshot()['instances']}
        self.assertEqual(listed[pv60_id]['battery'], {'percent': 50, 'reported_at': 1234.5, 'estimate': True})
        self.assertNotIn('battery_alert', [kind for kind, _ in self.events])
        self.assertEqual(core.selected, 'pv60', 'automatic: the only pen plugged in is the one described')

    def test_choosing_a_model_is_only_a_preference_now(self):
        core = self.core()
        core._devices_changed(found(A_HID) + [{'path': PV60_HID.upper(), 'kind': 2, 'page': 0xFF00, 'usage': 1}])
        self.assertEqual(core.select_device('pv60')['preference'], 'pv60')
        control = core.controller
        control.command('arm')
        wait_for(lambda: control.pv60_ready)
        core.on_hid(report(A_HID, 0x7a))  # ⑦ on the Baseus pen still takes a note
        core.on_hid(report(A_HID, 0))
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(control.session_destination, 'notes')
        self.assertEqual(control.owner['model'], 'baseus')
        control.command('cancel')
        wait_for(lambda: control.phase == 'idle')
        control.command('disarm')
        wait_for(lambda: control.phase == 'disconnected')
        self.assertEqual(core.select_device('auto')['preference'], 'auto')
        # 0.12: an old 'hold' choice never ends a PV60 recording at its up edge (the core reads it
        # as 'toggle'; the controller ignores the up edge whatever it is handed).
        self.assertNotIn('error', core.select_device('auto', 'hold'))


if __name__ == '__main__':
    unittest.main()
