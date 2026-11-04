"""Start/reply races. No real socket, recording, or text injection."""
import time
import unittest
from unittest.mock import patch

from bridge.engines.cloud import CloudBackend

try:
    from .test_wp3_engines import OpenLessCase, Script, started
except ImportError:
    from test_wp3_engines import OpenLessCase, Script, started


class StartTargetTests(OpenLessCase):
    def test_switching_windows_while_start_is_acknowledged_does_not_retarget_text(self):
        front = [100]
        socket = Script([started()])
        backend = self.make(socket, probe=lambda: 'type')
        backend.foreground = lambda: (front[0], 1)
        receive = socket.recv

        def recv():
            value = receive()
            if '"started"' in value:
                front[0] = 200
            return value

        socket.recv = recv
        backend.start()
        socket.push({'type': 'result', 'text': '原窗口的文字'})
        result = backend.poll()
        self.assertEqual(self.typed, [])
        self.assertEqual(result.get('not_typed'), 'moved')


class CallbackASR:
    name = '测试识别'
    source = 'fake'

    def check(self):
        pass

    def session(self, emit):
        self.emit = emit
        self.stats = {'connected': None}
        self.cancelled = False
        return self

    def start(self):
        pass

    def feed(self, pcm):
        pass

    def finish(self):
        pass

    def cancel(self):
        self.cancelled = True


class InlineThread:
    """Run only cloud-finish synchronously so a late insertion is deterministic."""
    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class WatchdogCompletionTests(unittest.TestCase):
    def backend(self):
        self.asr, self.typed = CallbackASR(), []
        backend = CloudBackend(self.asr, inserter=self.typed.append)
        self.addCleanup(backend.close)
        backend.start()
        backend.stop()
        backend.job.stopped_at = time.monotonic() - 1000
        return backend

    def test_a_final_already_dispatched_when_timeout_cancels_cannot_type_later(self):
        backend = self.backend()
        # StreamSession._deliver marks ended before invoking its callback outside its lock.
        # A callback paused at that point can still enter _on_asr after session.cancel().
        backend._watchdog()
        with patch('bridge.engines.cloud.threading.Thread', InlineThread):
            self.asr.emit({'type': 'final', 'text': '超时后不应该输入'})
        self.assertEqual(self.typed, [])
        event = backend.poll()
        self.assertEqual(event.get('kind'), 'error')
        self.assertIsNone(backend.poll())

    def test_a_claimed_final_wins_over_watchdog_while_polish_is_pending(self):
        backend = self.backend()
        workers = []

        class HeldThread(InlineThread):
            def start(self):
                workers.append(self)

        with patch('bridge.engines.cloud.threading.Thread', HeldThread):
            self.asr.emit({'type': 'final', 'text': '按时完成的文字'})
        backend._watchdog()
        self.assertFalse(self.asr.cancelled)
        self.assertEqual(len(workers), 1)
        workers[0].target(*workers[0].args)
        self.assertEqual(self.typed, ['按时完成的文字'])
        self.assertEqual(backend.poll()['type'], 'partial')
        self.assertEqual(backend.poll()['type'], 'result')

    def test_a_final_claimed_during_the_timeout_check_is_not_failed(self):
        backend = self.backend()
        workers = []
        asr = self.asr

        class HeldThread(InlineThread):
            def start(self):
                workers.append(self)

        class ArrivingStats(dict):
            def get(self, key, default=None):
                # The watchdog already saw transcribed=False; the ASR finishes now.
                asr.emit({'type': 'final', 'text': '最后一刻完成的文字'})
                return super().get(key, default)

        self.asr.stats = ArrivingStats(connected=None)
        with patch('bridge.engines.cloud.threading.Thread', HeldThread):
            backend._watchdog()
        self.assertFalse(self.asr.cancelled)
        self.assertEqual(len(workers), 1)
        workers[0].target(*workers[0].args)
        self.assertEqual(self.typed, ['最后一刻完成的文字'])
        self.assertEqual(backend.poll()['type'], 'partial')
        self.assertEqual(backend.poll()['type'], 'result')


if __name__ == '__main__':
    unittest.main()
