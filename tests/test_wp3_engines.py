"""0.12 WP3 (engines): per-session engine errors (session_error), a cancel from OpenLess's side
(B39), OpenLess and administrator windows (B38, the probe opt-in), control characters in typed
text (B40), Tidepool's control refusals (B41), OpenLess's 'locked' pairing reply, and PowerShell
started by full path (the core may run elevated).

Everything runs on fakes: no OpenLess socket, no keystrokes (typers are recorders), and the
Tidepool replies come from loopback HTTP servers inside the test."""
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import ntpath
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

import websocket

from bridge import elevation, tidepool
from bridge.backend import CANCELLED, BackendBusy, OpenLessBackend, VoiceBackend, elevated_target
from bridge.elevation import ElevatedTarget, kept_message
from bridge.engines.cloud import CloudBackend
from bridge.engines.hotkey import HotkeyBackend
from bridge.fast_insert import KEYEVENTF_KEYUP, PartlyTyped, key_events, type_text, typeable
from bridge.tidepool import (CANCEL_FAILED, CANCEL_UNCONFIRMED, UPDATE_REQUIRED, TidepoolAdapter,
                             TidepoolRefused, powershell_exe, probe_udp_owner, refusal_message)
from tests.test_engines import FakeASR, drain

SESSION = '00000000-0000-0000-0000-000000000001'
SESSION2 = '00000000-0000-0000-0000-000000000002'


class Script:
    """A fake OpenLess socket. send() records the frames; the pairing hello is answered, and each
    set_insert / start takes its reply from `inserts` / `starts` (no reply when they run out)."""

    def __init__(self, starts=(), inserts=()):
        self.starts, self.inserts = list(starts), list(inserts)
        self.sent, self.queue = [], []
        self.closed = False

    def send(self, data, **options):
        if isinstance(data, bytes):
            self.sent.append(('audio', len(data)))
            return
        frame = json.loads(data)
        self.sent.append(frame)
        if frame.get('type') == 'hello':
            self.push({'type': 'auth', 'ok': True})
        elif frame.get('type') == 'set_insert' and self.inserts:
            self.push(self.inserts.pop(0))
        elif frame.get('type') == 'start' and self.starts:
            self.push(self.starts.pop(0))

    def push(self, event):
        self.queue.append(json.dumps(event, ensure_ascii=False))

    def recv(self):
        if self.closed:
            raise websocket.WebSocketConnectionClosedException('closed')
        if not self.queue:
            raise websocket.WebSocketTimeoutException('timed out')
        return self.queue.pop(0)

    def ping(self):
        pass

    def settimeout(self, timeout):
        pass

    def close(self, timeout=None):
        self.closed = True

    def controls(self):
        return [frame for frame in self.sent if isinstance(frame, dict) and frame.get('type') != 'hello']


def started(session=SESSION):
    return {'type': 'started', 'sessionId': session}


def stale(reason='remote input connection already has an active stream'):
    return {'type': 'busy', 'reason': reason}


class OpenLessCase(unittest.TestCase):
    def make(self, *sockets, probe=lambda: False, typer=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        pin = Path(folder.name) / 'pin.txt'
        pin.write_text('123456', encoding='utf-8')
        self.typed = []
        backend = OpenLessBackend(pin_file=pin, preferences_file=Path(folder.name) / 'none.json',
                                  target_probe=probe, typer=typer or self.typed.append)
        backend.foreground = lambda: (100, 1)
        patcher = patch('bridge.backend.websocket.create_connection', side_effect=list(sockets))
        self.connections = patcher.start()
        self.addCleanup(patcher.stop)
        return backend


# -- session_error ------------------------------------------------------------------------
class SessionErrorTests(OpenLessCase):
    def test_openless_provider_error_ends_only_the_session(self):
        first, second = Script([started()]), Script([started(SESSION2)])
        backend = self.make(first, second)
        backend.start()
        first.push({'type': 'status', 'kind': 'error', 'insertedChars': None, 'message': 'Provider'})
        event = backend.poll()
        self.assertEqual(event['kind'], 'error')
        self.assertEqual(event['message'], 'Provider')   # the controller words it
        self.assertIs(event.get('session_level'), True)
        self.assertNotIn('cancelled', event)             # a failure, not a cancel
        self.assertTrue(backend.session_error(event))
        self.assertIsNone(backend.session_id)
        # Its stream may outlive the failure on OpenLess's side: a fresh socket, at once.
        self.assertTrue(first.closed)
        backend.cancel()                     # the controller's _session_failed
        self.assertNotIn({'type': 'cancel'}, first.sent)
        self.assertIsNone(backend.poll())    # reconnects now, not on the next press
        self.assertIs(backend.ws, second)
        backend.start()
        self.assertEqual(backend.session_id, SESSION2)

    def test_unclassifiable_or_sessionless_errors_are_not_session_errors(self):
        sock = Script([started()])
        backend = self.make(sock)
        backend.start()
        sock.push({'kind': 'error', 'message': 'something new'})   # not a status frame
        event = backend.poll()
        self.assertNotIn('session_level', event)
        self.assertFalse(backend.session_error(event))
        self.assertFalse(sock.closed)
        sock.push({'type': 'status', 'kind': 'error', 'insertedChars': None, 'message': 'late'})
        event = backend.poll()                                       # no session any more
        self.assertFalse(backend.session_error(event))
        for other in (None, 'error', {}, {'type': 'result', 'text': 'x'}, {'kind': 'error', 'message': 'x'}):
            self.assertFalse(backend.session_error(other))

    def test_a_lost_connection_still_raises(self):
        sock = Script([started()])
        backend = self.make(sock)
        backend.start()
        sock.closed = True
        with self.assertRaisesRegex(RuntimeError, 'OpenLess 连接中断'):
            backend.poll()

    def test_a_failed_reconnect_after_a_session_error_is_a_lost_connection(self):
        sock = Script([started()])
        backend = self.make(sock, websocket.WebSocketException('refused'))
        backend.start()
        sock.push({'type': 'status', 'kind': 'error', 'insertedChars': None, 'message': 'Provider'})
        self.assertTrue(backend.session_error(backend.poll()))
        with patch('builtins.print'), self.assertRaisesRegex(RuntimeError, '暂不可达'):
            backend.poll()
        self.assertIsNone(backend.poll())    # tried once; the controller's re-arm takes over

    def test_built_in_engine_errors_are_per_recording(self):
        backend = CloudBackend(FakeASR(error='豆包语音鉴权失败：API Key 不正确'), inserter=lambda text: None)
        self.addCleanup(backend.close)
        backend.connect()
        backend.start()
        backend.feed(bytes(3200))
        backend.stop()
        event = drain(backend)[-1]
        self.assertEqual(event['kind'], 'error')
        self.assertTrue(backend.session_error(event))
        self.assertFalse(backend.session_error({'type': 'result', 'text': ''}))
        self.assertFalse(backend.session_error(None))

    def test_default_is_false(self):
        class Plain(VoiceBackend):
            connect = start = feed = stop = poll = cancel = close = lambda self, *args: None
        self.assertFalse(Plain().session_error({'kind': 'error', 'message': 'x'}))
        self.assertIs(HotkeyBackend.session_error, VoiceBackend.session_error)


# -- B39: a cancel from OpenLess's side ------------------------------------------------------
class OpenLessCancelTests(OpenLessCase):
    def test_status_done_without_a_count_ends_the_session(self):
        first, second = Script([started()]), Script([started(SESSION2)])
        backend = self.make(first, second)
        backend.start()
        first.push({'type': 'status', 'kind': 'recording', 'insertedChars': None, 'message': None})
        self.assertEqual(backend.poll()['kind'], 'recording')
        self.assertEqual(backend.session_id, SESSION)
        first.push({'type': 'status', 'kind': 'done', 'insertedChars': None, 'message': None})
        event = backend.poll()
        # Marked as a cancel (review P3: it read as a recognition failure - error cue, red chip,
        # outcome 'failed'); kind and session_level still end it in a controller that ignores it.
        self.assertEqual(event, {'kind': 'error', 'message': CANCELLED, 'session_level': True, 'cancelled': True})
        self.assertTrue(backend.session_error(event))
        self.assertIsNone(backend.session_id)
        self.assertTrue(first.closed)        # its stream stays set until this connection goes
        backend.stop()                       # a pen's stop after the cancel sends nothing
        self.assertNotIn({'type': 'stop'}, first.sent)
        self.assertIsNone(backend.poll())
        backend.start()                      # used to raise '上一段识别尚未结束'
        self.assertEqual(backend.session_id, SESSION2)
        self.assertEqual(self.connections.call_count, 2)

    def test_the_cancel_says_how_it_happens(self):
        # OpenLess's Esc-cancel works in any window while it records: a user whose recording
        # stopped while closing a popup could not tell why from '已取消本段' alone.
        self.assertTrue(CANCELLED.startswith('OpenLess 已取消本段'))
        for words in ('任意窗口', 'Esc', '胶囊'):
            self.assertIn(words, CANCELLED)

    def test_a_completion_still_waits_for_its_result(self):
        sock = Script([started()])
        backend = self.make(sock)
        backend.start()
        sock.push({'type': 'status', 'kind': 'done', 'insertedChars': 4, 'message': None})
        self.assertEqual(backend.poll()['kind'], 'done')
        self.assertEqual(backend.session_id, SESSION)
        sock.push({'type': 'result', 'text': '你好世界'})
        self.assertEqual(backend.poll(), {'type': 'result', 'text': '你好世界'})
        self.assertIsNone(backend.session_id)
        self.assertFalse(sock.closed)
        self.assertEqual(self.typed, [])     # OpenLess inserted it

    def test_a_done_without_a_session_is_passed_through(self):
        sock = Script()
        backend = self.make(sock)
        backend.connect()
        sock.push({'type': 'status', 'kind': 'done', 'insertedChars': None, 'message': None})
        self.assertEqual(backend.poll()['kind'], 'done')
        self.assertFalse(sock.closed)

    def test_a_stale_stream_is_cleared_by_one_reconnect(self):
        # OpenLess refuses set_insert and start on a connection whose stream outlived its session.
        first = Script([stale()], inserts=[stale('remote insert preference cannot change during an active stream')])
        second = Script([started()])
        backend = self.make(first, second)
        with patch('builtins.print'):
            backend.start()
        self.assertEqual(backend.session_id, SESSION)
        self.assertTrue(first.closed)
        self.assertEqual(second.controls(), [{'type': 'set_insert', 'value': True}, {'type': 'start'}])

    def test_a_dropped_connection_is_retried_once_then_busy(self):
        reason = 'remote input connection is no longer active'
        backend = self.make(Script([stale(reason)]), Script([stale(reason)]))
        with patch('builtins.print'), self.assertRaises(BackendBusy) as caught:
            backend.start()
        self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(self.connections.call_count, 2)

    def test_busy_still_takes_any_arguments(self):
        self.assertIsNone(BackendBusy().reason)              # fakes raise it bare
        self.assertEqual(str(BackendBusy('OpenLess 正忙')), 'OpenLess 正忙')

    def test_another_clients_session_is_busy_at_once_and_keeps_its_reason(self):
        sock = Script([{'type': 'busy', 'reason': 'remote input operation failed'}])
        backend = self.make(sock)
        with patch('builtins.print') as printed, self.assertRaises(BackendBusy) as caught:
            backend.start()
        self.assertEqual(caught.exception.reason, 'remote input operation failed')
        self.assertIn('OpenLess 正忙', str(caught.exception))
        self.assertEqual(self.connections.call_count, 1)
        self.assertFalse(sock.closed)
        self.assertIn('remote input operation failed', printed.call_args.args[0])


# -- B38: administrator windows --------------------------------------------------------------
class ElevatedTargetTests(unittest.TestCase):
    def probe(self, own=True, target=True, openless=(False,), foreground=(10, 100)):
        levels = {100: target, **{200 + i: level for i, level in enumerate(openless)}}
        self.asked = []

        def elevated(pid):
            self.asked.append(pid)
            return levels.get(pid)
        return elevated_target(own=lambda: {'elevated': own}, foreground=lambda: foreground,
                               elevated=elevated, openless_pids=lambda: [200 + i for i in range(len(openless))])

    def test_dotvoice_types_when_only_openless_is_below_the_target(self):
        self.assertEqual(self.probe(), 'type')
        self.assertEqual(self.probe(openless=()), 'type')         # OpenLess not found: DotVoice types
        self.assertEqual(self.probe(openless=(None,)), 'type')    # its level unreadable: DotVoice types
        self.assertEqual(self.probe(openless=(False, None)), 'type')

    def test_a_dotvoice_that_is_not_elevated_keeps_the_text(self):
        # Nobody can type there: OpenLess must not try (its paste fallback restores the clipboard).
        self.assertEqual(self.probe(own=False), 'keep')
        self.assertEqual(self.probe(own=False, openless=(False, False)), 'keep')
        # Only when OpenLess is known to be below the window: otherwise it inserts as before.
        self.assertIsNone(self.probe(own=False, openless=()))
        self.assertIsNone(self.probe(own=False, openless=(None,)))
        self.assertIsNone(self.probe(own=False, openless=(True,)))

    def test_openless_keeps_inserting_otherwise(self):
        self.assertIsNone(self.probe(openless=(True,)))           # OpenLess elevated too
        self.assertIsNone(self.probe(openless=(False, True)))
        self.assertIsNone(self.probe(target=False))
        self.assertEqual(self.asked, [100])                       # an ordinary window: one question
        self.assertIsNone(self.probe(target=None))                # target unknown: as before
        self.assertIsNone(self.probe(foreground=(0, 0)))
        self.assertEqual(self.asked, [])                          # no window: nothing is asked

    def test_a_broken_probe_changes_nothing(self):
        def broken():
            raise OSError('access denied')
        self.assertFalse(elevated_target(own=broken))
        self.assertFalse(elevated_target(own=lambda: {'elevated': True}, foreground=broken))

    def test_process_ids_finds_this_process(self):
        name = elevation.process_name(os.getpid())
        self.assertTrue(name)
        self.assertIn(os.getpid(), elevation.process_ids(name.upper()))
        self.assertEqual(elevation.process_ids('no-such-program-dotvoice.exe'), [])


class OpenLessLocalTypingTests(OpenLessCase):
    def run_session(self, text='管理员窗口里的文字', probe=lambda: 'type', typer=None):
        sock = Script([started()])
        backend = self.make(sock, probe=probe, typer=typer)
        backend.insert_text = True
        backend.start()
        sock.push({'type': 'status', 'kind': 'done', 'insertedChars': len(text), 'message': None})
        backend.poll()
        sock.push({'type': 'result', 'text': text})
        return sock, backend, backend.poll()

    def test_openless_inserts_nothing_and_dotvoice_types_the_result(self):
        sock, backend, event = self.run_session()
        self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': False})
        self.assertEqual(self.typed, ['管理员窗口里的文字'])
        self.assertEqual(event, {'type': 'result', 'text': '管理员窗口里的文字'})
        self.assertFalse(backend.local_insert)

    def test_a_result_after_another_window_came_to_the_front_is_kept_not_typed_there(self):
        # Codex final review: OpenLess fixes its target at start; DotVoice typed into whatever
        # window was in front when the result came.
        sock = Script([started()])
        backend = self.make(sock, probe=lambda: 'type')
        front = [100]
        backend.foreground = lambda: (front[0], 1)
        backend.insert_text = True
        backend.start()
        front[0] = 200  # the user switched windows while OpenLess recognised
        sock.push({'type': 'result', 'text': '管理员窗口里的文字'})
        event = backend.poll()
        self.assertEqual(self.typed, [])
        self.assertEqual(event, {'type': 'result', 'text': '管理员窗口里的文字', 'not_typed': 'moved'})
        self.assertIn('窗口已经切走', kept_message(True, True, 'moved'))
        self.assertIn('Ctrl+V', kept_message(True, True, 'moved'))

    def test_an_ordinary_window_is_left_to_openless(self):
        for answer in (None, False, 'other'):
            with self.subTest(answer=answer):
                sock, backend, event = self.run_session(probe=lambda: answer)
                self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': True})
                self.assertEqual(self.typed, [])
                self.assertNotIn('not_typed', event)

    def test_not_elevated_either_openless_inserts_nothing_and_the_text_is_kept(self):
        sock, backend, event = self.run_session(probe=lambda: 'keep')
        self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': False})
        self.assertEqual(self.typed, [])     # DotVoice cannot reach that window either
        self.assertEqual(event, {'type': 'result', 'text': '管理员窗口里的文字', 'not_typed': 'elevated'})
        self.assertIsNone(backend.local_insert)

    def test_a_true_answer_means_type(self):
        sock, backend, event = self.run_session(probe=lambda: True)
        self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': False})
        self.assertEqual(self.typed, ['管理员窗口里的文字'])

    def test_text_that_did_not_go_in_is_kept(self):
        def raising(error):
            def typer(text):
                raise error
            return typer
        for error, reason in ((PartlyTyped('half'), 'partial'), (OSError('UAC'), 'refused'),
                              (ElevatedTarget({}), 'elevated'), (ValueError('bug'), 'refused')):
            with self.subTest(reason=reason):
                event = self.run_session(typer=raising(error))[2]
                self.assertEqual(event['not_typed'], reason)
                self.assertEqual(event['text'], '管理员窗口里的文字')

    def test_notes_and_tests_never_probe_or_type(self):
        asked = []
        sock = Script([started()])
        backend = self.make(sock, probe=lambda: asked.append(1) or 'type')
        backend.insert_text = False
        backend.start()
        sock.push({'type': 'result', 'text': '笔记'})
        backend.poll()
        self.assertEqual(asked, [])
        self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': False})
        self.assertEqual(self.typed, [])

    def test_an_empty_result_or_a_cancel_types_nothing(self):
        self.run_session(text='')
        self.assertEqual(self.typed, [])
        self.assertNotIn('not_typed', self.run_session(text='  ', probe=lambda: 'keep')[2])
        first, second = Script([started()]), Script([started(SESSION2)])
        backend = self.make(first, second, probe=lambda: 'type')
        backend.start()
        backend.cancel()
        self.assertTrue(first.closed, 'a cancelled session keeps nothing of its socket')
        backend.target_probe = lambda: False
        backend.start()                      # on a fresh socket
        second.push({'type': 'result', 'text': '下一段'})
        backend.poll()
        self.assertEqual(self.typed, [])     # the cancelled session's choice did not carry over

    def test_a_raising_probe_leaves_insertion_to_openless(self):
        def broken():
            raise RuntimeError('probe bug')
        sock = self.run_session(probe=broken)[0]
        self.assertEqual(sock.controls()[0], {'type': 'set_insert', 'value': True})
        self.assertEqual(self.typed, [])


class ProbeOptInTests(unittest.TestCase):
    """Review P3: the live probe was the constructor's default, so a backend built without
    arguments (test_notes) read the real foreground window. With an elevated window in front -
    DotVoice's own main window on an elevated install, an admin terminal - it sent set_insert
    false, and a test run from an elevated terminal would have typed into that window."""

    def elevated_window_in_front(self):
        """What the live probe reads says: an elevated window in front, OpenLess below it,
        DotVoice elevated. Returns what was asked or typed from then on."""
        seen = []

        def foreground():
            seen.append('foreground')
            return 10, 4242
        for name, value in (('foreground_window', foreground), ('process_elevated', lambda pid: pid == 4242),
                            ('process_ids', lambda exe: [5151]),
                            ('own_status', lambda: {'elevated': True, 'can_elevate': True})):
            patcher = patch.object(elevation, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch('bridge.fast_insert.type_text', side_effect=lambda text: seen.append(('typed', text)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(elevated_target(), 'type')   # the live probe would act on this window
        seen.clear()
        return seen

    def test_a_backend_built_without_a_probe_never_looks_at_the_window_or_types(self):
        seen = self.elevated_window_in_front()
        sock = Script([started()])
        backend = OpenLessBackend()
        self.assertIsNone(backend.target_probe)
        backend.ws, backend.insert_text = sock, True   # connected already: no pairing file needed
        backend.start()
        self.assertEqual(sock.controls(), [{'type': 'set_insert', 'value': True}, {'type': 'start'}])
        sock.push({'type': 'result', 'text': '你好'})
        self.assertEqual(backend.poll(), {'type': 'result', 'text': '你好'})
        self.assertEqual(seen, [])

    def test_the_core_process_opts_in(self):
        """core_main builds the production backend: without elevated_target there, OpenLess's text
        for an administrator window is lost again (B38). Needs core_main.py to pass
        target_probe=elevated_target - do not restore the live default instead."""
        import core_main

        class Built(Exception):
            pass
        backends = []

        def core(*args, **kwargs):
            backends.append(args[1])
            raise Built()
        with tempfile.TemporaryDirectory() as data, \
                patch.object(sys, 'argv', ['core_main.py', '--smoke', '--data', data]), \
                patch.object(sys, 'stdin', MagicMock()), patch.object(sys, 'stdout', MagicMock()), \
                patch('bridge.core.Core', core), patch('bridge.rpc.RpcServer', MagicMock()), \
                self.assertRaises(Built):
            core_main.main()
        self.assertIsInstance(backends[0], OpenLessBackend)
        self.assertIs(backends[0].target_probe, elevated_target,
                      'core_main.py must build OpenLessBackend(..., target_probe=elevated_target)')


# -- B40: control characters -----------------------------------------------------------------
class ControlCharacterTests(unittest.TestCase):
    def units(self, text):
        return [scan for _, scan, flags in key_events(text) if not flags & KEYEVENTF_KEYUP]

    def test_controls_are_never_typed(self):
        text = 'a\x08b\x1bc\x03d\te\x0bf\x0cg\x7fh\x85i\u2028j\u2029k\x16\x18\x1a\x00l\x9b\x1fm'
        units = self.units(text)
        self.assertFalse([u for u in units if u < 0x20 or 0x7f <= u <= 0x9f or u in (0x2028, 0x2029)], units)
        self.assertEqual(''.join(map(chr, units)), 'abcd e f gh i j kl m')

    def test_line_breaks_stay_spaces(self):
        self.assertEqual(typeable('一\r\n二\r三\n四'), '一 二 三 四')

    def test_cjk_emoji_and_joiners_survive(self):
        family = '\U0001F468‍\U0001F469‍\U0001F467'
        text = f'中文，{family}❤️'
        self.assertEqual(typeable(text), text)
        units = self.units(text)
        self.assertIn(0x200d, units)
        self.assertIn(0xfe0f, units)
        self.assertIn(0xd83d, units)        # surrogate pairs intact
        self.assertEqual(''.join(map(chr, units)).encode('utf-16-le', 'surrogatepass').decode('utf-16-le'), text)

    def test_a_lone_surrogate_is_dropped_not_fatal(self):
        sent = []
        type_text('a\ud83db', sender=sent.extend)
        self.assertEqual([chr(scan) for _, scan, flags in sent if not flags & KEYEVENTF_KEYUP], ['a', 'b'])

    def test_text_of_controls_only_types_nothing(self):
        sent = []
        type_text('\x08\x08\x1b', sender=sent.append)
        self.assertEqual(sent, [])


# -- B41: Tidepool control refusals ---------------------------------------------------------
class FakeReceiver:
    """A loopback HTTP server answering each method with a fixed (status, JSON body)."""

    def __init__(self, root, replies):
        self.replies = replies
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                length = int(self.headers.get('Content-Length') or 0)
                if length:
                    self.rfile.read(length)
                code, body = outer.replies[self.command]
                data = json.dumps(body).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        control = Path(root) / 'control'
        control.mkdir(exist_ok=True)
        (control / 'endpoint.json').write_text(json.dumps({
            'schema': 1, 'url': 'http://127.0.0.1:%d' % self.server.server_port,
            'token': 'a' * 32, 'pid': os.getpid()}), encoding='utf-8')

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TidepoolRefusalTests(unittest.TestCase):
    STATUS = {'ok': True, 'fresh': True, 'control_supported': True, 'enabled': False,
              'cancel_pending': False, 'cancel_error': None, 'receiver_pid': os.getpid()}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        receiver = self.root / 'receiver'
        receiver.mkdir()
        self.source = receiver / 'tidepool_receiver.py'
        self.source.write_text('VERSION = "4.3.4"\n', encoding='utf-8')
        (self.root / 'config.json').write_text(json.dumps({'port': 17876}), encoding='utf-8')

    def owners(self, port):
        return [{'pid': 123, 'exe': r'D:\python\python.exe',
                 'command': f'"D:\\python\\python.exe" -u "{self.source}" --port 17876'}]

    def receiver(self, post=None, get=None):
        fake = FakeReceiver(self.root, {'GET': get or (200, self.STATUS), 'POST': post or (200, {'ok': True})})
        self.addCleanup(fake.close)
        return TidepoolAdapter(self.root, port_probe=self.owners)

    def test_409_and_400_say_why_instead_of_asking_for_an_update(self):
        cases = (
            ((409, {'ok': False, 'error': 'Cancellation not yet confirmed'}), CANCEL_UNCONFIRMED),
            ((409, {'ok': False, 'error': 'USB control busy'}), '正忙'),
            ((409, {'ok': False, 'error': 'USB link unavailable'}), 'USB'),
            ((409, {'ok': False, 'error': 'expired'}), '没有及时处理'),
            ((409, {'ok': False, 'error': 'serial write failed'}), 'serial write failed'),
            ((400, {'ok': False, 'error': 'invalid-or-busy'}), '队列已满'),
            ((500, {'ok': False}), 'HTTP 500'),
        )
        for reply, expected in cases:
            with self.subTest(reply=reply):
                adapter = self.receiver(post=reply)
                with self.assertRaises(TidepoolRefused) as caught:
                    adapter.control('wake')
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('需要更新', str(caught.exception))
                self.assertEqual(caught.exception.code, reply[0])

    def test_only_a_missing_api_asks_for_the_update(self):
        adapter = self.receiver(get=(404, {'ok': False, 'error': 'not-found'}))
        with self.assertRaises(RuntimeError) as caught:
            adapter.control('pause')
        self.assertEqual(str(caught.exception), UPDATE_REQUIRED)
        snapshot = adapter.snapshot()
        self.assertTrue(snapshot['api_upgrade_required'])

    def test_a_refused_token_is_temporary(self):
        adapter = self.receiver(get=(403, {'ok': False, 'error': 'unauthorized'}))
        snapshot = adapter.snapshot()
        self.assertFalse(snapshot['api_upgrade_required'])
        self.assertIn('暂时连不上', snapshot['message'])
        with self.assertRaisesRegex(RuntimeError, '刚重启'):
            adapter.control('pause')

    def test_resume_during_a_pending_or_failed_cancel_says_so_before_posting(self):
        posted = []
        for before, expected in (({'cancel_pending': True}, CANCEL_UNCONFIRMED),
                                 ({'cancel_error': 'fake disconnected'}, CANCEL_FAILED)):
            states = iter([{**self.STATUS, **before}])

            def request(method, route, payload=None):
                if method == 'POST':
                    posted.append(payload)
                return next(states)
            with self.subTest(before=before), self.assertRaises(RuntimeError) as caught:
                TidepoolAdapter(self.root, request=request).control('resume')
            self.assertEqual(str(caught.exception), expected)
        self.assertEqual(posted, [])

    def test_the_resume_refusals_name_buttons_the_device_page_has(self):
        # Review P3: every quoted step must be one of the device page's Tidepool buttons
        # (0.14: “恢复收音” and “暂停收音”, both always shown).
        page = Path(__file__).resolve().parents[1] / 'shell' / 'src' / 'pages' / 'DevicesPage.tsx'
        if not page.is_file():
            self.skipTest('the frontend sources are not included')
        source, labels = page.read_text(encoding='utf-8'), {}
        for match in re.finditer(r"run\(\s*'(\w+)'", source):   # a button's onClick={() => run('resume', ...)}
            end = source.find('</button>', match.end())
            tag_end = source.find('>', match.end(), end)        # the end of that button's opening tag
            if 0 <= tag_end < end:
                labels[match.group(1)] = re.sub(r'<[^>]*>', '', source[tag_end + 1:end]).strip()
        self.assertTrue(labels.get('resume'), labels)
        for message in (CANCEL_FAILED, CANCEL_UNCONFIRMED):
            with self.subTest(message=message):
                named = re.findall(r'“([^”]+)”', message)
                self.assertIn(labels['resume'], named)
                self.assertLessEqual(set(named), set(labels.values()))

    def test_the_real_receiver_refusal_reads_as_unconfirmed_cancel(self):
        project = Path(__file__).resolve().parents[1]
        path = project / 'integrations' / 'tidepool' / 'receiver' / 'tidepool_control.py'
        if not path.is_file():
            self.skipTest('Tidepool receiver integration source is not included')
        spec = importlib.util.spec_from_file_location('tidepool_control_refusal_test', path)
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        server = api.ControlServer(self.root / 'control' / 'endpoint.json')
        state = {'receiver_pid': os.getpid(), 'receiver_running': True, 'control_supported': True,
                 'enabled': False, 'cancel_pending': False, 'cancel_generation': 1}
        server.publish(state)
        server.start()
        stopped = threading.Event()

        def apply(request):   # the cancel finished between our status read and the POST
            request.finish(False, error='Cancellation not yet confirmed')

        def pump():
            while not stopped.wait(0.01):
                server.drain(apply)
                server.publish(state)
        thread = threading.Thread(target=pump)
        thread.start()
        try:
            with self.assertRaises(TidepoolRefused) as caught:
                TidepoolAdapter(self.root).control('resume')
        finally:
            stopped.set()
            thread.join(1)
            server.close()
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(str(caught.exception), CANCEL_UNCONFIRMED)

    def test_message_table(self):
        self.assertEqual(refusal_message(404, None), UPDATE_REQUIRED)
        self.assertIn('不支持该操作', refusal_message(409, 'Action not allowed'))
        self.assertIn('拒绝了该操作', refusal_message(409, None))
        self.assertLessEqual(len(refusal_message(409, 'x' * 500)), 120)


# -- PowerShell by full path (WP4's request) ------------------------------------------------
class PowerShellPathTests(unittest.TestCase):
    def test_the_udp_probe_never_runs_a_bare_powershell(self):
        with patch('bridge.tidepool.subprocess.run') as run, patch('bridge.tidepool.udp_port_taken', return_value=True):
            run.return_value = MagicMock(stdout='[]')
            self.assertEqual(probe_udp_owner(17876), [])
        program = run.call_args.args[0][0]
        self.assertEqual(program, powershell_exe())
        self.assertTrue(ntpath.isabs(program), program)
        self.assertTrue(program.lower().endswith(r'\system32\windowspowershell\v1.0\powershell.exe'), program)
        self.assertTrue(os.path.isfile(program), program)

    def test_falls_back_to_the_windows_folder(self):
        kernel32 = ctypes.windll.kernel32

        def windows(buffer, size):
            buffer.value = r'C:\Windows'
            return len(buffer.value)
        with patch.object(kernel32, 'GetSystemDirectoryW', side_effect=lambda buffer, size: 0), \
                patch.object(kernel32, 'GetWindowsDirectoryW', side_effect=windows):
            self.assertEqual(powershell_exe(), r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')
            with patch.object(kernel32, 'GetWindowsDirectoryW', side_effect=lambda buffer, size: 0):
                with self.assertRaises(OSError):
                    powershell_exe()

    def test_an_unknown_system_folder_reads_as_unverifiable(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / 'receiver').mkdir()
        (root / 'receiver' / 'tidepool_receiver.py').write_text('VERSION = "4.3.4"\n', encoding='utf-8')
        (root / 'config.json').write_text(json.dumps({'port': 17876}), encoding='utf-8')

        def unreachable(method, route, payload=None):
            raise RuntimeError('offline') from ConnectionRefusedError()
        with patch.object(tidepool, 'powershell_exe', side_effect=OSError('no system folder')), \
                patch.object(tidepool, 'udp_port_taken', return_value=True):   # as with a receiver on this PC
            snapshot = TidepoolAdapter(root, request=unreachable).snapshot()
        self.assertEqual(snapshot['message'], '无法核实接收器进程；设备状态保持未知')


# -- OpenLess pairing ------------------------------------------------------------------------
class PairingReplyTests(OpenLessCase):
    def connect(self, reply):
        class Refusing(Script):
            def send(self, data, **options):
                self.sent.append(json.loads(data))
                self.push(reply)
        sock = Refusing()
        backend = self.make(sock)
        with self.assertRaises(RuntimeError) as caught:
            backend.connect()
        self.assertTrue(sock.closed)
        self.assertIsNone(backend.ws)
        return str(caught.exception)

    def test_locked_says_pairing_is_paused(self):
        message = self.connect({'type': 'auth', 'ok': False, 'reason': 'locked'})
        self.assertIn('暂停了配对', message)
        self.assertIn('自动重试', message)

    def test_a_wrong_pin_is_still_an_auth_failure(self):
        self.assertIn('认证失败', self.connect({'type': 'auth', 'ok': False, 'reason': 'bad-pin'}))
        self.assertIn('认证失败', self.connect({'type': 'auth', 'ok': False}))


class LateEventTests(OpenLessCase):
    def test_a_late_result_or_partial_of_an_ended_session_never_reaches_the_controller(self):
        # Codex final review: after a cancel or a failure the controller may already run the next
        # recording; a late result of the old one must not be typed as the new one's.
        first, second = Script([started()]), Script([started(SESSION2)])
        backend = self.make(first, second)
        backend.start()
        backend.cancel()                                   # this session is over here...
        first.push({'type': 'partial', 'text': '旧的', 'offset': 0})
        first.push({'type': 'result', 'text': '旧的结果'})
        self.assertTrue(first.closed, '...and so is its socket: its late answers are never read')
        self.assertIsNone(backend.poll())                  # reconnects
        self.assertIs(backend.ws, second)
        backend.start()
        second.push({'type': 'result', 'text': '新的结果'})
        self.assertEqual(backend.poll()['text'], '新的结果', 'the running session still gets its own')
        # And whatever arrives with no session on the socket is dropped, never handed over.
        self.assertIsNone(backend._session_event({'type': 'result', 'text': '迟到'}))
        self.assertIsNone(backend._session_event({'type': 'partial', 'text': '迟到', 'offset': 0}))


if __name__ == '__main__':
    unittest.main()
