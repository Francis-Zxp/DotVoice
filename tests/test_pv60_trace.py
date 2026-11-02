"""bridge.pv60_trace: a bounded, thread-safe ring buffer flushed atomically (temp folders only)."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from bridge.pv60_trace import HEADER, PV60Trace


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'runtime' / 'pv60-trace.txt'
        self.clock = Clock()

    def trace(self, **kwargs):
        return PV60Trace(self.path, version='0.11.8', clock=self.clock, **kwargs)

    def test_only_the_newest_lines_are_kept(self):
        trace = self.trace()
        for i in range(2500):
            trace.write('line %d' % i)
        lines = trace.text().splitlines()
        self.assertEqual(len(lines), 2000)
        self.assertTrue(lines[0].endswith('line 500') and lines[-1].endswith('line 2499'))

    def test_the_file_stays_under_its_byte_cap_with_the_newest_lines(self):
        trace = self.trace(max_bytes=2000)
        for i in range(200):
            trace.write('report %03d ' % i + 'ab' * 20)
        self.assertTrue(trace.flush(force=True))
        data = self.path.read_bytes()
        self.assertLessEqual(len(data), 2000)
        text = data.decode('utf-8')
        self.assertTrue(text.startswith(HEADER))
        self.assertIn('report 199', text)
        self.assertNotIn('report 000', text)

    def test_identical_reports_share_a_line_and_a_rolling_key_replaces_its_line(self):
        trace = self.trace()
        for _ in range(3):
            trace.rx(bytes.fromhex('0b305800101701'), 'key 17 down')
        trace.rx(bytes.fromhex('0b305800101700'), 'key 17 up')
        trace.write('keepalive 1', key=('keepalive', 1))
        trace.write('keepalive 2', key=('keepalive', 1))
        trace.write('keepalive 3', key=('keepalive', 2))
        lines = trace.text().splitlines()
        self.assertEqual(len(lines), 4, lines)
        self.assertIn('rx 0b 30 58 00 10 17 01 (key 17 down) ×3 (last ', lines[0])
        self.assertIn('rx 0b 30 58 00 10 17 00 (key 17 up)', lines[1])
        self.assertTrue(lines[2].endswith('keepalive 2') and lines[3].endswith('keepalive 3'))

    def test_session_header_names_the_version_and_lines_stay_single(self):
        trace = self.trace()
        trace.begin()
        trace.write('error: a\nb\r\nc')
        lines = trace.text().splitlines()
        self.assertIn('=== 会话开始 · DotVoice 0.11.8 · ', lines[0])
        self.assertTrue(lines[1].endswith('error: a | b  | c'), lines[1])

    def test_periodic_flushes_wait_five_seconds_forced_ones_do_not(self):
        trace = self.trace()
        self.assertFalse(trace.flush(), 'nothing to write yet')
        trace.write('one')
        self.assertTrue(trace.flush())
        trace.write('two')
        self.clock.now += 1
        self.assertFalse(trace.flush(), 'at most every 5 s')
        self.assertNotIn('two', self.path.read_text(encoding='utf-8'))
        self.clock.now += 4
        self.assertTrue(trace.flush())
        self.assertIn('two', self.path.read_text(encoding='utf-8'))
        trace.write('three')
        self.assertTrue(trace.flush(force=True), 'the end of a session or an error')
        self.assertFalse(trace.flush(force=True), 'unchanged: no rewrite')

    def test_a_line_that_only_rolls_on_reaches_the_file_every_five_minutes(self):
        # The keepalive summary is rewritten with every ping: rewriting the file every 5 s for it
        # would write gigabytes a day while the voice stays armed.
        trace = self.trace()
        trace.write('ready')
        trace.rx(bytes.fromhex('0b0000007c01'))
        self.assertTrue(trace.flush())
        for n in range(60):
            self.clock.now += 6
            trace.rx(bytes.fromhex('0b0000007c01'))  # the same report again: its count rolls on
            if self.clock.now - 1000.0 < 300:
                self.assertFalse(trace.flush(), 'only a count changed at %.0f s' % (self.clock.now - 1000))
        self.assertTrue(trace.flush(), 'after five minutes it is written')
        for n in range(60):
            self.clock.now += 6
            trace.write('keepalive ×%d' % n, key=('keepalive', 1))
            if self.clock.now - 1360.0 < 300:
                self.assertFalse(trace.flush(), 'only the summary changed at %.0f s' % (self.clock.now - 1360))
        self.assertTrue(trace.flush(), 'after five minutes the summary is written')
        trace.write('voice key down')  # a new line: within five seconds as before
        self.clock.now += 5
        self.assertTrue(trace.flush())
        self.assertIn('voice key down', self.path.read_text(encoding='utf-8'))

    def test_a_failed_write_is_retried_and_leaves_no_partial_file(self):
        trace = self.trace()
        trace.write('one')
        with patch.object(Path, 'replace', side_effect=OSError('locked')):
            self.assertFalse(trace.flush(force=True))
        self.assertFalse(self.path.exists())
        self.assertTrue(trace.flush(force=True), 'still dirty: written next time')
        self.assertIn('one', self.path.read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ['pv60-trace.txt'])

    def test_without_a_path_nothing_is_written(self):
        trace = PV60Trace()
        trace.write('one')
        self.assertFalse(trace.flush(force=True))

    def test_writers_and_flushes_from_several_threads(self):
        trace = self.trace(every=0)
        errors = []

        def write(n):
            try:
                for i in range(400):
                    trace.write('thread %d line %d' % (n, i))
                    trace.rx(bytes([n, i % 3]))
            except Exception as error:  # pragma: no cover - the failure being tested for
                errors.append(error)

        def flush():
            for _ in range(50):
                trace.flush()

        threads = [threading.Thread(target=write, args=(n,)) for n in range(6)] + [threading.Thread(target=flush)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(trace.text().splitlines()), 2000)
        trace.flush(force=True)
        self.assertEqual(len(self.path.read_text(encoding='utf-8').splitlines()), 2001)  # + the header


if __name__ == '__main__':
    unittest.main()
