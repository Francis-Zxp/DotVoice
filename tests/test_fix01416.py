"""0.14.16, the OpenLess path: audio that piled up while OpenLess was starting goes out at once, a
peer that stops reading for a moment loses nothing, a note that breaks off keeps its words, and a
cancel does not wait for a slow start."""
import json
import tempfile
import threading
import time
import unittest

import websocket

from bridge.backend import POLL_WAIT, OpenLessBackend
from bridge.controller import Controller
from bridge.engines import volc
from core_fakes import make_core
from test_bridge import FakeBackend, FakeCapture, wait_for
from test_engines import server_response

SESSION = '00000000-0000-0000-0000-000000000001'


class Socket:
    """send() times out unless it may wait a second; recv() has nothing to say."""
    def __init__(self):
        self.timeout, self.sent, self.closed = POLL_WAIT, [], False

    def settimeout(self, timeout):
        self.timeout = timeout

    def send(self, data, **options):
        if self.timeout < 1 and not isinstance(data, str):
            raise websocket.WebSocketTimeoutException('timed out')
        self.sent.append((data, self.timeout))

    def recv(self):
        time.sleep(.005)
        raise websocket.WebSocketTimeoutException('timed out')

    def close(self, timeout=None):
        self.closed = True


def backend(session=None):
    made = OpenLessBackend()
    made.ws, made.session_id, made.last_ping = Socket(), session, time.monotonic()
    made.connect = lambda: None
    return made


class OpenLessTests(unittest.TestCase):
    def test_audio_heard_while_openless_was_starting_is_sent_before_any_look_for_an_answer(self):
        # A look takes up to 31 ms per 50 ms of audio: 8.5 s of it made the text 8.9 s late.
        engine, looks = FakeBackend(), []
        engine.gate = threading.Event()
        control = Controller(lambda *e: None, engine, FakeCapture)
        try:
            control.command('arm'); wait_for(lambda: control.phase == 'idle')
            control.command('start'); wait_for(lambda: control.phase == 'starting')
            for _ in range(60):
                control.commands.put(('pcm', (control.generation, b'\1\0' * 800, time.monotonic())))
            engine.poll = lambda: looks.append(control.commands.qsize())
            engine.gate.set()
            wait_for(lambda: sum(call[0] == 'pcm' for call in engine.calls if isinstance(call, tuple)) >= 60)
            self.assertLessEqual(len([left for left in looks if left]), 1, 'looked for answers with audio waiting')
        finally:
            control.close()

    def test_a_peer_that_stops_reading_for_a_moment_does_not_end_the_recording(self):
        engine = backend(SESSION)
        engine.feed(b'\0\0' * 800)
        self.assertEqual(engine.ws.timeout, POLL_WAIT, 'the looks for an answer stay short')
        engine.stop()
        socket = engine.ws
        engine.cancel()
        self.assertLess(socket.sent[-1][1], 1, 'a cancel never waits for it')

    def test_a_cancel_ends_the_wait_for_a_slow_start(self):
        engine = backend()
        socket = engine.ws
        threading.Timer(.1, engine.revoke).start()
        began = time.monotonic()
        engine.start()
        self.assertLess(time.monotonic() - began, 2)
        self.assertIsNone(engine.session_id)
        self.assertEqual((json.loads(socket.sent[-1][0]), socket.closed), ({'type': 'cancel'}, True))


class BrokenNoteTests(unittest.TestCase):
    def record(self, mode, ending):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        engine, events = FakeBackend(), []
        core = make_core(folder.name, engine, events=events)
        self.addCleanup(core.close)
        control = core.controller
        core.set_mode(mode)
        control.command('arm'); wait_for(lambda: control.phase == 'idle')
        control.command('start'); wait_for(lambda: control.phase == 'recording')
        engine.incoming.put({'type': 'partial', 'text': '样本量是一百二十', 'offset': 0})
        wait_for(lambda: control.remote_text)
        engine.incoming.put(ending)
        wait_for(lambda: control.phase in ('error', 'idle'))
        return [note['text'] for note in core.notes_store.list()['items']]

    def test_a_note_that_breaks_off_keeps_the_words_already_shown(self):
        self.assertEqual(self.record('notes', {'kind': 'error', 'message': 'OpenLess 连接中断'}), ['样本量是一百二十'])

    def test_in_input_mode_openless_may_still_type_them_so_nothing_is_kept_twice(self):
        self.assertEqual(self.record('input', {'kind': 'error', 'message': 'OpenLess 连接中断'}), [])


class DoubaoTests(unittest.TestCase):
    def test_a_last_frame_without_a_result_keeps_what_was_heard(self):
        events = []
        session = volc.VolcSession(volc.VolcASR(api_key='test'), events.append)
        session.on_binary(None, server_response({'result': {'text': '你好世界'}}, 1))
        session.on_binary(None, server_response({'audio_info': {'duration': 900}}, -2, last=True))
        self.assertEqual([e['text'] for e in events if e['type'] == 'final'], ['你好世界'])


if __name__ == '__main__':
    unittest.main()
