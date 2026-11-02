"""0.12 recording path (WP1, build/audit-0.12/CONTRACT.md): per-pen tails cut once the capture passes
them (B11), the PV60's OFF after the cut, finish during the tail, a PV60 lost during the tail, the PV60
microphone state (frozen at the stop key), bounded silent refreshes (B02), structured refusals and the
Baseus latch (B03, B04, B06, B07, B08), session-level engine errors (B01), a lost PV60 ready (B05), a
re-enumerating receiver (B09), a pause while a failed engine is released and the latency breakdown
(live partials only). Fakes only: no HID device, microphone or input injection."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import controller as ctl
from bridge import pv60
from bridge.backend import CANCELLED, BackendBusy
from bridge.controller import (BUSY_NOTICE, MIC_OFF_NOTICE, PV60_REENUMERATING, PV60_SLOW_MIC, Controller,
                               refusal_message)
from bridge.pv60_trace import PV60Trace

try:
    from .test_bridge import FakeBackend, event, wait_for
    from .test_pv60_standby import PV60_TARGET, SPEECH, Case, FakeClock, FakeHid, FakeSession
except ImportError:
    from test_bridge import FakeBackend, event, wait_for
    from test_pv60_standby import PV60_TARGET, SPEECH, Case, FakeClock, FakeHid, FakeSession

ZERO = bytes(1600)                      # 50 ms of digital zero: the PV60 microphone is off
FLOOR = b'\x01\x00\xff\xff' * 400       # 50 ms at ±1: still digital silence
PV60_PEN = {'model': 'pv60', 'receiver': PV60_TARGET['id']}
BASEUS_PEN = {'model': 'baseus', 'receiver': None}
RealSession = pv60.PV60Session  # Case patches it with FakeSession


def pcm(n):
    return bytes([n, 0]) * 800  # 50 ms, distinguishable, quiet


def queued(control, action):
    """Whether a command is waiting in the controller's queue (its thread is busy elsewhere)."""
    with control.commands.mutex:
        return any(item[0] == action for item in control.commands.queue)


class Base(Case):
    def traced(self, control):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        control.pv60_trace = PV60Trace(Path(folder.name) / 'pv60-trace.txt')
        return control.pv60_trace

    def of(self, kind):
        return [value for k, value in self.notified if k == kind]

    def states(self):
        return self.of('state')

    def refused(self):
        return self.of('refused')

    def mic(self):
        return self.captures.of('pv60')[-1]

    def start_pv60(self, control):
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        wait_for(lambda: control.phase == 'recording')
        session.press(False)
        return session, recording

    def stop_pv60(self, control, session, recording):
        self.assertEqual(session.press(True), ('stop', recording))
        session.press(False)
        return control.owner['stop']


class TailTests(Base):
    def test_the_tails_and_backstops_are_per_pen(self):
        self.assertEqual(ctl.TAILS, {'baseus': 0.15, 'pv60': 0.55})
        self.assertEqual((ctl.CUT_STALL, ctl.PV60_OFF_BACKSTOP), (0.4, 1.8))
        self.assertEqual((ctl.PV60_TAIL_QUIET, ctl.PV60_TAIL_MAX), (0.2, 1.2))
        self.assertGreater(ctl.PV60_OFF_BACKSTOP, ctl.PV60_TAIL_MAX + ctl.CUT_STALL)
        self.assertEqual(pv60.MIC_RESEND, (0.05, 0.10, 0.15, 0.20, 0.30, 0.45, 0.6, 0.8, 1.0, 1.5, 2, 3, 4, 5))
        self.controller()
        self.assertEqual(self.session().off_backstop, 1.8, 'the HID thread switches off by itself only as a backstop')

    def test_b11_a_baseus_buffer_straddling_the_cut_point_is_kept_when_it_is_handed_over_late(self):
        # 0.11.11 cut at stop + 150 ms by the clock and dropped a buffer that began before that point
        # but was handed over after it (into the pre-roll). Now the capture passing the cut point cuts.
        control = self.controller(pv60=False)
        mic = self.captures.of('baseus')[0]
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        mic.callback(SPEECH)
        control.on_hid(event(0x77))
        wait_for(lambda: control.stop_at is not None)
        stopped = control.owner['stop']
        time.sleep(0.25)  # well past stop + 150 ms
        self.assertEqual(control.phase, 'recording', 'the tail is not cut by the clock')
        mic.callback(SPEECH, stopped + 0.12)  # loud across the cut: Baseus still never extends
        mic.callback(pcm(3), stopped + 0.17)  # the first one past the cut point: cuts, not taken
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [SPEECH, SPEECH])
        self.assertEqual(control.owner['cut'][0], 'drain')

    def test_the_pv60_tail_is_cut_once_by_the_first_buffer_past_it_and_its_off_follows_the_cut(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        mic.callback(SPEECH)
        stopped = self.stop_pv60(control, session, recording)
        time.sleep(0.25)
        self.assertEqual(session.offs(recording), [], 'not switched off at the stop key (+150 ms in 0.11.11)')
        tail = [s for s in self.states() if s.get('tail')]
        self.assertTrue(tail and tail[-1]['phase'] == 'recording' and tail[-1]['owner'] == PV60_PEN)
        mic.callback(pcm(4), stopped + 0.30)
        mic.callback(pcm(5), stopped + 0.52)  # straddles stop + 550 ms: kept whole
        self.assertEqual(session.offs(recording), [])
        mic.callback(pcm(6), stopped + 0.58)  # past it: the cut, and the OFF right after it
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        cut = control.owner['cut']
        mic.callback(SPEECH, stopped + 0.62)  # quiet at the cut: later speech cannot reopen it
        self.assertEqual(control.owner['cut'], cut)
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [SPEECH, pcm(4), pcm(5)])
        self.complete(control)
        self.assertEqual(len(session.offs(recording)), 1)
        text = trace.text()
        self.assertIn('recording #%d: cutoff (drain)' % recording, text)
        line = next(l for l in text.splitlines() if 'tail #%d:' % recording in l)
        self.assertIn('cut drain +', line)
        self.assertIn('2 buffers dropped after the cut (1 loud)', line)
        self.assertNotIn('extended', line)
        self.assertIn('last loud', line)
        self.assertIn(' · activity █', line)

    def test_a_stalled_capture_is_cut_at_the_backstop(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        stopped = self.stop_pv60(control, session, recording)
        wait_for(lambda: control.phase == 'processing', timeout=3)  # no buffer ever passes the cut point
        why, at = control.owner['cut']
        self.assertEqual(why, 'stalled')
        self.assertGreaterEqual(at - stopped, 0.55 + 0.4 - 0.02)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(self.sent(), [SPEECH])
        self.assertIn('recording #%d: cutoff (stalled)' % recording, trace.text())

    def test_the_owners_next_press_during_the_tail_finishes_it_at_once(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        mic.callback(pcm(1))
        stopped = self.stop_pv60(control, session, recording)
        mic.callback(pcm(2), stopped + 0.1)
        time.sleep(0.12)  # the finish press comes after that buffer was captured
        self.assertEqual(session.press(True), ('finish', recording))  # not 'please wait' any more
        session.press(False)
        wait_for(lambda: control.phase == 'processing', timeout=0.5)
        self.assertLess(time.monotonic() - stopped, 0.55, 'ended before its tail would have run out')
        mic.callback(pcm(3), stopped + 0.2)  # after the cut: not taken
        self.assertEqual(control.owner['cut'][0], 'finish')
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.complete(control)
        self.assertEqual(self.sent(), [pcm(1), pcm(2)], 'what came in before the press is kept')
        self.assertEqual(self.refused(), [])

    def test_a_pv60_failure_during_its_tail_still_recognises_what_came_in(self):
        # A USB blip after the stop key used to fail the whole recording (_session_failed): everything
        # said before the key was thrown away. Its audio is queued already: cut now and recognise it.
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        mic.callback(SPEECH)
        stopped = self.stop_pv60(control, session, recording)
        mic.callback(pcm(1), stopped + 0.1)
        session.fail(pv60.READ_FAILED)  # 0.1 s into its 0.55 s tail
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.assertEqual(control.owner['cut'][0], 'dropped')
        self.assertEqual(session.offs(recording)[0], ('off', recording, 'cutoff'))
        self.complete(control)
        self.assertEqual(self.sent(), [SPEECH, pcm(1)])
        self.assertEqual((self.of('failed'), [r['text'] for r in self.of('result')]), ([], ['好']))
        self.assertEqual(self.of('session_metrics')[-1]['outcome'], 'completed')
        self.assertEqual(self.notices(), [pv60.READ_FAILED], 'the PV60 failure itself is still said, once')
        wait_for(lambda: control.pv60_state == 'retrying')
        self.assertTrue(session.closed)
        self.assertIn('recording #%d: the PV60 went during its tail' % recording, trace.text())

    def test_unplugging_the_pv60_during_its_tail_still_recognises_what_came_in(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        self.stop_pv60(control, session, recording)
        control.receivers(True, None)  # the core saw its receiver go
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.assertEqual(control.owner['cut'][0], 'dropped')
        self.complete(control)
        self.assertEqual(self.sent(), [SPEECH])
        self.assertEqual(self.of('failed'), [], 'not "本段已取消"')
        self.assertEqual(session.close_reasons[-1], 'unplugged')
        wait_for(lambda: control.pv60_state == 'absent')

    def test_another_pen_pressed_during_the_tail_is_told_it_is_ending(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        self.stop_pv60(control, session, recording)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        [refused] = self.refused()
        self.assertEqual(refused, {'reason': 'tail', 'pen': BASEUS_PEN, 'owner': PV60_PEN, 'key': '⑥',
                                   'latched': True, 'message': 'PV60 正在收尾；稍等一下再按 ⑥'})
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.complete(control)
        self.assertEqual(self.backend.calls.count('start'), 1, 'never started as the next recording')


class AdaptiveTailTests(Base):
    def reserve_while_baseus_opens(self):
        control = self.controller(baseus=False)
        entered, gate = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        class SlowCapture(self.captures.factory):
            def start(inner):
                if inner.device == 'baseus':
                    entered.set()
                    gate.wait(5)
                super().start()

        control.capture_factory = SlowCapture
        control.receivers(True, dict(PV60_TARGET))
        self.assertTrue(entered.wait(2), 'the controller is opening the newly connected Baseus microphone')
        self.assertEqual(control.phase, 'idle')
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        session.press(False)
        self.mic().callback(SPEECH)
        stopped = self.stop_pv60(control, session, recording)
        self.mic().callback(pcm(2))
        self.assertEqual(control.phase, 'idle', 'the PV60 start is still queued')
        self.assertTrue(control.accept_audio)
        return control, gate, session, recording, stopped

    def test_finish_cuts_a_reserved_idle_owner_while_baseus_capture_opens(self):
        control, gate, session, recording, _ = self.reserve_while_baseus_opens()
        self.assertEqual(session.press(True), ('finish', recording))
        cut = control.owner.get('cut')
        self.assertIsNotNone(cut, 'finish cuts the reserved owner before the controller can start it')
        self.assertEqual((control.phase, control.accept_audio, cut[0]), ('idle', False, 'finish'))
        self.assertEqual(session.press(True), ('reject', 'processing'))
        session.on_backstop(recording)
        self.assertEqual(control.owner['cut'], cut)
        with control.commands.mutex:
            self.assertEqual([kind for kind, _ in control.commands.queue if kind in ('pcm', 'cutoff')],
                             ['pcm', 'pcm', 'cutoff'])
        self.mic().callback(SPEECH)
        gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(control.owner['cut'], cut)
        self.assertEqual(self.sent(), [SPEECH, pcm(2)])
        self.assertEqual(self.backend.calls.count('stop'), 1)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_backstop_cuts_a_reserved_idle_owner_before_hid_off(self):
        control, gate, session, recording, stopped = self.reserve_while_baseus_opens()
        control._pv60_backstop(control.pv60_epoch - 1, recording)
        session.on_backstop(recording + 1)
        self.assertIsNone(control.owner.get('cut'), 'stale epochs and recordings cannot cut the reserved owner')
        self.assertTrue(control.accept_audio)
        snapshots = []

        class CutAwareHid(FakeHid):
            def write(inner, report):
                if report == pv60.MIC_OFF:
                    snapshots.append((control.phase, control.accept_audio, control.owner.get('cut')))
                return super().write(report)

        worker = RealSession(lambda down, at: ('ignore', None), self.fail,
                             clock=FakeClock(stopped + 1.81), off_backstop=session.off_backstop)
        worker.on_backstop = session.on_backstop
        worker.handle, worker.verified = CutAwareHid(), True
        worker.mic = worker.newest = recording
        worker.offs_due.append((stopped + session.off_backstop, recording))
        worker._serve()
        cut = control.owner.get('cut')
        self.assertIsNotNone(cut, 'the HID backstop also cuts an owner whose start is still queued')
        self.assertEqual(snapshots, [('idle', False, cut)], 'capture ends before the HID OFF write')
        self.assertEqual(cut[0], 'stalled')
        session.on_backstop(recording)
        worker._serve()
        with control.commands.mutex:
            self.assertEqual([kind for kind, _ in control.commands.queue if kind in ('pcm', 'cutoff')],
                             ['pcm', 'pcm', 'cutoff'])
        self.mic().callback(SPEECH)
        gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(control.owner['cut'], cut)
        self.assertEqual(self.sent(), [SPEECH, pcm(2)])
        self.assertEqual(self.backend.calls.count('stop'), 1)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(worker.handle.writes, [pv60.MIC_OFF])

    def extend(self, control, mic, stopped, first=0.5):
        mic.callback(SPEECH, stopped + first)
        mic.callback(SPEECH, stopped + 0.56)
        self.assertIsNone(control.owner.get('cut'), 'speech at the base cut keeps listening')
        self.assertTrue(control.owner.get('tail_extended'))

    def quiet_end(self, mic, stopped):
        for offset in (0.66, 0.71, 0.76, 0.81):
            mic.callback(ZERO, stopped + offset)
        mic.callback(ZERO, stopped + 0.87)

    def test_speech_at_the_cut_extends_until_quiet_and_off_and_metrics_follow_the_cut(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        time.sleep(0.6)
        self.extend(control, mic, stopped)
        self.assertEqual(session.offs(recording), [])
        mic.callback(SPEECH, stopped + 0.61)
        time.sleep(0.3)
        self.quiet_end(mic, stopped)
        cut = control.owner['cut']
        self.assertAlmostEqual(control.cut_at - stopped, 0.86)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        mic.callback(SPEECH, stopped + 0.92)
        self.assertEqual(control.owner['cut'], cut, 'one cut even when speech follows the quiet run')
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [SPEECH] * 3 + [ZERO] * 4, 'extended PCM also passes the controller queue')
        self.complete(control)
        latency = self.of('session_metrics')[-1]['latency']
        self.assertEqual(latency['tail_ms'], round((cut[1] - stopped) * 1000))
        self.assertGreater(latency['tail_ms'], 550)
        line = next(l for l in trace.text().splitlines() if 'tail #%d:' % recording in l)
        self.assertIn('extended to %+.0f ms (speech at the cut)' % ((cut[1] - stopped) * 1000), line)
        self.assertEqual(len(session.offs(recording)), 1)

    def test_a_short_quiet_gap_resets_when_speech_resumes_but_the_maximum_still_caps_it(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped)
        for data, offset in ((ZERO, 0.61), (ZERO, 0.66), (SPEECH, 0.71), (ZERO, 0.76),
                             (SPEECH, 0.81), (SPEECH, 0.86), (SPEECH, 1.0), (SPEECH, 1.18)):
            mic.callback(data, stopped + offset)
        self.assertEqual(session.offs(recording), [])
        mic.callback(SPEECH, stopped + 1.24)
        wait_for(lambda: control.phase == 'processing')
        self.assertAlmostEqual(control.cut_at - stopped, 1.2)
        self.assertEqual(len(self.sent()), 10, 'the buffer straddling the maximum is kept whole')
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_a_finish_press_during_the_extension_ends_it_at_once(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        time.sleep(0.65)
        self.extend(control, mic, stopped)
        self.assertEqual(session.press(True), ('finish', recording))
        session.press(False)
        wait_for(lambda: control.phase == 'processing', timeout=0.5)
        cut = control.owner['cut']
        self.assertEqual(cut[0], 'finish')
        self.assertLess(cut[1] - stopped, 1.0)
        mic.callback(SPEECH, stopped + 0.9)
        self.assertEqual(control.owner['cut'], cut)
        self.assertEqual(self.sent(), [SPEECH, SPEECH])
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(self.refused(), [])

    def test_a_stall_during_the_extension_cuts_before_the_off_backstop(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        time.sleep(0.6)
        self.extend(control, mic, stopped)
        wait_for(lambda: control.phase == 'processing', timeout=2)
        why, at = control.owner['cut']
        self.assertEqual(why, 'stalled')
        self.assertGreaterEqual(at - stopped, 0.6 + ctl.CUT_STALL - 0.02)
        self.assertLess(at - stopped, ctl.PV60_OFF_BACKSTOP)
        self.assertEqual(self.sent(), [SPEECH, SPEECH])
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.complete(control)
        self.assertIn('extended to %+.0f ms (speech at the cut)' % ((at - stopped) * 1000), trace.text())

    def test_an_extension_while_the_engine_starts_survives_its_late_stop_request(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        session.press(False)
        wait_for(lambda: control.phase == 'starting')
        stopped = self.stop_pv60(control, session, recording)
        mic = self.mic()
        self.extend(control, mic, stopped)
        self.assertIsNone(control.stop_at, 'controller has not handled the stop yet')
        self.backend.gate.set()
        wait_for(lambda: control.stop_at is not None)
        wait_for(lambda: len(self.sent()) == 2)
        self.assertIsNone(control.owner.get('cut'))
        self.quiet_end(mic, stopped)
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [SPEECH] * 2 + [ZERO] * 4)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_near_boundary_clock_granularity_extends_but_a_later_quiet_recording_does_not(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped, first=0.497)  # last loud ends at +547 ms (trace #12)
        self.quiet_end(mic, stopped)
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        session, recording = self.start_pv60(control)
        stopped = self.stop_pv60(control, session, recording)
        mic.callback(SPEECH, stopped + 0.125)
        mic.callback(ZERO, stopped + 0.52)
        mic.callback(SPEECH, stopped + 0.58)  # trace #13: later loud is not this recording
        wait_for(lambda: control.phase == 'processing')
        self.assertFalse(control.owner.get('tail_extended'))
        self.assertAlmostEqual(control.cut_at - stopped, 0.55)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(self.sent()[-2:], [SPEECH, ZERO])

    def test_a_complete_quiet_run_cuts_before_speech_at_its_exact_boundary(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped)
        quiet = stopped + 0.65
        for n in range(4):
            mic.callback(ZERO, quiet + n * 0.05)
        self.assertFalse(control.accept_audio, 'Q ms of delivered quiet already finishes the extension')
        mic.callback(SPEECH, quiet + 0.2)
        wait_for(lambda: control.phase == 'processing')
        self.assertAlmostEqual(control.cut_at, quiet + 0.2)
        self.assertEqual(self.sent(), [SPEECH] * 2 + [ZERO] * 4)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_missing_buffers_are_not_counted_as_a_continuous_quiet_run(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped)
        mic.callback(ZERO, stopped + 0.61)
        mic.callback(SPEECH, stopped + 0.86)  # 200 ms missing, then speech before CUT_STALL
        self.assertIsNone(control.owner.get('cut'), 'missing buffers are not evidence of quiet')
        for offset in (0.91, 0.96, 1.01, 1.06):
            mic.callback(ZERO, stopped + offset)
        wait_for(lambda: control.phase == 'processing')
        self.assertAlmostEqual(control.cut_at - stopped, 1.11)
        self.assertEqual(self.sent(), [SPEECH, SPEECH, ZERO, SPEECH] + [ZERO] * 4)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_quiet_on_both_sides_of_a_capture_gap_cannot_complete_the_quiet_run(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped)
        for offset in (0.61, 0.66, 0.759, 0.809):
            mic.callback(ZERO, stopped + offset)
        self.assertIsNone(control.owner.get('cut'), 'the gap separates two 100 ms quiet runs')
        mic.callback(SPEECH, stopped + 0.87)
        for offset in (0.92, 0.97, 1.02, 1.07):
            mic.callback(ZERO, stopped + offset)
        wait_for(lambda: control.phase == 'processing')
        self.assertAlmostEqual(control.cut_at - stopped, 1.12)
        self.assertEqual(self.sent(), [SPEECH] * 2 + [ZERO] * 4 + [SPEECH] + [ZERO] * 4)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_bounded_capture_timestamp_jitter_does_not_reset_the_quiet_run(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, mic, stopped)
        for offset in (0.61, 0.68, 0.73, 0.78):
            mic.callback(ZERO, stopped + offset)
        wait_for(lambda: control.phase == 'processing')
        self.assertAlmostEqual(control.cut_at - stopped, 0.83)
        self.assertEqual(self.sent(), [SPEECH] * 2 + [ZERO] * 4)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_finish_during_blocked_start_cuts_without_more_audio(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        session.press(False)
        wait_for(lambda: control.phase == 'starting')
        stopped = self.stop_pv60(control, session, recording)
        mic = self.mic()
        time.sleep(0.65)
        self.extend(control, mic, stopped)
        self.assertEqual(session.press(True), ('finish', recording))
        self.assertIsNotNone(control.owner.get('cut'), 'finish cuts before backend.start returns, without another buffer')
        cut = control.owner['cut']
        self.assertEqual(cut[0], 'finish')
        self.assertFalse(control.accept_audio)
        with control.commands.mutex:
            self.assertEqual([kind for kind, _ in control.commands.queue if kind in ('pcm', 'cutoff')],
                             ['pcm', 'pcm', 'cutoff'])
        mic.callback(SPEECH, stopped + 0.9)
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(control.owner['cut'], cut)
        self.assertEqual(self.sent(), [SPEECH] * 2)
        self.assertEqual(self.backend.calls.count('stop'), 1)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_blocked_start_backstop_cuts_before_hid_off_and_ignores_ended_or_stale_owners(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        session.press(False)
        wait_for(lambda: control.phase == 'starting')
        stopped = self.stop_pv60(control, session, recording)
        self.extend(control, self.mic(), stopped)
        snapshots = []

        class CutAwareHid(FakeHid):
            def write(inner, report):
                if report == pv60.MIC_OFF:
                    snapshots.append((control.accept_audio, control.owner.get('cut')))
                return super().write(report)

        worker = RealSession(lambda down, at: ('ignore', None), self.fail,
                             clock=FakeClock(stopped + 1.81), off_backstop=session.off_backstop)
        worker.on_backstop = session.on_backstop
        worker.handle, worker.verified = CutAwareHid(), True
        worker.mic = worker.newest = recording
        worker.offs_due.append((stopped + session.off_backstop, recording))
        worker._serve()
        self.assertIsNotNone(control.owner.get('cut'), 'the backstop cuts even while backend.start is blocked')
        cut = control.owner['cut']
        self.assertEqual(snapshots, [(False, cut)], 'capture ends before the HID OFF write')
        self.assertEqual(cut[0], 'stalled')
        with control.commands.mutex:
            self.assertEqual([kind for kind, _ in control.commands.queue if kind in ('pcm', 'cutoff')],
                             ['pcm', 'pcm', 'cutoff'])
        worker._serve()
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing')
        session.on_backstop(recording)
        self.assertEqual(control.owner['cut'], cut)
        self.assertFalse(queued(control, 'cutoff'), 'a processed cut never queues a second marker')
        self.assertEqual(self.sent(), [SPEECH] * 2)
        self.assertEqual(self.backend.calls.count('stop'), 1)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.assertEqual(worker.handle.writes, [pv60.MIC_OFF])
        self.complete(control)
        session, next_recording = self.start_pv60(control)
        self.stop_pv60(control, session, next_recording)
        session.on_backstop(recording)
        control._pv60_backstop(control.pv60_epoch - 1, next_recording)
        self.assertIsNone(control.owner.get('cut'), 'an old recording or epoch cannot cut the new owner')
        self.assertTrue(control.accept_audio)
        self.assertEqual(session.offs(next_recording), [])

    def test_finish_cannot_cut_again_when_capture_finished_after_key_arbitration(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        self.stop_pv60(control, session, recording)
        arbitrate = control._arbitrate
        cuts = []

        def capture_wins(epoch, down):
            answer = arbitrate(epoch, down)
            if answer[0] == 'finish':
                control._cut('drain')
                wait_for(lambda: control.phase == 'processing')
                cuts.append(control.owner['cut'])
            return answer

        with patch.object(control, '_arbitrate', side_effect=capture_wins):
            self.assertEqual(session.press(True), ('finish', recording))
        self.assertEqual(control.owner['cut'], cuts[0], 'finish preserves the capture cut already processed')
        self.assertFalse(queued(control, 'cutoff'))
        self.assertEqual(self.backend.calls.count('stop'), 1)
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])

    def test_a_stale_stall_check_cannot_cut_audio_that_just_resumed(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        self.assertEqual(verdict, 'start')
        session.press(False)
        wait_for(lambda: control.phase == 'starting')
        stopped = self.stop_pv60(control, session, recording)
        mic = self.mic()
        self.extend(control, mic, stopped)
        with patch.object(ctl.time, 'monotonic', return_value=stopped + 1.0):
            mic.callback(SPEECH, stopped + 0.9)
            control._cut('stalled')  # the outer base + CUT_STALL clock check would already pass
        self.assertIsNone(control.owner.get('cut'))
        self.assertEqual(session.offs(recording), [])
        mic.callback(SPEECH, stopped + 1.24)
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(self.sent(), [SPEECH] * 3)


class MicStateTests(Base):
    def test_a_pv60_recording_warms_up_and_goes_live_on_its_first_fresh_audible_buffer(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        first = [s for s in self.states() if s['phase'] == 'recording'][0]
        self.assertEqual((first['mic'], first['owner']), ('warming', PV60_PEN))
        mic = self.mic()
        mic.callback(FLOOR)  # digital silence: still opening
        mic.callback(SPEECH, control.owner['pressed'] - 0.3)  # from before the press: not this recording's
        time.sleep(0.1)
        self.assertNotIn('live', [s.get('mic') for s in self.states()])
        mic.callback(SPEECH)
        wait_for(lambda: self.states()[-1].get('mic') == 'live')
        self.assertEqual(session.heard, [(recording, 10000)])

    def test_heard_while_the_engine_starts_is_live_at_once(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        verdict, recording = self.session().press(True)
        wait_for(lambda: control.phase == 'starting')
        self.mic().callback(SPEECH)
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'recording')
        recording_states = [s for s in self.states() if s['phase'] == 'recording']
        self.assertEqual(recording_states[0]['mic'], 'live')

    def test_a_slow_microphone_says_slow_after_1_2_s_and_live_once_it_is_heard(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        pressed = control.owner['pressed']
        wait_for(lambda: self.states()[-1].get('mic') == 'slow', timeout=3)
        self.assertGreaterEqual(time.monotonic() - pressed, 1.15)
        self.assertNotIn('live', [s.get('mic') for s in self.states()], 'no faked success')
        self.assertIn(recording, session.resends, 'its resends go on')
        self.mic().callback(SPEECH)
        wait_for(lambda: self.states()[-1].get('mic') == 'live')
        text = trace.text()
        self.assertIn('recording #%d: microphone not heard' % recording, text)
        self.assertIn('recording #%d: microphone live after all' % recording, text)

    def test_a_microphone_heard_only_after_the_stop_key_never_turns_live(self):
        # 'live' is the core's start cue: heard first in the tail, it would say "可以说了" after the stop.
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        mic.callback(FLOOR)  # still opening
        stopped = self.stop_pv60(control, session, recording)
        wait_for(lambda: self.states()[-1].get('tail'))
        mic.callback(SPEECH, stopped + 0.05)  # its first audible buffer, in the tail
        mic.callback(SPEECH, stopped + 0.3)
        wait_for(lambda: session.heard)
        mic.callback(ZERO, stopped + 0.6)  # past the cut point
        wait_for(lambda: control.phase == 'processing')
        self.assertEqual(session.heard, [(recording, 10000)], 'its resends are still told it was heard')
        self.assertEqual({s.get('mic') for s in self.states() if s['phase'] == 'recording'}, {'warming'})
        self.complete(control)
        self.assertEqual(self.sent(), [FLOOR, SPEECH, SPEECH], 'the audio is all there')
        self.assertIsInstance(self.of('session_metrics')[-1]['latency']['mic_ms'], int, 'mic_ms still measured')
        self.assertIn('recording #%d: microphone heard' % recording, trace.text())

    def test_a_recording_stopped_before_its_microphone_was_heard_never_turns_slow_in_its_tail(self):
        control = self.controller()
        session = self.session()
        pressed = time.monotonic() - 0.6  # the key's time on the HID thread: handed over 0.6 s late
        verdict, recording = session.on_voice(True, pressed)
        self.assertEqual(verdict, 'start')
        wait_for(lambda: control.phase == 'recording')
        session.on_voice(False, time.monotonic())
        self.assertEqual(session.press(True), ('stop', recording))  # still warming
        wait_for(lambda: control.phase == 'processing', timeout=3)  # nothing heard: cut at the backstop
        self.assertGreater(control.owner['cut'][1] - pressed, PV60_SLOW_MIC + 0.1, 'its tail ran past 1.2 s')
        self.assertEqual({s.get('mic') for s in self.states() if s['phase'] == 'recording'}, {'warming'})
        self.complete(control)

    def test_heard_only_after_a_stop_pressed_while_the_engine_starts_is_not_live(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        wait_for(lambda: control.phase == 'starting')
        session.press(False)
        self.assertEqual(session.press(True), ('stop', recording))  # ended while the engine still starts
        stopped = control.owner['stop']
        time.sleep(0.03)  # past the clock tick of the stop key (time.monotonic: 15.6 ms on Windows)
        self.mic().callback(SPEECH, stopped + 0.05)  # heard only now
        wait_for(lambda: session.heard)
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.assertEqual({s.get('mic') for s in self.states() if s['phase'] == 'recording'}, {'warming'})
        self.complete(control)
        self.assertEqual(self.sent(), [SPEECH])

    def test_a_baseus_recording_has_an_owner_and_no_microphone_state(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        state = self.states()[-1]
        self.assertEqual(state['owner'], BASEUS_PEN)
        self.assertNotIn('mic', state)
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing')
        self.assertTrue(any(s.get('tail') for s in self.states()), 'the tail was said while it ran')
        self.complete(control)
        self.assertEqual(self.states()[-1]['phase'], 'idle')
        self.assertNotIn('owner', self.states()[-1])


class RefreshTests(Base):
    def refreshes(self, session):
        return [w for w in session.writes if w[0] == 'refresh']

    def test_b02_digital_zero_after_it_was_heard_asks_for_at_most_three_spaced_refreshes(self):
        control = self.controller()
        trace = self.traced(control)
        session, recording = self.start_pv60(control)
        mic = self.mic()
        t0 = control.owner['pressed']
        for n in range(40):  # 2 s of zero before it was ever heard: the microphone still opening
            mic.callback(ZERO, t0 + 0.05 * n)
        self.assertEqual(self.refreshes(session), [])
        mic.callback(SPEECH, t0 + 2.0)  # heard
        at = t0 + 2.05
        for n in range(28):  # 1.4 s of zero
            mic.callback(ZERO, at + 0.05 * n)
        self.assertEqual(self.refreshes(session), [])
        mic.callback(ZERO, at + 1.47)  # 1.52 s of zero: one more MIC_ON
        self.assertEqual(self.refreshes(session), [('refresh', recording, 'refresh 1/3 after 1520 ms of digital zero')])
        mic.callback(ZERO, at + 3.40)  # 1.93 s after it: too soon
        self.assertEqual(len(self.refreshes(session)), 1)
        mic.callback(ZERO, at + 3.50)
        mic.callback(ZERO, at + 5.60)
        mic.callback(ZERO, at + 7.70)  # a fourth: never
        self.assertEqual(len(self.refreshes(session)), 3)
        mic.callback(SPEECH, at + 7.80)
        self.stop_pv60(control, session, recording)
        mic.callback(ZERO, control.owner['stop'] + 0.6)
        wait_for(lambda: control.owner is None)  # mostly digital zero: discarded as silent
        text = trace.text()
        self.assertIn('recording #%d: ON refresh 1/3 asked: 1520 ms of digital zero' % recording, text)
        self.assertIn('recording #%d: ON refresh 2 brought no audio back' % recording, text)
        self.assertIn('recording #%d: audio back' % recording, text)
        self.assertIn('ON refresh ×3, audio back after 1', text)

    def test_no_refresh_after_the_stop_key(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        t0 = control.owner['pressed']
        mic.callback(SPEECH, t0 + 0.1)
        for n in range(26):  # 1.3 s of zero, then the stop key
            mic.callback(ZERO, t0 + 0.15 + 0.05 * n)
        stopped = self.stop_pv60(control, session, recording)
        for n in range(10):  # its tail: zero, and long enough together, but stopped
            mic.callback(ZERO, stopped + 0.05 * n)
        mic.callback(ZERO, stopped + 0.6)
        wait_for(lambda: control.owner is None)  # mostly digital zero: discarded as silent
        self.assertEqual(self.refreshes(session), [])


class RefusalTests(Base):
    def test_refusal_wording(self):
        self.assertEqual(refusal_message('other_pen', 'pv60', '⑥', 'baseus'), 'PV60 正在录音；等它说完再按 ⑥')
        self.assertEqual(refusal_message('other_pen', 'baseus', '⑥', 'baseus'), '另一支 BS-OH085 正在录音；等它说完再按 ⑥')
        self.assertEqual(refusal_message('starting', 'baseus', '语音键', 'pv60'), 'BS-OH085 正在开始录音；等它说完再按语音键')
        self.assertEqual(refusal_message('processing', None, None), '上一段还在识别；稍等几秒再按')
        self.assertEqual(refusal_message('engine_busy'), ctl.OTHER_DEVICE_NOTICE)
        self.assertEqual(refusal_message('no such reason'), BUSY_NOTICE)

    def test_b06_b07_a_baseus_press_while_the_pv60_records_says_who_records_and_its_latch(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        [refused] = self.refused()
        self.assertEqual(refused, {'reason': 'other_pen', 'pen': BASEUS_PEN, 'owner': PV60_PEN, 'key': '⑥',
                                   'latched': True, 'message': 'PV60 正在录音；等它说完再按 ⑥'})
        self.assertEqual(self.notices(), [], 'no generic BUSY_NOTICE')
        self.assertEqual(control.owner['model'], 'pv60')

    def test_a_pv60_press_while_the_baseus_pen_records_says_so(self):
        control = self.controller()
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.assertEqual(self.session().press(True), ('reject', 'other_pen'))
        wait_for(lambda: self.refused())
        refused = self.refused()[-1]
        self.assertEqual((refused['pen'], refused['owner'], refused['key']), (PV60_PEN, BASEUS_PEN, '语音键'))
        self.assertEqual(refused['message'], 'BS-OH085 正在录音；等它说完再按语音键')

    def test_b04_after_an_engine_failure_the_pv60_stands_by_and_presses_say_it_reconnects(self):
        control = self.controller()
        session = self.session()
        self.backend.incoming.put({'kind': 'error', 'message': 'OpenLess 连接已断开'})  # connection-level
        wait_for(lambda: control.phase == 'error')
        self.assertFalse(session.closed, 'the PV60 standby is kept through an engine failure')
        self.assertIs(self.session(), session)
        self.assertEqual(session.press(True), ('reject', 'reconnecting'))
        session.press(False)
        control.on_hid(event(0x76))
        control.on_hid(event(0))
        wait_for(lambda: len(self.refused()) == 2)
        self.assertEqual([(r['reason'], r['key']) for r in self.refused()],
                         [('reconnecting', '语音键'), ('reconnecting', '⑥')])
        control.last_retry = 0  # re-arm now, not in 5 s
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual(len(FakeSession.instances), 1, 'no second handshake')
        self.pv60_record(control)
        self.complete(control)

    def test_openless_busy_is_a_refused_press(self):
        class Busy(FakeBackend):
            def start(self):
                super().start()
                raise BackendBusy('busy')
        self.backend = Busy()
        control = self.controller(pv60=False)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        [refused] = self.refused()
        self.assertEqual((refused['reason'], refused['key'], refused['latched'], refused['owner']),
                         ('engine_busy', '⑥', True, None))
        self.assertNotIn('busy', [kind for kind, _ in self.notified])
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual(control.latch_hint(None), 'refused')

    def test_a_press_while_paused_is_refused_as_paused(self):
        control = self.controller(pv60=False)
        control.command('disarm')
        wait_for(lambda: control.phase == 'disconnected')
        control.on_hid(event(0x76))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        self.assertEqual([(r['reason'], r['latched']) for r in self.refused()], [('paused', False)])
        self.assertEqual(self.refused()[0]['message'], '语音输入已暂停；启用后再按 ⑥')
        self.assertNotIn('start', self.backend.calls)

    def test_a_key_while_the_wizard_tests_keys_is_refused_as_a_key_test(self):
        control = self.controller(pv60=False)
        control.meter(5)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        self.assertEqual(self.refused()[0]['reason'], 'key_test')
        self.assertEqual(control.latch_hint(None), None, 'the wizard shows its own presses')


class LatchTests(Base):
    def test_b03_the_75_after_a_refused_74_says_the_pen_switched_its_microphone_off(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        control.on_hid(event(0x74))  # refused: the firmware switched that pen's microphone on
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        control.on_hid(event(0x75))  # ...the user switches it off while the PV60 still records
        control.on_hid(event(0))
        wait_for(lambda: self.of('latch_off'))
        self.assertEqual(self.of('latch_off'), [{'pen': BASEUS_PEN, 'idle': False, 'key': '⑥', 'reason': 'refused'}])
        self.stop_pv60(control, session, recording)
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.complete(control)
        self.assertEqual(self.of('mic_off'), [])

    def test_b03_a_refused_74_switched_off_once_idle_says_idle(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: self.refused())
        self.stop_pv60(control, session, recording)
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.complete(control)
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: self.of('latch_off'))
        self.assertEqual(self.of('latch_off')[0]['idle'], True)
        self.assertEqual((self.of('mic_off'), self.backend.calls.count('start')), ([], 1))

    def test_b08_a_latched_recording_ended_by_the_ui_gets_no_lost_start_hint(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        control.command('stop')  # the UI's 说完了: the pen's latch is still on
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: self.of('latch_off'))
        self.assertEqual(self.of('latch_off'), [{'pen': BASEUS_PEN, 'idle': True, 'key': '⑥', 'reason': 'ended'}])
        self.assertNotIn(MIC_OFF_NOTICE, self.of('mic_off'))

    def test_b08_a_latched_recording_cancelled_gets_no_lost_start_hint(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'recording')
        control.command('cancel')
        wait_for(lambda: control.phase == 'idle')
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: self.of('latch_off'))
        self.assertEqual(self.of('latch_off')[0]['reason'], 'ended')
        self.assertEqual(self.of('mic_off'), [])

    def test_the_pens_own_75_leaves_nothing_behind_and_a_lost_start_still_says_so(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'processing')
        self.complete(control)
        control.on_hid(event(0x75))  # a 75 whose 74 never arrived
        control.on_hid(event(0))
        wait_for(lambda: self.of('mic_off'))
        self.assertEqual((self.of('mic_off'), self.of('latch_off')), ([MIC_OFF_NOTICE], []))


class SessionErrorTests(Base):
    class SessionErrors(FakeBackend):
        """An engine that tells per-session errors apart (backend.session_error, CONTRACT)."""
        def session_error(self, event):
            return event.get('session_level') is True

    def test_b01_a_session_level_engine_error_fails_only_that_recording(self):
        self.backend = self.SessionErrors()
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        self.backend.incoming.put({'kind': 'error', 'message': 'Provider', 'session_level': True})
        wait_for(lambda: self.of('failed'))
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual(self.of('failed')[0]['message'], 'OpenLess 识别服务未能完成本段，请查看其识别设置或历史记录')
        self.assertNotIn('error', [s['phase'] for s in self.states()], 'no reconnect cycle, no error cue')
        self.assertEqual(self.backend.calls.count('connect'), 1)
        self.assertFalse(session.closed)
        self.assertTrue(control.pv60_ready)
        self.assertEqual(session.offs(recording)[0][2], 'failed: OpenLess 识别服务未能完成本段，请查看其识别设置或历史记录')
        # Late text of the failed recording is never shown or typed.
        self.backend.incoming.put({'type': 'partial', 'text': '迟到', 'offset': 0})
        self.backend.incoming.put({'type': 'result', 'text': '迟到的字'})
        self.backend.incoming.put({'kind': 'error', 'message': 'Provider', 'session_level': True})  # stray
        wait_for(lambda: self.backend.incoming.empty(), timeout=3)
        time.sleep(0.1)
        self.assertEqual((self.of('result'), self.of('partial')), ([], []))
        self.assertEqual(control.phase, 'idle')
        self.pv60_record(control)
        self.complete(control, '下一段')
        self.assertEqual([r['text'] for r in self.of('result')], ['下一段'])

    def test_a_cancel_on_the_engines_side_is_no_failure(self):
        # Review P3 (WP3 marks it 'cancelled'): OpenLess's global Esc or its capsule cancelled the
        # recording. It read as a recognition failure - 'failed' (the core's error cue and red card),
        # outcome 'failed'. Ended like the local cancel now, still without a reconnect cycle.
        self.backend = self.SessionErrors()
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        self.backend.incoming.put({'kind': 'error', 'message': CANCELLED, 'session_level': True, 'cancelled': True})
        wait_for(lambda: control.phase == 'idle')
        self.assertEqual(self.of('failed'), [])
        self.assertEqual([m['outcome'] for m in self.of('session_metrics')], ['cancelled'])
        self.assertEqual(self.states()[-1]['message'], CANCELLED)
        self.assertNotIn('error', [s['phase'] for s in self.states()], 'no reconnect cycle')
        self.assertEqual(self.backend.calls.count('connect'), 1)
        self.assertFalse(session.closed)
        self.assertTrue(control.pv60_ready)
        self.assertEqual(session.offs(recording)[0][2], 'cancelled: ' + CANCELLED)
        self.backend.incoming.put({'type': 'result', 'text': '迟到的字'})  # never typed
        wait_for(lambda: self.backend.incoming.empty(), timeout=3)
        time.sleep(0.1)
        self.assertEqual(self.of('result'), [])
        # Only the marker makes it a cancel: the same event without it is still a failure.
        self.pv60_record(control)
        self.backend.incoming.put({'kind': 'error', 'message': CANCELLED, 'session_level': True})
        wait_for(lambda: self.of('failed'))
        self.assertEqual([m['outcome'] for m in self.of('session_metrics')], ['cancelled', 'failed'])

    def test_without_session_error_an_openless_error_still_reconnects(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.backend.incoming.put({'kind': 'error', 'message': 'Provider', 'session_level': True})
        wait_for(lambda: control.phase == 'error')

    def test_b01_a_late_result_after_a_cancel_is_never_typed(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        control.command('cancel')
        wait_for(lambda: control.phase == 'idle')
        self.backend.incoming.put({'type': 'result', 'text': '取消前的字'})
        time.sleep(0.3)
        self.assertEqual(self.of('result'), [])


class StandbyRecoveryTests(Base):
    def test_b05_a_ready_drained_during_a_cancel_still_opens_the_pv60_microphone(self):
        FakeSession.auto_ready = False
        hooks = []

        class ReadyOnCancel(FakeBackend):
            def cancel(inner):
                super().cancel()
                while hooks:
                    hooks.pop()()  # the handshake finishes while the cancel is being handled

        self.backend = ReadyOnCancel()
        control = self.controller(ready=False)
        session = self.session()
        self.assertFalse(control.pv60_ready)
        hooks.append(session.ready)
        control.command('cancel')
        wait_for(lambda: control.pv60_ready)
        self.assertEqual(len(self.captures.of('pv60')), 1)
        self.pv60_record(control)
        self.complete(control)

    def test_a_pause_while_a_failed_engine_is_released_also_releases_the_pv60(self):
        # An engine failure keeps the PV60 for the reconnect (B04). A pause that comes in while the
        # engine is still being closed is drained by that failure: the PV60 goes too, and the pause
        # completes (disarm_and_wait: the engine swap, Tidepool's resume) - never "尚未完全释放".
        class SlowClose(FakeBackend):
            def __init__(inner):
                super().__init__()
                inner.closing, inner.release = threading.Event(), threading.Event()

            def close(inner):
                super().close()
                inner.closing.set()
                inner.release.wait(2)

        self.backend = SlowClose()
        self.addCleanup(self.backend.release.set)
        control = self.controller()
        session, capture = self.session(), self.mic()
        self.backend.incoming.put({'kind': 'error', 'message': 'OpenLess 连接已断开'})  # connection-level
        self.assertTrue(self.backend.closing.wait(2))
        errors = []

        def pause():
            try:
                control.disarm_and_wait()
            except Exception as exc:
                errors.append(exc)
        pausing = threading.Thread(target=pause)
        pausing.start()
        wait_for(lambda: queued(control, 'disarm'))  # waits while the engine is still being closed
        self.backend.release.set()
        pausing.join(5)
        self.assertEqual(errors, [])
        self.assertEqual((control.phase, control.want_armed), ('disconnected', False))
        self.assertEqual((control.hardware, control.pv60_capture, control.pv60_state), (None, None, 'off'))
        self.assertTrue(session.closed and capture.closed)
        self.assertEqual(session.close_reasons, ['pause'])
        self.assertEqual(self.states()[-1]['message'], '已暂停，麦克风已释放')
        time.sleep(0.2)
        self.assertEqual(len(FakeSession.instances), 1, 'no PV60 session while paused')

    def test_b09_open_transport_says_when_no_interface_is_enumerated(self):
        class NoHid:
            @staticmethod
            def enumerate(vid, pid):
                return []
        with patch.dict(sys.modules, {'hid': NoHid}):
            with self.assertRaises(pv60.ReceiverMissing) as caught:
                pv60.open_transport()
        self.assertIsInstance(caught.exception, RuntimeError)
        self.assertEqual(str(caught.exception), pv60.NOT_FOUND)

        def missing():
            raise pv60.ReceiverMissing(pv60.NOT_FOUND)
        errors = []
        session = RealSession(lambda down, at: ('ignore', None), errors.append, transport_factory=missing)
        session.begin()
        session.thread.join(2)
        self.assertEqual((errors, session.missing), ([pv60.NOT_FOUND], True))

    def test_b09_a_listed_receiver_that_is_re_enumerating_is_looked_for_again_without_backoff(self):
        clock = FakeClock()
        control = self.controller(clock=clock)
        FakeSession.auto_ready = False
        first = self.session()
        first.missing = True
        first.fail(pv60.NOT_FOUND)
        wait_for(lambda: control.pv60_state == 'retrying')
        self.assertEqual((control.pv60_message, control.pv60_failures), (PV60_REENUMERATING, 0))
        self.assertAlmostEqual(control.pv60_retry_at - clock(), 1.0)
        clock.advance(1.01)
        wait_for(lambda: len(FakeSession.instances) == 2)
        second = self.session()
        second.missing = True
        second.fail(pv60.NOT_FOUND)
        wait_for(lambda: second.closed)
        self.assertEqual(control.pv60_failures, 0, 'not counted as a failure')
        self.assertAlmostEqual(control.pv60_retry_at - clock(), 1.0)
        clock.advance(31)  # past the window: counted from now on
        wait_for(lambda: len(FakeSession.instances) == 3)
        third = self.session()
        third.missing = True
        third.fail(pv60.NOT_FOUND)
        wait_for(lambda: control.pv60_failures == 1)
        self.assertAlmostEqual(control.pv60_retry_at - clock(), 2.0)
        self.assertEqual(control.pv60_message, pv60.NOT_FOUND)


class LatencyAndTraceTests(Base):
    def test_session_metrics_carry_the_latency_breakdown(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        mic = self.mic()
        mic.callback(SPEECH)
        self.backend.incoming.put({'type': 'partial', 'text': '好', 'offset': 0})
        wait_for(lambda: self.of('partial'))
        stopped = self.stop_pv60(control, session, recording)
        mic.callback(SPEECH, stopped + 0.1)
        mic.callback(SPEECH, stopped + 0.6)
        wait_for(lambda: control.phase == 'processing')
        time.sleep(0.05)
        self.complete(control)
        latency = self.of('session_metrics')[-1]['latency']
        self.assertEqual(set(latency), {'stop_to_text_ms', 'tail_ms', 'start_ms', 'mic_ms', 'partials',
                                        'first_partial_ms', 'engine'})
        self.assertEqual((latency['partials'], latency['engine']), (1, 'OpenLess'))
        for name in ('stop_to_text_ms', 'tail_ms', 'start_ms', 'mic_ms', 'first_partial_ms'):
            self.assertIsInstance(latency[name], int, name)
        self.assertGreaterEqual(latency['stop_to_text_ms'], latency['tail_ms'] + 50, 'the tail is part of it')

    def test_the_closing_final_partial_is_no_live_text(self):
        # OpenLess with live text (PR #1147) and a provider that does not stream: nothing while
        # recording, then one closing {'type': 'partial', 'final': true} before the result. That is
        # no live text - the core's slow-channel hint needs partials == 0 to ever fire.
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.backend.incoming.put({'type': 'partial', 'text': '好', 'offset': 0, 'final': True})
        self.complete(control)
        self.assertEqual([p['final'] for p in self.of('partial')], [True], 'still shown')
        latency = self.of('session_metrics')[-1]['latency']
        self.assertEqual((latency['partials'], latency['first_partial_ms']), (0, None))

    def test_only_non_final_partials_before_the_stop_key_count(self):
        control = self.controller()
        session, recording = self.start_pv60(control)
        self.mic().callback(SPEECH)
        for text in ('你', '你好'):
            self.backend.incoming.put({'type': 'partial', 'text': text, 'offset': 0})
        wait_for(lambda: len(self.of('partial')) == 2)
        self.stop_pv60(control, session, recording)
        self.backend.incoming.put({'type': 'partial', 'text': '你好吗', 'offset': 0})  # in its tail
        wait_for(lambda: len(self.of('partial')) == 3)
        self.assertEqual(control.phase, 'recording', 'taken during the tail')
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.backend.incoming.put({'type': 'partial', 'text': '你好吗？', 'offset': 0})
        self.backend.incoming.put({'type': 'partial', 'text': '你好吗？', 'offset': 0, 'final': True})
        self.complete(control, '你好吗？')
        self.assertEqual(len(self.of('partial')), 5, 'all of them shown')
        latency = self.of('session_metrics')[-1]['latency']
        self.assertEqual(latency['partials'], 2)
        self.assertIsInstance(latency['first_partial_ms'], int)

    def test_a_baseus_recording_has_no_pv60_microphone_time(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x76))
        wait_for(lambda: control.phase == 'recording')
        self.captures.of('baseus')[0].callback(SPEECH)
        control.on_hid(event(0x77))
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.complete(control)
        latency = self.of('session_metrics')[-1]['latency']
        self.assertEqual((latency['mic_ms'], latency['partials'], latency['first_partial_ms']), (None, 0, None))

    def test_the_tail_line(self):
        owner = {'recording': 7, 'stop': 100.0, 'cut': ('drain', 100.612), 'off_at': 100.613}
        tail = {'cells': [1, 2, 2, 1, 0, -1, 2], 'last_loud': 100.45, 'dropped': 2, 'dropped_loud': 0,
                'refreshes': 1, 'resumed': 1, 'pending': None}
        self.assertEqual(Controller._tail_line(owner, tail),
                         'tail #7: cut drain +612 ms after the key, OFF +613 ms, 2 buffers dropped after the cut '
                         '(0 loud), last loud +450 ms, ON refresh ×1, audio back after 1 · activity ▁██▁· █')
        cancelled = {'recording': 8, 'stop': None}
        self.assertEqual(Controller._tail_line(cancelled, dict(tail, cells=[], refreshes=0)),
                         'tail #8: no stop key · activity (none)')


if __name__ == '__main__':
    unittest.main()


class CodexFinalReviewTests(Base):
    """Codex's final review of the 0.12 recording path (2026-10-30)."""

    def test_a_cut_switches_off_the_recording_it_cut_never_the_one_that_owns_the_pen_now(self):
        # The capture thread cut A; before its OFF went out, A ended and B took the pen. The OFF
        # names A (the HID thread skips an OFF older than the newest ON) and leaves B on.
        control = self.controller()
        session = self.session()
        a = control._new_owner('pv60', control.pv60_target, control.pv60_epoch)
        with control.owner_lock:
            b = control.owner = control._new_owner('pv60', control.pv60_target, control.pv60_epoch)
        control._after_cut((a, 'drain', time.monotonic()))
        self.assertEqual(session.offs(a['recording']), [('off', a['recording'], 'cutoff')])
        self.assertEqual(session.offs(b['recording']), [])
        self.assertFalse(b['off'], "B's microphone is still on")
        with control.owner_lock:
            control.owner = None

    def test_a_finish_pressed_while_the_engine_still_starts_cuts_at_the_next_buffer(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        session.press(False)
        wait_for(lambda: control.phase == 'starting')  # the engine is starting (held at its gate)
        mic = self.mic()
        mic.callback(pcm(1))
        self.assertEqual(session.press(True), ('stop', recording))
        session.press(False)
        stopped = control.owner['stop']
        time.sleep(0.1)
        mic.callback(pcm(2), stopped + 0.02)  # captured after the stop key, before the finish press: kept
        self.assertEqual(session.press(True), ('finish', recording))  # the engine has not started yet
        session.press(False)
        finished = control.owner['finish']
        mic.callback(pcm(3), finished + 0.05)  # after the finish press: cut here, not taken
        self.assertIsNotNone(control.owner.get('cut'), 'cut on the capture thread, not after the start returns')
        self.assertEqual(session.offs(recording), [('off', recording, 'cutoff')])
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.assertEqual(self.sent(), [pcm(1), pcm(2)])

    def test_stopped_while_the_engine_starts_it_never_goes_live_after_the_stop(self):
        control = self.controller()
        self.backend.gate = threading.Event()
        self.addCleanup(self.backend.gate.set)
        session = self.session()
        verdict, recording = session.press(True)
        session.press(False)
        self.mic().callback(SPEECH)  # heard before the stop key...
        time.sleep(0.05)  # (a later clock tick: Windows' monotonic clock moves in ~15.6 ms steps)
        self.assertEqual(session.press(True), ('stop', recording))  # ...and stopped, all while the engine starts
        session.press(False)
        self.assertLess(control.heard_at, control.owner['stop'])
        self.backend.gate.set()
        wait_for(lambda: control.phase == 'processing', timeout=3)
        self.assertNotIn('live', [s.get('mic') for s in self.states()], 'no start cue after the stop')

    def test_the_owner_baseus_latch_pressed_again_during_its_tail_is_refused_and_remembered(self):
        control = self.controller(pv60=False)
        control.on_hid(event(0x74))
        control.on_hid(event(0))
        wait_for(lambda: control.phase == 'recording')
        control.on_hid(event(0x75))
        control.on_hid(event(0))
        wait_for(lambda: control.owner is not None and control.owner['stop'] is not None)
        control.on_hid(event(0x74))  # the third press, inside the 150 ms tail: its microphone is on again
        wait_for(lambda: self.refused())
        [refused] = self.refused()
        self.assertEqual((refused['reason'], refused['latched']), ('tail', True))
        self.assertEqual(control.quiet_latch.get(None), 'refused', 'its next 75 only switches it off')
        wait_for(lambda: control.phase == 'processing', timeout=3)

    def test_a_pv60_refusal_the_queue_had_no_room_for_is_still_said(self):
        try:
            from .test_pv60_standby import refuse
        except ImportError:
            from test_pv60_standby import refuse
        control = self.controller()
        session = self.session()
        refuse(control, lambda item: item[0] == 'pv60_button')
        self.assertEqual(session.press(True), ('reject', 'queue full'))
        wait_for(lambda: self.refused())
        self.assertEqual(self.refused()[0]['reason'], 'processing')
        self.assertEqual(control.phase, 'idle')
