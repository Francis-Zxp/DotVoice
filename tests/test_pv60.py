"""Protocol/lifecycle regression tests. Fake HID only; no device/audio access."""
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bridge import pv60
from bridge.pv60_trace import PV60Trace


DEVICE = dict(vendor_id=0x0611, product_id=0x3001, interface_number=5,
              usage_page=0xFF00, usage=1, path=b"fake-pv60")
DOWN = bytes.fromhex("0b305800101701")
UP = bytes.fromhex("0b305800101700")


class FakeHid:
    def __init__(self, acknowledge=True, before_ack=()):
        self.incoming = queue.Queue()
        self.writes = []
        self.closed = False
        self.acknowledge = acknowledge
        self.before_ack = before_ack
        self.fail_write = False
        self.fail_read = False
        self.short_write = False

    def write(self, report):
        if self.closed or self.fail_write:
            raise OSError("fake disconnected")
        self.writes.append(report)
        if self.short_write:
            return len(report) - 1
        if self.acknowledge:
            if report[:9] == bytes.fromhex("000600000000020501"):
                for data in self.before_ack:
                    self.incoming.put(data)
                self.incoming.put(pv60.DYNAMIC_ACK)
            elif report == pv60.SESSION_PING:
                self.incoming.put(pv60.SESSION_ACK)
            elif report == pv60.MIC_ON:
                self.incoming.put(pv60.MIC_ACK)
        return len(report)

    def read(self, size, timeout_ms):
        if self.closed or self.fail_read:
            raise OSError("fake read disconnected")
        try:
            return self.incoming.get(timeout=timeout_ms / 1000)
        except queue.Empty:
            return b""

    def close(self):
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_known_challenge_from_upstream_fixture(self):
        report = pv60.dynamic_report(1_700_000_000)
        self.assertEqual(len(report), 33)
        self.assertEqual(report[:14].hex(), "0006000000000205013b03042e6f")
        self.assertEqual(report[14:], bytes(19))

    def test_enumeration_strict_read_only(self):
        candidates = [DEVICE]
        for field in ("vendor_id", "product_id", "interface_number", "usage_page"):
            candidates.append(dict(DEVICE, **{field: 0}))
        candidates.append(dict(DEVICE, usage_page=1, usage=2))
        class HidModule:
            @staticmethod
            def enumerate(vid, pid):
                self.assertEqual((vid, pid), (0x0611, 0x3001))
                return candidates
        self.assertEqual(pv60.list_devices(HidModule), [DEVICE])

    def test_voice_report_rejects_short_unknown_and_page_events(self):
        self.assertTrue(pv60.voice_button(DOWN))
        self.assertFalse(pv60.voice_button(UP))
        for report in (b"", DOWN[:6], bytes.fromhex("0b305800101702"),
                       bytes.fromhex("0b305800101301"),
                       bytes.fromhex("0b305800101401"),
                       bytes.fromhex("0b305800111701"),   # not a key event (byte 4)
                       bytes.fromhex("0b3058000d1701"),
                       bytes.fromhex("0a01004cff7400")):
            self.assertIsNone(pv60.voice_button(report), report)


class SessionHelpers:
    def setUp(self):
        self.patches = [patch.object(pv60, name, value) for name, value in (
            ("WARMUP_SECONDS", 0.03), ("OPEN_DELAY_SECONDS", 0),
            ("ACK_SECONDS", 0.08), ("KEEPALIVE_SECONDS", 0.025))]
        for item in self.patches:
            item.start()
        self.sessions = []

    def tearDown(self):
        for session in self.sessions:
            session.close()
            if session.thread:
                session.thread.join(2)  # its last trace flush, before the folder is removed
        for item in reversed(self.patches):
            item.stop()

    def make_session(self, fake=None, device=None):
        fake = fake or FakeHid()
        buttons, errors = [], []
        # The controller's arbitration entry; answering nothing switches no microphone.
        session = pv60.PV60Session(lambda down, at: buttons.append(down), errors.append,
                                   lambda: (device or DEVICE, fake))
        self.sessions.append(session)
        return session, fake, buttons, errors

    def wait_for(self, condition):
        end = time.monotonic() + 1
        while not condition() and time.monotonic() < end:
            time.sleep(0.005)
        self.assertTrue(condition())


class SessionTests(SessionHelpers, unittest.TestCase):
    def test_handshake_discards_buttons_and_leaves_the_microphone_off(self):
        session, fake, buttons, errors = self.make_session(FakeHid(before_ack=(DOWN, UP)))
        session.start()
        self.assertEqual(buttons, [])
        self.assertEqual(fake.writes[-1], pv60.MIC_OFF, 'the handshake ends switching the pen microphone off')
        self.wait_for(lambda: fake.writes.count(pv60.SESSION_PING) >= 12)
        self.assertNotIn(pv60.MIC_ON, fake.writes, 'no ON before a voice key press')
        self.assertNotIn(pv60.MIC_REFRESH, fake.writes, 'the keepalive never refreshes the microphone')
        self.assertEqual(errors, [])

    def test_duplicate_and_malformed_reports_do_not_create_extra_edges(self):
        session, fake, buttons, _ = self.make_session()
        session.start()
        for report in (UP, DOWN, DOWN, DOWN[:6], bytes.fromhex("0b305800101401"),
                       UP, UP, DOWN, UP):
            fake.incoming.put(report)
        self.wait_for(lambda: len(buttons) == 4)
        self.assertEqual(buttons, [True, False, True, False])

    def test_other_keys_reach_on_key_without_touching_voice_edges(self):
        session, fake, buttons, _ = self.make_session()
        keys = []
        session.on_key = lambda code, down: keys.append((code, down))
        session.start()
        for report in (bytes.fromhex("0b305800101301"), bytes.fromhex("0b305800101301"),
                       bytes.fromhex("0b305800101300"), bytes.fromhex("0b305800101400"), DOWN):
            fake.incoming.put(report)
        self.wait_for(lambda: buttons == [True])
        self.assertEqual(keys, [(0x13, True), (0x13, False)])
        self.assertEqual(pv60.parse_key(bytes.fromhex("0b305800101401")), (0x14, True))

    def test_wrong_interface_is_closed_before_first_write(self):
        session, fake, _, _ = self.make_session(device=dict(DEVICE, usage_page=1))
        with self.assertRaisesRegex(RuntimeError, "非 PV60"):
            session.start()
        self.assertEqual(fake.writes, [])
        self.assertTrue(fake.closed)

    def test_missing_ack_fails_closed_without_mic_on(self):
        session, fake, _, errors = self.make_session(FakeHid(acknowledge=False))
        with self.assertRaisesRegex(RuntimeError, "未收到确认"):
            session.start()
        self.assertTrue(fake.closed)
        self.assertNotIn(pv60.MIC_ON, fake.writes)
        self.assertEqual(len(errors), 1)

    def test_partial_write_is_failure(self):
        fake = FakeHid()
        fake.short_write = True
        session, _, _, _ = self.make_session(fake)
        with self.assertRaisesRegex(RuntimeError, "PV60 接收器写入失败"):
            session.start()
        self.assertTrue(fake.closed)

    def test_keepalive_stops_on_close_and_no_reconnect(self):
        session, fake, _, errors = self.make_session()
        session.start()
        self.wait_for(lambda: fake.writes.count(pv60.SESSION_PING) >= 3)
        session.close()
        self.assertEqual(fake.writes[-1], pv60.MIC_OFF, 'one bounded OFF before the handle goes')
        count = len(fake.writes)
        session.mic_on(1)
        time.sleep(0.07)
        self.assertEqual(len(fake.writes), count)
        self.assertTrue(fake.closed)
        self.assertFalse(session.thread.is_alive())
        self.assertEqual(errors, [])

    def test_transport_read_failure_closes_and_reports_once(self):
        session, fake, _, errors = self.make_session()
        session.start()
        fake.fail_read = True
        self.wait_for(lambda: session.stopped.is_set())
        session.close()
        self.assertTrue(fake.closed)
        self.assertEqual(len(errors), 1)

    def test_a_failed_write_ends_the_session_and_is_reported_once(self):
        session, fake, _, errors = self.make_session()
        session.start()
        fake.fail_write = True
        session.mic_on(1)
        self.wait_for(lambda: session.stopped.is_set())
        session.close()
        self.assertTrue(fake.closed)
        self.assertEqual(errors, [pv60.WRITE_FAILED])

    def test_close_interrupts_pending_handshake(self):
        fake = FakeHid(acknowledge=False)
        session, _, buttons, _ = self.make_session(fake)
        errors = []
        def start():
            try:
                session.start()
            except RuntimeError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=start)
        thread.start()
        self.wait_for(lambda: bool(fake.writes))
        session.close()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(fake.closed)
        self.assertEqual(buttons, [])
        self.assertTrue(errors)


class FrameTests(unittest.TestCase):
    """Relaxed key frames and best-effort decoding (gxsj notes write frames with the report id 00)."""

    def test_key_frames_match_on_category_and_event_bytes_only(self):
        for frame in ("0b305800101701", "0b886000101701", "0b000000101701", "000b886000101701"):
            self.assertEqual(pv60.parse_key(bytes.fromhex(frame)), (0x17, True), frame)
        self.assertEqual(pv60.parse_key(bytes.fromhex("0b886000101400" + "00" * 25)), (0x14, False))
        for frame in ("0b8860001017", "0b886000101702", "0b886000111701", "0a886000101701", "00886000101701"):
            self.assertIsNone(pv60.parse_key(bytes.fromhex(frame)), frame)

    def test_decode_names_known_events_and_keeps_unknown_ones_visible(self):
        cases = {
            "0b0000007b770d": "battery mV=3447 ≈32%",
            "000b0000007be00d": "battery mV=3552 ≈41%",
            "0b8860000b018860": "拿起",
            "0b8860000b008860": "放下",
            "0b886000100d01": "key 0d down 语音键长按（飞鼠）",
            "0b305800101700": "key 17 up 语音键",
            "0b886000990101": "unparsed",
            "0b000000060302": "low-battery 06/03 status=2 严重低电",
            "018860000006031001": "low-battery 06/03 status=1 低电",
            "0188600000031811": "keepalive reply id=88 60 status=11",
            "0100000000031801": "keepalive reply id=00 00 status=01",
            "0600000000080410": "",
            "060000000008041000": "audio switch reply 10 00",
        }
        for frame, meaning in cases.items():
            self.assertEqual(pv60.decode(bytes.fromhex(frame)), meaning, frame)
        self.assertEqual((pv60.battery_percent(3000), pv60.battery_percent(4300)), (0, 100))
        self.assertIsNone(pv60.voltage(bytes.fromhex("0b8860007b770d")), "a voltage event has no session id")


class DescribedHid(FakeHid):
    """hidapi 0.14+ with strings, a report descriptor and error()."""
    def get_manufacturer_string(self):
        return "Ai Pointer"

    def get_product_string(self):
        return "Ai Pointer"

    def get_report_descriptor(self):
        return [0x06, 0x00, 0xFF, 0x09]

    def error(self):
        return "fake write error"


class PaddedHid(FakeHid):
    """hidapi on Windows pads writes to the device's output report length."""
    def write(self, report):
        return super().write(report) + 32


class NegativeHid(DescribedHid):
    def write(self, report):
        super().write(report)
        return -1


class TracedSessionTests(SessionHelpers, unittest.TestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "runtime" / "pv60-trace.txt"
        self.trace = PV60Trace(self.path, version="9.9.9")

    def make_traced(self, fake=None, factory=None):
        fake = fake or FakeHid()
        buttons, errors = [], []
        session = pv60.PV60Session(lambda down, at: buttons.append(down), errors.append,
                                   factory or (lambda: (DEVICE, fake)), trace=self.trace)
        self.sessions.append(session)
        return session, fake, buttons, errors

    def test_trace_records_device_handshake_microphone_and_close(self):
        session, fake, _, _ = self.make_traced(DescribedHid())
        session.start()
        session.mic_on(5)
        self.wait_for(lambda: "ON written #5 (queued," in self.trace.text())
        session.mic_off(5, "cutoff")
        self.wait_for(lambda: "OFF written #5 (cutoff" in self.trace.text())
        session.close("pause")
        session.thread.join(2)  # close() returns once the handle is released; the file comes last
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# PV60"), text[:40])
        for want in ("=== 会话开始 · DotVoice 9.9.9", "manufacturer: Ai Pointer", "product: Ai Pointer",
                     "report descriptor: 4 bytes 06 00 ff 09", "tx 00 06 00 00 00 00 02 05 01",
                     "ret=33", "ack dynamic ok in", "ack session ok in",
                     "OFF written #- (handshake", "ready", "the pen microphone stays off",
                     "audio switch reply 10 01 · reply to ON #5", "OFF requested #5 (cutoff)",
                     "OFF written #5 (cutoff", "ON resend #5 +300 ms cancelled (OFF)",
                     "OFF written #- (close: pause", "close: pause", "keepalive max interval",
                     "last reply 00 00 / 01"):
            self.assertIn(want, text)
        self.assertNotIn("ack mic", text)
        lines = text.splitlines()
        first_write = next(i for i, line in enumerate(lines) if " tx " in line)
        self.assertLess(next(i for i, line in enumerate(lines) if "report descriptor" in line), first_write,
                        "the device is described before the first write")

    def test_plain_hidapi_without_strings_is_noted_not_fatal(self):
        session, _, _, _ = self.make_traced()
        session.start()
        self.assertIn("manufacturer: unavailable (AttributeError)", self.trace.text())

    def test_padded_write_lengths_succeed_while_short_and_negative_ones_fail(self):
        session, _, _, _ = self.make_traced(PaddedHid())
        session.start()
        self.assertIn("ret=65", self.trace.text())
        session.close()
        failing, _, _, errors = self.make_traced(NegativeHid())
        with self.assertRaisesRegex(RuntimeError, "PV60 接收器写入失败"):
            failing.start()
        self.assertIn("FAILED error()='fake write error'", self.trace.text())
        self.assertEqual(errors, [pv60.WRITE_FAILED])

    def test_steady_keepalive_is_one_rolling_line_with_its_interval(self):
        session, fake, _, _ = self.make_traced()
        session.start()
        self.wait_for(lambda: session.ticks >= 25)
        lines = self.trace.text().splitlines()
        ready = next(i for i, line in enumerate(lines) if " ready " in line)
        after = lines[ready + 1:]
        self.assertEqual(len([line for line in after if "keepalive since" in line]), 1, after)
        summary = next(line for line in after if "keepalive since" in line)
        for want in ("ping ×", "ret 33", "ping interval ≤", "replies 01 00 00 00 00 03 18 01", "reply interval ≤"):
            self.assertIn(want, summary)
        self.assertNotIn("refresh", summary, "no periodic refresh + ON any more")
        self.assertNotIn("on ×", summary)
        self.assertFalse([line for line in after if " rx " in line], "replies are folded, not one line each")

    def test_reports_merge_and_key_frames_note_their_session_id(self):
        session, fake, buttons, _ = self.make_traced()
        session.start()
        for report in (DOWN, UP, bytes.fromhex("0b886000101701"), bytes.fromhex("0b305800991701"),
                       bytes.fromhex("0b305800991701"), bytes.fromhex("0b305800991701")):
            fake.incoming.put(report)
        self.wait_for(lambda: "×3" in self.trace.text())
        text = self.trace.text()
        self.assertIn("rx 0b 30 58 00 10 17 01 (key 17 down 语音键)", text)
        self.assertIn("key frame bytes 1-3 (session id?) = 30 58 00 (first)", text)
        self.assertIn("key frame bytes 1-3 (session id?) = 88 60 00 (was 30 58 00)", text)
        self.assertIn("rx 0b 30 58 00 99 17 01 (unparsed) ×3", text)
        self.assertEqual(buttons, [True, False, True])

    def test_voltage_events_are_kept_on_the_session(self):
        session, fake, _, _ = self.make_traced()
        session.start()
        fake.incoming.put(bytes.fromhex("0b0000007b770d"))
        self.wait_for(lambda: session.battery_mv == 3447)
        self.assertIsNotNone(session.battery_at)
        self.assertIn("(battery mV=3447 ≈32%)", self.trace.text())
        for report in ("0b0000007b760d", "0b0000007b6b0d", "0b0000007b620d"):  # 3446, 3435, 3426 mV
            fake.incoming.put(bytes.fromhex(report))
        self.wait_for(lambda: session.battery_mv == 3426)
        text = self.trace.text()
        self.assertNotIn("battery mV=3446", text, "a woken pen reports every 10 s: no line for each")
        self.assertNotIn("battery mV=3435", text)
        self.assertIn("battery mV=3426", text, "moved 20 mV or more since the last line")

    def test_long_press_0d_is_never_the_voice_key(self):
        session, fake, buttons, _ = self.make_traced()
        keys = []
        session.on_key = lambda code, down: keys.append((code, down))
        session.start()
        fake.incoming.put(bytes.fromhex("0b305800100d01"))
        fake.incoming.put(bytes.fromhex("0b305800100d00"))
        self.wait_for(lambda: len(keys) == 2)
        self.assertEqual(keys, [(0x0D, True), (0x0D, False)])
        self.assertEqual(buttons, [])
        self.assertIn("key 0d down 语音键长按（飞鼠）", self.trace.text())

    def test_read_failure_is_said_in_chinese_with_the_details_in_the_trace(self):
        session, fake, _, errors = self.make_traced()
        session.start()
        fake.fail_read = True
        self.wait_for(lambda: session.stopped.is_set())
        session.close()
        session.thread.join(2)
        self.assertEqual(errors, [pv60.READ_FAILED])
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("read failed: OSError('fake read disconnected')", text)
        self.assertIn("error: PV60 接收器读取失败", text)
        self.assertIn("close: error: PV60 接收器读取失败", text)

    def test_open_failure_names_a_conflicting_program(self):
        def busy():
            raise OSError("open failed")
        session, _, _, errors = self.make_traced(factory=busy)
        with patch.object(pv60, "conflicting_programs", return_value=["V60PenBridge"]):
            with self.assertRaisesRegex(RuntimeError, "^检测到 V60PenBridge 正在运行，请先退出它$"):
                session.start()
        self.assertIn("open failed: OSError('open failed')", self.trace.text())
        self.assertIn("conflicting programs: V60PenBridge", self.trace.text())
        plain, _, _, _ = self.make_traced(factory=busy)
        with patch.object(pv60, "conflicting_programs", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "^PV60 接收器无法打开（可能被其他程序占用）$"):
                plain.start()

    def test_missing_ack_names_conflicting_programs(self):
        session, fake, _, _ = self.make_traced(FakeHid(acknowledge=False))
        names = ["V60PenBridge", "penAI（PV60 官方软件）"]
        with patch.object(pv60, "conflicting_programs", return_value=names):
            with self.assertRaisesRegex(RuntimeError, "^检测到 V60PenBridge、penAI（PV60 官方软件）正在运行，请先退出它们$"):
                session.start()
        self.assertIn("ack dynamic timeout after", self.trace.text())
        self.assertNotIn(pv60.MIC_ON, fake.writes)

    def test_without_a_trace_nothing_is_recorded(self):
        session, fake, buttons, _ = self.make_session(DescribedHid())
        session.start()
        fake.incoming.put(DOWN)
        self.wait_for(lambda: buttons == [True])
        self.assertEqual(self.trace.text(), "")


if __name__ == "__main__":
    unittest.main()
