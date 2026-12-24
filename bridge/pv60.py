# SPDX-License-Identifier: GPL-3.0-only
"""Hanvon PV60 protocol adapter; native mouse/keyboard interfaces stay untouched.

Protocol constants and challenge algorithm adapted from Remote Bridge Hub
(xxb26553663-star, GPL-3.0), commit 8a93f321ac71a602300c6cd77f7256fa4b63068e.
Event meanings used for the trace (the long-press key 0x0D, voltage, pick-up, low battery), the
microphone switch setAudioEnable(false) and the resend timing follow the protocol notes of
gxsj/hanwang-pv60-pen-hack (GPL-3.0); no code taken from it.
See design/PV60.md and licenses/remote-bridge-hub-GPL-3.0.txt.
Import and enumeration never open a HID handle. Only begin() / start() write.
"""
import queue
import threading
import time

from .pv60_trace import stamp

VID, PID, INTERFACE, USAGE_PAGE = 0x0611, 0x3001, 5, 0xFF00
MICROPHONE_NAME = "Ai Pointer"
KEEPALIVE_SECONDS = 0.2
WARMUP_SECONDS = 1.0
OPEN_DELAY_SECONDS = 0.08
ACK_SECONDS = 1.0
SLOW_WRITE = 0.05      # s: hid_write may wait up to 1 s; a slower keepalive write gets its own trace line
SUMMARY_SECONDS = 60   # s: steady keepalive traffic is one rolling trace line per minute
# setAudioEnable(true) is written again this long after the first one while that recording runs and
# its sound has not arrived yet: a pen waking from its idle radio state may drop the first one and
# still report success (gxsj resent twice within a second). The endpoint is digital silence while
# the pen microphone is off, so the controller says when the pen is heard (audio_heard()) and the
# rest are cancelled; a pen that takes longer to wake still gets its ON. Dense at first: the first
# audible buffer came 375-875 ms after the key, every time after a resend (trace 2026-10-26).
MIC_RESEND = (0.05, 0.10, 0.15, 0.20, 0.30, 0.45, 0.6, 0.8, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0)
REPLY_SECONDS = 0.3    # an audio switch reply this soon after an ON / OFF write is traced as its answer
# While linked, both the receiver (session id 00 00) and the pen (its own id) answer each ping: the
# pen's answer is the one shown while it keeps coming this often (measured: ~200 ms apart).
PEN_REPLY_FRESH = 2.0
# A woken pen reports its voltage every 10-30 s: the trace notes it when it moved this much, or
# after this long (status() always has the latest).
VOLTAGE_STEP = 20      # mV
VOLTAGE_EVERY = 300    # s
# A down frame while the key is still down is a duplicate - unless its up was lost on the 2.4 GHz link
# and this is the next press. The voice key sends down and up 20-25 ms apart whatever the press, so
# four such intervals tell; the other keys stay down while held, and a held one may send its down
# again: only one that comes after a second of silence is a press of its own.
VOICE_REPEAT_GAP, KEY_REPEAT_GAP = 0.100, 1.0
VOICE_KEY = 0x17
# The firmware tells presses apart: a short press of the voice key sends 0x17; a long one
# sends 0x0D (its air mouse, motion on MI_03 while held) and no 0x17 at all.
KEY_NAMES = {0x17: '语音键', 0x0D: '语音键长按（飞鼠）', 0x13: '上翻键', 0x14: '下翻键'}
LOW_BATTERY = {1: '低电', 2: '严重低电', 3: '即将关机'}
OPEN_FAILED = "PV60 接收器无法打开（可能被其他程序占用）"
READ_FAILED = "PV60 接收器读取失败（可能已拔出或休眠）"
WRITE_FAILED = "PV60 接收器写入失败（可能已拔出或休眠）"
NO_ACK = "PV60 麦克风握手未收到确认；本次连接已取消"
CANCELLED = "PV60 连接已取消"
NOT_FOUND = "未发现 PV60 接收器，请插好接收器"


class ReceiverMissing(RuntimeError):
    """No PV60 vendor interface is enumerated: unplugged - or, while the core still lists the
    receiver, re-enumerating after a USB blip (the controller then looks again soon, uncounted)."""


def _report(hex_head):
    return bytes.fromhex(hex_head).ljust(33, b"\0")


SESSION_PING = _report("00 01 00 00 00 00 03 18 01")
MIC_ON = _report("00 06 00 00 00 00 08 04 00 01")
MIC_OFF = _report("00 06 00 00 00 00 08 04 00 00")  # setAudioEnable(false), captured by gxsj
# Remote Bridge Hub wrote this with MIC_ON every 10 pings; what it does is not known and DotVoice
# no longer sends it (the name stays for old traces).
MIC_REFRESH = _report("00 06 00 00 00 00 03 0a 01")
DYNAMIC_ACK = bytes.fromhex("06 00 00 00 00 02 05 11")
SESSION_ACK = bytes.fromhex("01 00 00 00 00 03 18 01")
MIC_ACK = bytes.fromhex("06 00 00 00 00 08 04 10 01")
WRITE_NAMES = {SESSION_PING: 'ping', MIC_REFRESH: 'refresh', MIC_ON: 'on', MIC_OFF: 'off'}


def dynamic_report(seed):
    """Reproduce the receiver's documented MSVC-rand challenge (33 bytes)."""
    state = int(seed) & 0xFFFFFFFF
    values = []
    for _ in range(2):
        state = (state * 214013 + 2531011) & 0xFFFFFFFF
        values.append((state >> 16) & 0x7FFF)
    token = (values[0] << 16) | values[1]
    signed = token if token < 0x80000000 else token - 0x100000000
    quotient = signed // 200 if signed >= 0 else -((-signed) // 200)
    checksum = (token + quotient * 0x38) & 0xFF
    return (bytes.fromhex("00 06 00 00 00 00 02 05 01")
            + bytes([checksum]) + token.to_bytes(4, "little")).ljust(33, b"\0")


def matches_interface(device):
    return all(device.get(key) == value for key, value in (
        ("vendor_id", VID), ("product_id", PID),
        ("interface_number", INTERFACE), ("usage_page", USAGE_PAGE)))


def list_devices(hid_module=None):
    """Read-only enumeration; never calls open/write and rejects other products."""
    if hid_module is None:
        import hid as hid_module
    return [device for device in hid_module.enumerate(VID, PID)
            if matches_interface(device)]


def available():
    return len(list_devices()) == 1


def open_transport():
    import hid
    devices = list_devices(hid)
    if not devices:
        raise ReceiverMissing(NOT_FOUND)
    if len(devices) != 1:
        raise RuntimeError("插着 %d 个 PV60 接收器，请只保留一个" % len(devices))
    handle = hid.device()
    try:
        handle.open_path(devices[0]["path"])
        handle.set_nonblocking(0)
        return devices[0], handle
    except Exception:
        handle.close()
        raise


def conflicting_programs():
    """Running programs that also drive this receiver (bridge.pv60_conflicts, read-only)."""
    from .pv60_conflicts import find
    return find()


def _body(report):
    """A report from its category byte (01 / 06 / 0B). hidapi strips the report id 00; frames
    noted with it (00 0B ...) read the same."""
    if len(report) > 1 and report[0] == 0 and report[1] in (0x01, 0x06, 0x0B):
        return report[1:]
    return report


def parse_key(report):
    """(keycode, down) for a key frame, else None. Frame 0B [id id] 00 10 [key] [state]: as
    upstream, only the category (0B) and event (10) bytes are matched - bytes 1-2 are a
    per-pen session id (30 58 on one pen, 88 60 on another)."""
    report = _body(report)
    if len(report) < 7 or report[0] != 0x0B or report[4] != 0x10 or report[6] not in (0, 1):
        return None
    return report[5], report[6] == 1


def voice_button(report):
    """Return down/up only for the voice key (0x17); malformed/page/mouse reports None."""
    key = parse_key(report)
    if key is None or key[0] != VOICE_KEY:
        return None
    return key[1]


def voltage(report):
    """Battery millivolts of a voltage event (0B 00 00 00 7B lo hi), else None."""
    report = _body(report)
    if len(report) >= 7 and report[0] == 0x0B and report[1:5] == b"\0\0\0\x7b":
        return report[5] | report[6] << 8
    return None


def battery_percent(millivolts):
    """The vendor app's linear estimate: 3100 mV = 0 %, 4200 mV = 100 %."""
    return max(0, min(100, round((millivolts - 3100) / 1100 * 100)))


def keepalive_reply(report):
    """(session id, status) of a keepalive reply - 01 [id id] 00 00 03 18 [status] - else None.
    The receiver answers the handshake; the pings are answered only while a pen is linked, by the
    pen with its own id (88 60 / 11 in gxsj's notes). 00 00 / 01 alone says nothing about the pen
    being asleep or off, and no reply at all is no failure either."""
    body = _body(report)
    if len(body) >= 8 and body[0] == 0x01 and body[5:7] == b"\x03\x18":
        return body[1:3].hex(" "), body[7]
    return None


def audio_reply(report):
    """The two state bytes of an audio switch reply (06 .. 08 04 xx yy), else None."""
    body = _body(report)
    if len(body) >= 9 and body[0] == 0x06 and body[5:7] == b"\x08\x04":
        return body[7:9]
    return None


def pen_activity(report):
    """What in a report shows the pen itself is active: 'reply' (a keepalive reply with a pen's
    own session id), 'key', 'voltage' or 'pickup'; else None."""
    body = _body(report)
    reply = keepalive_reply(body)
    if reply is not None:
        return 'reply' if reply[0] != '00 00' else None
    if not body or body[0] != 0x0B:
        return None
    if parse_key(body):
        return 'key'
    if voltage(body) is not None:
        return 'voltage'
    if len(body) >= 6 and body[4] == 0x0B and body[5] in (0, 1):
        return 'pickup'
    return None


def _low_battery(body):
    """Command 06/03 (low-battery report; status 1 low, 2 critical, 3 shutting down). Its frame
    is not confirmed: looked for at the event and at the command position."""
    for at, value in ((4, 6), (5, 8)):
        if body[at:at + 2] == b"\x06\x03" and len(body) > value:
            status = body[value]
            return "low-battery 06/03 status=%d%s" % (status, " " + LOW_BATTERY[status] if status in LOW_BATTERY else "")
    return ""


def decode(report):
    """Best-effort meaning of a vendor report for the trace ('' when unknown)."""
    body = _body(report)
    if not body:
        return ""
    if body[0] == 0x0B:
        key = parse_key(body)
        if key:
            name = KEY_NAMES.get(key[0])
            return "key %02x %s%s" % (key[0], "down" if key[1] else "up", " " + name if name else "")
        millivolts = voltage(body)
        if millivolts is not None:
            return "battery mV=%d ≈%d%%" % (millivolts, battery_percent(millivolts))
        if len(body) >= 6 and body[4] == 0x0B and body[5] in (0, 1):
            return "拿起" if body[5] else "放下"
        if _low_battery(body):
            return _low_battery(body)
        if len(body) >= 6 and body[1:4] == b"\0\0\0" and body[4] in (0x7C, 0x7E):
            return "status %02x" % body[4]
        return "unparsed"
    if _low_battery(body):
        return _low_battery(body)
    if len(body) >= 8 and body[5:7] == b"\x03\x18":
        return "keepalive reply id=%s status=%02x" % (body[1:3].hex(" "), body[7])
    state = audio_reply(body)
    if state is not None:
        return "audio switch reply %s" % state.hex(" ")
    return ""


def _routine(body):
    """Keepalive replies and the 7C / 7E status beats: one rolling trace line. A new reply id /
    status still gets a line of its own; audio switch replies always do."""
    if not body or _low_battery(body):
        return False
    return body[0] == 0x01 or (body[0] == 0x0B and len(body) >= 6 and body[1:4] == b"\0\0\0"
                               and body[4] in (0x7C, 0x7E))


def _short(report):
    data = bytes(report).rstrip(b"\0")
    return (data or b"\0").hex(" ") + (" …" if len(data) < len(report) else "")


class PV60Session:
    """One worker thread owns handshake, reads, keepalive and the pen microphone switch.

    begin() returns at once; the worker then reports on_ready() or on_error(message), which must
    only enqueue. The handshake leaves the pen microphone off: it is on only during a recording.
    on_voice(down, at) is the controller's arbitration entry, called on this thread for each voice
    key edge; it answers ('start' | 'stop' | 'reject' | 'ignore', value). For 'start' (value: the
    recording id) MIC_ON is written at once (unless active(recording) no longer holds) and again
    MIC_RESEND later - scheduled in this loop, never with sleep() - while active(recording) holds
    and the pen has not been heard (audio_heard()); 'stop' (and 'finish') cancels those resends and
    schedules a backstop OFF `off_backstop` after the key (the controller asks for the OFF right after
    its cut; a backstop that fires is a hard close). on_backstop(recording), when given, cuts
    capture before that hard OFF even if the controller is blocked. mic_on() / mic_off() / mic_refresh() queue the
    same from other threads and never wait. An OFF for a recording older than the newest one switched
    on is skipped, and once a recording was switched off nothing switches it on again: no resend or
    refresh lands after its OFF, no stale OFF silences a newer recording. close() asks the worker
    for one bounded MIC_OFF; it then closes the handle
    and stops. While the handle is not released close() raises: keep the session, never open a
    second one on the same interface. No reply to the pings is no failure (a pen that is off or asleep does
    not answer); only read / write errors end a session. No automatic reconnect: the controller
    makes a new session (a new epoch). `trace` (bridge.pv60_trace.PV60Trace) receives report
    bytes, timings and errors only.
    """
    def __init__(self, on_voice, on_error, transport_factory=None, trace=None, on_ready=None,
                 epoch=0, active=None, clock=time.monotonic, off_backstop=None, on_backstop=None):
        self.on_voice, self.on_error, self.on_ready = on_voice, on_error, on_ready
        self.transport_factory = transport_factory or open_transport
        self.trace = trace
        self.epoch = epoch
        self.active = active or (lambda recording: True)
        self.clock = clock
        # A 'stop' answer switches the microphone off this long after the key on this thread, as a
        # backstop only: the controller asks for the OFF once its tail was cut (sooner), and this
        # one then finds it off. One that fires is a hard close (the tail may be truncated; traced).
        # None: only on request.
        self.off_backstop = off_backstop
        self.on_backstop = on_backstop
        self.offs_due = []                # [(due, recording)]
        self.receiver = None  # the controller's target for this receiver ({'id', 'parent'})
        self.closing = threading.Event()  # close() asked: switch the microphone off and stop
        self.stopped = threading.Event()  # the worker released the handle
        self.ready = threading.Event()    # handshake done - or the worker ended (error / stopped)
        self.handshaken = False
        self.requests = queue.Queue()     # ('on' | 'off', recording, reason, asked) from other threads
        self.resends = []                 # [(due, recording, delay)]
        self.mic = None                   # recording whose MIC_ON was written last; None after an OFF
        self.newest = 0                   # the newest recording switched on
        self.on_since = {}                # recording -> when its first ON was asked for (trace)
        self.off_upto = 0                 # recordings up to this one were switched off: never on again
        self.heard = set()                # recent recordings whose sound came in (audio_heard)
        self.verified = False             # the PV60 vendor interface is open: an OFF may be written
        self.thread = None
        self.error = None
        self.missing = False  # the error was ReceiverMissing (its interface not enumerated)
        self.close_reason = None
        self.device = None
        self.handle = None
        self.down_at = {}  # latest down frame for each key still awaiting its up
        self.on_key = None  # optional (keycode, down) for non-voice keys
        self.next_ping = None
        self.ticks = 0
        # What the receiver showed: the last voltage event (millivolts, wall time), the last
        # keepalive reply (raw session id and status, wall time) and the pen's own last activity
        # (a reply with a pen's id, a key, a voltage or pick-up event).
        self.battery_mv = self.battery_at = None
        self.reply = self.reply_at = None
        self.pen_reply_at = None  # when the pen itself last answered a ping (monotonic)
        self.voltage_traced = None  # (millivolts, monotonic) of the last voltage line in the trace
        self.pen_at = self.pen_what = None
        # Trace only.
        self.reads = 0
        self.last_ping = None
        self.max_gap = 0.0
        self.last_reply = None
        self.reply_step = None
        self.reply_gap = 0.0
        self.key_meta = None
        self.summary = None
        self.summaries = 0
        self.awaiting = None  # ('ON' | 'OFF', recording, written at): the next audio switch reply answers it

    def begin(self):
        """Start the worker and return at once: on_ready() or on_error(message) follows."""
        if self.thread is not None:
            raise RuntimeError("PV60 会话不可重复启动；请创建新的会话")
        self.thread = threading.Thread(target=self._run, name="pv60-hid", daemon=True)
        self.thread.start()

    def start(self, timeout=5):
        """begin() and wait for the handshake (tools and tests; the controller never waits)."""
        self.begin()
        if not self.ready.wait(timeout):
            self.close("handshake timeout")
            raise RuntimeError("PV60 麦克风握手超时")
        if self.error:
            self.close()
            raise RuntimeError(self.error)
        if self.stopped.is_set() or self.closing.is_set():
            raise RuntimeError(CANCELLED)

    def status(self):
        """Any thread: plain values for the device page and status.json. 'ready' is the receiver
        (handshake acknowledged, handle healthy); pen_at / pen_what the pen's own last activity."""
        return {'ready': self.handshaken and not self.error and not self.closing.is_set(),
                'reply': '%s / %02x' % self.reply if self.reply else None, 'reply_at': self.reply_at,
                'pen_at': self.pen_at, 'pen_what': self.pen_what,
                'battery_mv': self.battery_mv, 'battery_at': self.battery_at}

    def mic_on(self, recording):
        """Queue MIC_ON (and its resends) for a recording started off this thread (the UI, a
        bound key)."""
        self.requests.put(('on', recording, 'queued', self.clock()))

    def mic_off(self, recording, reason):
        """Queue MIC_OFF for this recording (None: whatever is on); its resends are cancelled first.
        The trace tells the request, the write and the reply (if any) apart."""
        if self.trace is not None:
            self.trace.write("OFF requested #%s (%s)" % ('-' if recording is None else recording, reason))
        self.requests.put(('off', recording, reason, self.clock()))

    def mic_refresh(self, recording, why):
        """Queue one more MIC_ON for this recording - its stream fell back to digital zero after it
        was heard. Written only while it may still be on (never after its OFF); no resends."""
        self.requests.put(('refresh', recording, why, self.clock()))

    def audio_heard(self, recording, peak):
        """The pen's own sound arrived for this recording (the endpoint is digital silence while its
        microphone is off): its microphone is on, the remaining resends are cancelled."""
        self.requests.put(('heard', recording, peak, self.clock()))

    # -- trace ------------------------------------------------------------------------
    def _t(self, text):
        if self.trace is not None:
            self.summary = None
            self.trace.write(text)

    def _hid_error(self):
        error = getattr(self.handle, "error", None)
        if error is None:
            return ""
        try:
            return " error()=%r" % (error(),)
        except Exception as exc:
            return " error() failed: %r" % (exc,)

    def _summarise(self, write=None, ret=None, took=0.0, gap=None, reply=None, reply_gap=None):
        """Steady keepalive traffic as one rolling line a minute, so ~10 reports a second never
        push the handshake out of the trace. False: too many kinds of reply, write it out."""
        now = time.monotonic()
        summary = self.summary
        if summary is None or now - summary["began"] >= SUMMARY_SECONDS:
            self.summaries += 1
            summary = self.summary = {"key": ("keepalive", self.summaries), "began": now, "since": time.time(),
                                      "writes": {}, "rets": set(), "slowest": 0.0, "gap": 0.0, "replies": {},
                                      "reply_gap": 0.0}
        if reply is not None:
            if reply not in summary["replies"] and len(summary["replies"]) >= 6:
                return False
            summary["replies"][reply] = summary["replies"].get(reply, 0) + 1
            if reply_gap is not None:
                summary["reply_gap"] = max(summary["reply_gap"], reply_gap)
        if write is not None:
            name = WRITE_NAMES.get(write, write[:9].hex(" "))
            summary["writes"][name] = summary["writes"].get(name, 0) + 1
            summary["rets"].add(ret)
            summary["slowest"] = max(summary["slowest"], took)
        if gap is not None:
            summary["gap"] = max(summary["gap"], gap)
        parts = ["keepalive since %s: %s" % (stamp(summary["since"]), ", ".join(
            "%s ×%d" % item for item in summary["writes"].items()) or "no writes")]
        if summary["rets"]:
            parts.append("ret %s" % "/".join(str(r) for r in sorted(summary["rets"], key=str)))
            parts.append("write ≤%.1f ms" % (summary["slowest"] * 1000))
        if summary["gap"]:
            parts.append("ping interval ≤%.0f ms" % (summary["gap"] * 1000))
        if summary["replies"]:
            parts.append("replies " + ", ".join("%s ×%d" % (_short(r), n) for r, n in summary["replies"].items()))
            if summary["reply_gap"]:
                parts.append("reply interval ≤%.0f ms" % (summary["reply_gap"] * 1000))
        else:
            parts.append("no replies")
        self.trace.write(" · ".join(parts), key=summary["key"])
        return True

    def _trace_device(self):
        """Once per session, after opening and before the first write."""
        if self.trace is None:
            return
        info = self.device or {}
        self._t("device: interface %s, usage page %04x, usage %04x, release %s" % (
            info.get("interface_number"), info.get("usage_page") or 0, info.get("usage") or 0,
            info.get("release_number")))
        for label, method in (("manufacturer", "get_manufacturer_string"), ("product", "get_product_string"),
                              ("report descriptor", "get_report_descriptor")):
            try:
                value = getattr(self.handle, method)()
            except Exception as exc:  # AttributeError (older hidapi), OSError ...: diagnostics only
                self._t("%s: unavailable (%s)" % (label, type(exc).__name__))
                continue
            if label == "report descriptor":
                data = bytes(value)
                value = "%d bytes %s" % (len(data), data.hex(" "))
            self._t("%s: %s" % (label, value))

    def _trace_read(self, report):
        body = _body(report)
        if self.handshaken and _routine(body) and self._summarise(reply=bytes(report), reply_gap=self.reply_step):
            return
        millivolts = voltage(body)
        if millivolts is not None:
            now, last = self.clock(), self.voltage_traced
            if last is not None and abs(millivolts - last[0]) < VOLTAGE_STEP and now - last[1] < VOLTAGE_EVERY:
                return  # no new line (and no rewrite of the file) for every 10 s voltage report
            self.voltage_traced = (millivolts, now)
        self.summary = None
        note = decode(report)
        awaiting = self.awaiting
        if audio_reply(body) is not None and awaiting is not None:
            self.awaiting = None
            waited = self.clock() - awaiting[2]
            if waited <= REPLY_SECONDS:
                note += " · reply to %s #%s after %.0f ms" % (awaiting[0], '-' if awaiting[1] is None else awaiting[1],
                                                           waited * 1000)
        self.trace.rx(report, note)
        if parse_key(report) is not None and body[1:4] != self.key_meta:
            self._t("key frame bytes 1-3 (session id?) = %s (%s)" % (
                body[1:4].hex(" "), "first" if self.key_meta is None else "was " + self.key_meta.hex(" ")))
            self.key_meta = body[1:4]

    def _conflict(self, fallback):
        """Opening failed or the receiver did not answer: name another program that drives it."""
        try:
            names = conflicting_programs()
        except Exception as exc:
            self._t("conflict check failed: %r" % (exc,))
            return fallback
        self._t("conflicting programs: %s" % (", ".join(names) or "none found"))
        if not names:
            return fallback
        text = "、".join(names)
        text = (" " if text[:1].isascii() else "") + text + (" " if text[-1:].isascii() else "")
        return "检测到%s正在运行，请先退出%s" % (text, "它" if len(names) == 1 else "它们")

    # -- I/O ----------------------------------------------------------------------------
    def _write(self, report, routine=False, gap=None, note=""):
        if self.stopped.is_set():
            raise RuntimeError(CANCELLED)
        began = time.perf_counter()
        problem = None
        try:
            written = self.handle.write(report)
        except (OSError, ValueError) as exc:
            written, problem = -1, exc
        took = time.perf_counter() - began
        # hidapi on Windows pads a write to the device's output report length and may return
        # that longer length: only less than the report (or -1) is a failure.
        ok = type(written) is int and written >= len(report)
        if self.trace is not None:
            if not (ok and routine and took < SLOW_WRITE and self._summarise(write=report, ret=written,
                                                                             took=took, gap=gap)):
                self._t("tx %s ret=%s %.1f ms%s%s" % (
                    report[:16].hex(" "), written, took * 1000,
                    "" if ok else " FAILED" + (" %r" % (problem,) if problem else "") + self._hid_error(),
                    " · " + note if note else ""))
        if not ok:
            raise RuntimeError(WRITE_FAILED)

    def _keepalive(self):
        now = self.clock()
        if self.next_ping is not None and now >= self.next_ping:
            gap = None if self.last_ping is None else now - self.last_ping
            if gap is not None:
                self.max_gap = max(self.max_gap, gap)
            self.last_ping = now
            self._write(SESSION_PING, self.handshaken, gap)
            self.ticks += 1
            self.next_ping = now + KEEPALIVE_SECONDS

    def _read(self):
        self._keepalive()
        try:
            report = bytes(self.handle.read(64, 20))
        except (OSError, ValueError) as exc:
            self._t("read failed: %r%s" % (exc, self._hid_error()))
            raise RuntimeError(READ_FAILED) from None
        if report:
            self.reads += 1
            self._observe(report)
            if self.trace is not None:
                self._trace_read(report)
        return report

    def _observe(self, report):
        """Keep what a report shows: a keepalive reply (raw id and status), the pen's own activity
        and its battery voltage. The reply shown is the pen's while it keeps answering, else the
        receiver's: it changes - and gets a trace line - when the pen comes or goes, not twice a
        ping (both answer each one while linked)."""
        reply = keepalive_reply(report)
        self.reply_step = None
        if reply is not None:
            now = self.clock()
            if self.last_reply is not None:
                self.reply_step = now - self.last_reply
                self.reply_gap = max(self.reply_gap, self.reply_step)
            self.last_reply, self.reply_at = now, time.time()
            if reply[0] != '00 00':
                self.pen_reply_at = now
            elif (self.pen_reply_at is not None and now - self.pen_reply_at < PEN_REPLY_FRESH
                    and self.reply is not None and self.reply[0] != '00 00'):
                reply = self.reply  # the receiver's answer while the pen is still answering too
            if reply != self.reply:
                self._t("keepalive reply id=%s status=%02x%s" % (
                    reply[0], reply[1], " (was %s / %02x)" % self.reply if self.reply else " (first)"))
                self.reply = reply
        what = pen_activity(report)
        if what is not None:
            self.pen_at, self.pen_what = time.time(), what
        millivolts = voltage(report)
        if millivolts is not None:
            self.battery_mv, self.battery_at = millivolts, time.time()

    def _ack(self, name, prefix, timeout, required=True):
        began = time.monotonic()
        end = began + timeout
        others = []
        while not self.closing.is_set() and time.monotonic() < end:
            report = self._read()
            if _body(report).startswith(prefix):
                self._t("ack %s ok in %.0f ms%s" % (name, (time.monotonic() - began) * 1000, self._others(others)))
                return
            if report:
                others.append(report)
        waited = (time.monotonic() - began) * 1000
        if self.closing.is_set():
            self._t("ack %s cancelled after %.0f ms" % (name, waited))
            raise RuntimeError(CANCELLED)
        self._t("ack %s %s after %.0f ms (expected %s)%s" % (
            name, "timeout" if required else "none", waited, prefix.hex(" "), self._others(others)))
        if required:
            raise RuntimeError(self._conflict(NO_ACK))

    @staticmethod
    def _others(reports):
        if not reports:
            return ""
        counts = {}
        for report in reports:
            counts[_short(report)] = counts.get(_short(report), 0) + 1
        shown = ", ".join("%s ×%d" % item for item in list(counts.items())[:4])
        return "; meanwhile %d other report%s: %s%s" % (
            len(reports), "" if len(reports) == 1 else "s", shown, ", …" if len(counts) > 4 else "")

    def _delay(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.closing.wait(min(0.02, max(0, end - time.monotonic()))):
                raise RuntimeError(CANCELLED)
            self._keepalive()

    # -- the pen microphone ---------------------------------------------------------------
    def _voice(self, down):
        """A voice key edge: the controller decides at once; a start switches the microphone on
        before anything else happens here."""
        at = self.clock()
        answer = self.on_voice(down, at)
        verdict, value = answer if isinstance(answer, tuple) and len(answer) == 2 else ("ignore", None)
        if self.trace is not None:
            self._t("voice key %s → %s%s (epoch %s)" % (
                "down" if down else "up", verdict,
                " #%s" % value if verdict in ("start", "stop", "finish") else " (%s)" % value if value else "",
                self.epoch))
        if verdict == "start":
            self._serve()  # an OFF still queued for an earlier recording goes first
            self._switch_on(value, "key", at)
        elif verdict == "stop":
            self._cancel_resends(value, "stop key")
            if self.off_backstop is not None:
                self.offs_due.append((at + self.off_backstop, value))
        elif verdict == "finish":
            self._cancel_resends(value, "finish key")  # the controller cuts now and asks for the OFF

    def _serve(self):
        """Switch requests from other threads, then the resends that are due. A close comes first:
        once it is asked for nothing more is switched on (the worker's last write is its OFF)."""
        while not self.closing.is_set():
            try:
                kind, recording, reason, asked = self.requests.get_nowait()
            except queue.Empty:
                break
            if kind == "off":
                self._switch_off(recording, reason, asked)
            elif kind == "heard":
                self._heard(recording, reason, asked)
            elif kind == "refresh":
                self._refresh(recording, reason, asked)
            else:
                self._switch_on(recording, reason, asked)
        now = self.clock()
        for item in [o for o in self.offs_due if o[0] <= now]:
            self.offs_due.remove(item)
            if self.on_backstop is not None:
                self.on_backstop(item[1])
            if self._switch_off(item[1], "backstop: stop key + %d ms" % round(self.off_backstop * 1000), item[0]):
                self._t("OFF #%s by the backstop: no OFF was asked for by then - a hard close, the tail may be "
                        "truncated" % item[1])
        for item in [r for r in self.resends if r[0] <= now]:
            if self.closing.is_set():
                return
            self.resends.remove(item)
            _, recording, delay = item
            if self.mic == recording and self._ended(recording) is None:
                self._write(MIC_ON, note="ON resend #%s +%d ms" % (recording, round(delay * 1000)))
                self.awaiting = ("ON", recording, self.clock())
            else:
                self._t("ON resend #%s +%d ms cancelled (recording ended)" % (recording, round(delay * 1000)))

    def _ended(self, recording):
        """Why this recording's microphone may no longer be switched on (None: it may). Recordings
        only grow, one at a time: an OFF here ends it and every older one, whatever the caller's
        active() says."""
        if recording <= self.off_upto:
            return "it was switched off"
        if self.closing.is_set():
            return "the session is closing"
        if not self.active(recording):
            return "the recording already ended"
        return None

    def _switch_on(self, recording, why, asked):
        ended = self._ended(recording)
        if ended is not None:  # cancelled in between: its OFF may be written already, an ON would stay on
            self._t("ON #%s not written: %s" % (recording, ended))
            return
        began = self.clock()
        self._write(MIC_ON, note="ON written #%s (%s, %.1f ms after it)" % (recording, why, (began - asked) * 1000))
        self.mic, self.newest = recording, max(self.newest, recording)
        self.awaiting = ("ON", recording, self.clock())
        if recording not in self.on_since:
            if len(self.on_since) >= 8:
                del self.on_since[min(self.on_since)]
            self.on_since[recording] = asked
        self.resends = [r for r in self.resends if r[1] != recording]
        if recording in self.heard:
            return  # its sound came in already: the microphone is on, no resends
        self.resends += [(began + delay, recording, delay) for delay in MIC_RESEND]

    def _refresh(self, recording, why, asked):
        """One more MIC_ON for a recording whose stream fell silent after it was heard: only while it
        may still be on (_ended - never after its OFF, never for an older one), no resends."""
        ended = self._ended(recording)
        if ended is not None:
            self._t("ON refresh #%s not written: %s" % (recording, ended))
            return
        self._write(MIC_ON, note="ON refresh #%s (%s, %.1f ms after it)" % (recording, why, (self.clock() - asked) * 1000))
        self.mic, self.newest = recording, max(self.newest, recording)
        self.awaiting = ("ON", recording, self.clock())

    def _heard(self, recording, peak, asked):
        """The pen was heard during this recording: kept, so an ON written after this schedules no
        resends either, and the ones scheduled are cancelled."""
        since = self.on_since.get(recording)
        self._t("audio heard #%s: peak %d, %s" % (recording, peak, "%.0f ms after the key / request" % (
            (asked - since) * 1000) if since is not None else "before its ON was written"))
        if len(self.heard) >= 8:
            self.heard.discard(min(self.heard))
        self.heard.add(recording)
        self._cancel_resends(recording, "audio heard")

    def _cancel_resends(self, recording, why):
        for item in [r for r in self.resends if recording is None or r[1] == recording]:
            self.resends.remove(item)
            self._t("ON resend #%s +%d ms cancelled (%s)" % (item[1], round(item[2] * 1000), why))

    def _switch_off(self, recording, reason, asked):
        """True when MIC_OFF was written."""
        self._cancel_resends(recording, "OFF")
        if recording is None:
            self.off_upto = max(self.off_upto, self.newest)  # whatever is on: none of those comes back on
        else:
            if recording <= self.off_upto and self.mic != recording:
                self._t("OFF #%s (%s): already off" % (recording, reason))
                return False
            self.off_upto = max(self.off_upto, recording)  # never switched on again (_ended)
        if recording is not None and recording < self.newest:
            self._t("OFF #%s skipped: #%s switched the microphone on since" % (recording, self.newest))
            return False
        began = self.clock()
        self._write(MIC_OFF, note="OFF written #%s (%s, %.0f ms after the request)" % (
            "-" if recording is None else recording, reason, (began - asked) * 1000))
        self.mic = None
        self.awaiting = ("OFF", recording, self.clock())
        return True

    def _run(self):
        began = time.monotonic()
        try:
            if self.trace is not None:
                self.trace.begin()
            try:
                self.device, self.handle = self.transport_factory()
            except OSError as exc:
                self._t("open failed: %r" % (exc,))
                raise RuntimeError(self._conflict(OPEN_FAILED)) from None
            if not matches_interface(self.device):
                raise RuntimeError("拒绝向非 PV60 厂商接口发送指令")
            self.verified = True
            self._trace_device()
            self._write(dynamic_report(int(time.time())))
            self._ack("dynamic", DYNAMIC_ACK, ACK_SECONDS)
            self._delay(OPEN_DELAY_SECONDS)
            self._write(SESSION_PING)
            self._ack("session", SESSION_ACK, 0.25, required=False)
            self.next_ping = self.clock() + KEEPALIVE_SECONDS
            self._delay(WARMUP_SECONDS + OPEN_DELAY_SECONDS)
            # Start clean: an earlier program (or an older DotVoice) may have left it switched on.
            self._switch_off(None, "handshake", self.clock())
            self.handshaken = True
            self._t("ready %.0f ms after start (epoch %s; keepalive read only, the pen microphone stays off "
                    "until a voice key press)" % ((time.monotonic() - began) * 1000, self.epoch))
            self.ready.set()
            if self.on_ready is not None:
                self.on_ready()
            while not self.closing.is_set():
                self._serve()
                if self.closing.is_set():
                    break  # straight to the final OFF, no read first
                key = parse_key(self._read())
                if key is None:
                    continue
                code, down = key
                if down:
                    now = self.clock()
                    previous = self.down_at.get(code)
                    self.down_at[code] = now
                    if previous is not None:
                        gap = now - previous
                        if gap <= (VOICE_REPEAT_GAP if code == VOICE_KEY else KEY_REPEAT_GAP):
                            continue
                        self._t("key %02x missing up: new down after %.0f ms" % (code, gap * 1000))
                elif self.down_at.pop(code, None) is None:
                    continue
                if code == VOICE_KEY:
                    self._voice(down)
                elif self.on_key:
                    self.on_key(code, down)
        except Exception as exc:
            self.error = str(exc)
            self.missing = isinstance(exc, ReceiverMissing)
            if not self.closing.is_set():
                self._t("error: %s" % self.error)
                self.on_error(self.error)
        finally:
            if self.handle is not None:
                if self.verified:
                    # One write, bounded by hidapi's own timeout; its outcome is traced. Also when
                    # closed mid-handshake: an earlier program may have left the microphone on.
                    # After an unplug it fails, and nothing can confirm the pen switched off.
                    try:
                        self._switch_off(None, "close: " + (
                            self.close_reason or ("error" if self.error else "stopped")), self.clock())
                    except Exception:
                        pass
                try:
                    self.handle.close()
                except Exception:
                    pass
            if self.trace is not None:  # memory only, before close() returns: a flush then has it
                self._t("close: %s · %.1f s, %d pings, keepalive max interval %.0f ms, %d reads, %s%s" % (
                    self.close_reason or ("error: " + self.error if self.error else "stopped"),
                    time.monotonic() - began, self.ticks, self.max_gap * 1000, self.reads,
                    "last reply %s / %02x, reply max interval %.0f ms" % (self.reply + (self.reply_gap * 1000,))
                    if self.reply else "no keepalive reply",
                    "" if self.battery_mv is None else ", last battery %d mV" % self.battery_mv))
            self.stopped.set()  # the handle is released: close() returns, a new session may open
            self.ready.set()
            if self.trace is not None:
                self.trace.flush(force=True)  # the disk may be slow: nobody waits for this

    def close(self, reason=None, timeout=3):
        """Ask the worker to switch the microphone off and release the handle; repeatable."""
        if self.close_reason is None:
            self.close_reason = reason or "closed by DotVoice"
        self.closing.set()
        if self.thread and self.thread is not threading.current_thread():
            # Released once `stopped` is set; the worker's last trace flush (disk) may still run.
            if not self.stopped.wait(timeout):
                raise RuntimeError("PV60 HID 线程尚未退出，请勿启动第二个会话")
