"""Single-owner session control; native Baseus events already encode both modes.

Both pens stand by while the voice is on (design/PV60.md): the Baseus microphone with its
receiver routing and pre-roll and, while its receiver is plugged in, a PV60 HID session and the
PV60's own microphone. One recording at a time: the press that starts it fixes its owner (model,
receiver, PV60 connection epoch, recording id) and only that pen ends it."""
from collections import deque, namedtuple
from concurrent.futures import Future, TimeoutError
import audioop
import inspect
import itertools
import queue
import statistics
import threading
import time
import uuid
from .audio import CHUNK_SECONDS, RATE, SETTLE, AudioCapture, NotPluggedIn
from .backend import BackendBusy, OpenLessBackend
from .devices import get_profile
from .engines.hotkey import ExternalAppOnly
from .speech_meter import SpeechMeter
from .voice_dsp import WhisperDSP

# The generic wording of a refused press: the core's fallback for a refusal it cannot word, and
# older clients'. The controller itself says why (('refused', {...}), REFUSAL_NOTICES below).
BUSY_NOTICE = "尚未就绪或上一段正在识别；请等候后重新按键"
# OpenLess runs one session at a time across all its clients (随拿随用: the pen and
# Tidepool both connect); its "busy" reply means another device is talking.
OTHER_DEVICE_NOTICE = "另一台设备正在说话，请等它说完再按录音键"
# Opening another receiver's microphone on its first press: drop less of the
# start than a fresh arm does, because the speaker is already talking.
ROUTE_SETTLE = 0.25
INPUT_LIMIT = 600
# A recording this long with less voiced audio than SILENT_SPEECH is treated as
# "nobody spoke": it is cancelled instead of sent, so OpenLess's polisher never
# answers an empty transcript with chatter that would be typed or saved.
SILENT_MIN_AUDIO = 0.6
SILENT_SPEECH = 0.25
# WebRTC VAD listens for voicing and a whisper has none, so it hears almost
# nothing of one. Unless 气声 is off, energy that stays above the noise floor in
# syllable-length runs (bridge.voice_dsp) for this long - about one whispered
# syllable - also counts as speech. True silence and steady noise score zero.
WHISPER_SPEECH = 0.15
NOTE_LIMIT = 1800
# ⑥'s short press is a firmware latch (74 = microphone on, 75 = off). A 75 while idle
# means the press that switched the microphone on never arrived - key logs show the
# first press after the pen has slept, or at the edge of range, getting lost - so
# this press only switched it off. Say so; otherwise it seems to do nothing at all.
MIC_OFF_NOTICE = "这一下只关掉了笔上开着的麦克风（点声当时没在录音，可能是开始信号丢了）；再按一次 ⑥ 开始录音"
# The press that switched the pen microphone on was the setup wizard's key test (step 1):
# nothing was lost, the latch is simply still on. This press switched it off.
TESTED_MIC_OFF_NOTICE = "这一下关掉了配置向导测试按键时打开的笔麦克风；再按一次 ⑥ 开始录音"
# The same firmware latch on ⑦ (7a = microphone on, 7b = off) for quick notes.
QUICK_MIC_OFF_NOTICE = "这一下只关掉了笔上开着的麦克风（当时没在录闪念笔记，可能是开始信号丢了）；再短按一次 ⑦ 开始"
QUICK_TESTED_MIC_OFF_NOTICE = "这一下关掉了配置向导测试按键时打开的笔麦克风；再短按一次 ⑦ 记闪念笔记"
# Where backend live text comes from: OpenLess, or a built-in cloud engine (bridge.engines).
PARTIAL_SOURCES = ('remote', 'cloud')
# The hotkey bridge drives another dictation app that types into the focused field itself.
EXTERNAL_NOTES_NOTICE = "该软件只能输入到光标处，笔记请用豆包/百炼/OpenLess"
# Setup wizard: while its window is open every recording is a test - nothing is typed or
# saved and the text goes to the wizard. The wizard renews this; it lapses on its own.
TEST_WINDOW = 90
# Setup wizard: volume levels while no recording runs (step 1's microphone check).
METER_EVERY = 0.1
# The foreground window runs as administrator: Windows dropped the typed text (bridge.elevation).
NOT_TYPED_MESSAGE = "文字没能输入到管理员权限窗口，已保留在本次结果里"
# A built-in cloud engine reached its input limit: it has the text so far, so the recording
# ends and that text is typed (OpenLess / another app: still cancelled, see _run).
CLOUD_LIMIT_NOTICE = "录音已满 {minutes} 分钟，正在结束并识别，完成后输入文字"
# Said before recognition runs: the result (or note_saved / note_error) reports the outcome.
NOTE_LIMIT_NOTICE = "笔记录音已满 {minutes} 分钟，正在结束并识别，完成后保存"
ARMED = ('idle', 'starting', 'recording', 'processing')
# s of audio still taken after a stop key, by the pen that records: the last syllable is on its way
# (design/PLAN-0.12.md §1). The Baseus firmware switches its microphone off at 75 / 77 by itself, so
# its tail only covers the pipeline (0.5.1: confirmed complete). The PV60's microphone is the host's
# to switch, its audio lags the key report and the last word may still be spoken at the press.
TAILS = {'baseus': 0.15, 'pv60': 0.55}
# Only speech still running through the PV60's base cut extends it: four quiet 50 ms buffers
# end that extension; a hard cap keeps a continuing utterance or handling noise bounded.
PV60_TAIL_QUIET = 0.2
PV60_TAIL_MAX = 1.2
# Timed capture polls every 5 ms; allow that plus one ~15.6 ms Windows clock tick, rounded up.
PV60_TAIL_JITTER = 0.025
# The tail ends when the capture passes its cut point: the first buffer that began after it cuts
# (_audio); the one straddling it is kept whole. A capture that stalls is cut this long after the
# cut point anyway (traced 'stalled').
CUT_STALL = 0.4
# The PV60's HID thread switches its microphone off this long after a stop key by itself - only a
# backstop (the controller asks right after the cut); one that fires is a hard close and may
# truncate (traced 'backstop').
PV60_OFF_BACKSTOP = 1.8  # maximum tail + CUT_STALL + 200 ms for delivery and scheduling
STOP_TAIL = TAILS['pv60']  # tools/pv60_voice_check.py: the PV60's audio taken after a stop key
# Audio kept from before a press, per pen and by duration (WinMM hands over 50 ms buffers).
PREROLL_SECONDS = 0.2
# A PV60 standby that failed (open, handshake, a read or write, its microphone) is tried again
# after these delays while its receiver stays plugged in; the Baseus pen never waits for it.
PV60_RETRY = (2, 5, 15, 30, 60)
PV60_STABLE = 60   # s ready before a failure starts the delays from the first one again
# Its vendor interface not enumerated while the core still lists its receiver (re-enumerating after
# a USB blip): looked for again this often, not counted as a failure, for up to the window.
PV60_MISSING_POLL = 1.0
PV60_MISSING_WINDOW = 30.0
PV60_REENUMERATING = "PV60 接收器正在重新连接；稍后自动重试"
# A microphone that failed beside a standing-by PV60 (or a close that timed out) is tried again.
STANDBY_RETRY = 5
PV60_GONE = "PV60 接收器已拔出，本段已取消"
# The PV60 endpoint is digital silence (peak 0-1) while the pen microphone is off: a buffer
# louder than this during its recording shows the microphone came on, and its resends stop.
PV60_HEARD_PEAK = 3
# A PV60 recording is 'warming' (MIC_ON written, nothing heard yet) until its first fresh audible
# buffer ('live': the core plays the start cue then). After this long without one it says 'slow' -
# honestly: the microphone is still opening, the resends go on.
PV60_SLOW_MIC = 1.2
# The pen's stream can fall back to digital zero in the middle of a recording. After it was heard
# and before the stop key, this long of digital zero (peak <= 1) asks for one more MIC_ON: at least
# PV60_REFRESH_GAP apart, at most PV60_REFRESH_MAX per recording. Repeated ONs are idempotent and
# only go out in silence, so nothing being said is cut.
PV60_ZERO_REFRESH = 1.5
PV60_REFRESH_GAP = 2.0
PV60_REFRESH_MAX = 3
# The trace's per-recording activity strip (levels only): one character per ACTIVITY_STEP s,
# █ loud (RMS >= ACTIVITY_LOUD: speech, not the open microphone's floor), ▁ quiet but not zero, · zero.
ACTIVITY_STEP = 0.25
ACTIVITY_LOUD = 150
ACTIVITY_CELLS = 2400  # 10 min
# The wizard's meter while paused: the PV60 endpoint is silent before the handshake, and the pen
# microphone is switched on only for a recording.
PV60_METER_NOTICE = "PV60 的麦克风只在启用语音后、按下语音键录音时打开，此时试不了音"


def backend_label(backend):
    """The name the UI and state messages use for the engine: a built-in engine's label
    (豆包语音 / 阿里云百炼), the driven app for the hotkey bridge (闪电说), else OpenLess."""
    label = getattr(backend, 'label', None)
    if isinstance(label, str) and label:
        return label
    if getattr(backend, 'external', False):
        name = getattr(backend, 'name', None)
        if isinstance(name, str) and name:
            return name
    return 'OpenLess'


def handed_to(name):
    """'已交给闪电说' / '已交给 Typeless': a Latin name keeps a space from the Chinese."""
    return '已交给' + (' ' if name[:1].isascii() else '') + name


def report_code(event):
    path = event.get("path", "").upper()
    if event.get("kind") != 2 or "VID_ABC8&PID_CA08&MI_03" not in path:
        return None
    try:
        report = bytes.fromhex(event.get("hex", ""))
    except ValueError:
        return None
    # Measured on the user's BS-OH085. Ignore padding and the neutral report.
    # Byte 3 is battery telemetry (observed 0x4c and 0x64); it is not
    # part of the key signature. Keep the remaining measured framing strict.
    if (len(report) < 7 or report[:3] != bytes.fromhex("0a0100") or
            report[4] != 0xff or report[6] != 0):
        return None
    return report[5]


def decode_report(event):
    # Firmware owns the short-press latch: 74 starts, 75 stops. Treating only
    # 74 as a software toggle loses every other tap and can invert mic state.
    # Confirmed with alternating live reports and original resolveKey branches.
    return {0x74: "start", 0x75: "stop", 0x76: "start", 0x77: "stop"}.get(report_code(event))


# The sender of a hardware key: its model, its receiver (a target from bridge.instances, None
# when unknown), for the PV60 the session's connection epoch, and whether a recording (or a
# reconnect) was under way when the key was handed over (`busy`). A UI command has none.
WAITING_FOR_PEN = '还没有插入翻页笔的接收器，插上后会自动接通'
Pen = namedtuple('Pen', 'model receiver epoch busy front', defaults=(False, ()))
# A Baseus key whose receiver the core could not tell (its path not mapped yet): with several
# receivers it may be any of the pens, so it never matches a recording and starts none.
UNKNOWN_RECEIVER = {'id': None, 'parent': None, 'unknown': True}
UNKNOWN_RECEIVER_NOTICE = "暂时认不出是哪个接收器的按键；请稍等几秒再按"
# A press that started nothing: ('refused', {reason, pen, owner, key, latched, message}), decided from
# the state at the press (build/audit-0.12/CONTRACT.md). The core words it (who records, what to do);
# `message` is the plain fallback for a core or a window that does not know the reason.
REFUSAL_NOTICES = {
    'other_pen': '{owner}正在录音；等它说完再按{key}',
    'starting': '{owner}正在开始录音；等它说完再按{key}',
    'tail': '{owner}正在收尾；稍等一下再按{key}',
    'processing': '上一段还在识别；稍等几秒再按{key}',
    'paused': '语音输入已暂停；启用后再按{key}',
    'reconnecting': '语音连接尚未恢复，正在自动重连；稍后再按{key}',
    'pv60_not_ready': 'PV60 还没准备好；几秒后再按语音键',
    'pv60_retrying': 'PV60 接收器连接失败，正在自动重试；稍后再按语音键',
    'unknown_receiver': UNKNOWN_RECEIVER_NOTICE,
    'engine_busy': OTHER_DEVICE_NOTICE,
    'key_test': '配置向导正在测试按键；这一下不会录音',
}
MODEL_NAMES = {'baseus': 'BS-OH085', 'pv60': 'PV60'}


def refusal_message(reason, owner_model=None, key=None, pen_model=None):
    """The plain Chinese fallback of a refusal: 'PV60 正在录音；等它说完再按 ⑥'."""
    who = MODEL_NAMES.get(owner_model, '另一支笔')
    if owner_model == 'baseus' and pen_model == 'baseus':
        who = '另一支 ' + who  # another receiver's Baseus pen
    who += ' ' if who[-1:].isascii() else ''
    if key and not '一' <= key[0] <= '鿿':
        key = ' ' + key  # '再按 ⑥', but '再按语音键'
    return REFUSAL_NOTICES.get(reason, BUSY_NOTICE).format(owner=who, key=key or '')


def pen_info(pen):
    """{'model', 'receiver'} of a press's sender (None / None: the UI)."""
    if pen is None:
        return {'model': None, 'receiver': None}
    return {'model': pen.model, 'receiver': (pen.receiver or {}).get('id')}


class Preroll:
    """The newest audio of one pen, at most `seconds` of it (16 kHz S16LE mono)."""

    def __init__(self, seconds=PREROLL_SECONDS):
        self.limit = int(seconds * RATE) * 2
        self.chunks = deque()
        self.size = 0

    def append(self, pcm):
        self.chunks.append(pcm)
        self.size += len(pcm)
        while len(self.chunks) > 1 and self.size > self.limit:
            self.size -= len(self.chunks.popleft())

    def take(self):
        chunks = list(self.chunks)
        self.clear()
        return chunks

    def clear(self):
        self.chunks.clear()
        self.size = 0


class Controller:
    # Read before __init__ has set them on bare instances (tests build some with __new__).
    phase = 'disconnected'
    device = 'auto'
    hardware = pv60_capture = pv60_receiver = baseus_present = last_source = unheard = None
    cut_at = cut_marker = heard_at = tail_stats = mic_state = timing = pv60_missing_since = None
    receivers_known = False

    def __init__(self, notify, backend=None, capture_factory=AudioCapture, device='baseus', mode='toggle'):
        self.notify = notify
        self.backend = backend or OpenLessBackend()
        self.capture_factory = capture_factory
        try:
            parameters = inspect.signature(capture_factory).parameters
        except (TypeError, ValueError):
            parameters = {}
        self.factory_takes_target = 'target' in parameters
        self.factory_takes_device = 'device' in parameters
        self.factory_takes_settle = 'settle' in parameters
        # The user's preferred device ('auto', 'baseus' or 'pv60') no longer decides which pen
        # listens - both do - only what the wizard's meter falls back to. `mode` is kept as the
        # core hands it over, but the PV60 voice key always toggles (one press starts, the next
        # ends): its firmware sends the down and up edges 20-25 ms apart at the press, so 'hold'
        # would end every recording at once.
        self.device = device if device == 'auto' else get_profile(device)['id']
        self.mode = mode
        # Several Baseus receivers: its microphone stays open on one of them (capture_target,
        # {'id', 'parent'} from bridge.instances); a record key on another moves it.
        self.capture_target = None
        self.session_receiver = None
        self.route_of = None       # event -> target, set by the core
        self.default_route = None  # device -> target to open when arming
        self.follow = None         # receiver id -> the id that pen goes by now, set by the core
        # Which pens are plugged in (receivers(), from the core): until it says, the Baseus
        # microphone opens as before and the PV60 stands by only when it is the preferred device.
        self.receivers_known = False
        self.baseus_present = None
        self.pv60_receiver = None  # its target ({'id', 'parent'}) while plugged in
        self.baseus_retry_at = 0.0
        # PV60 standby: its HID session (hardware) and its microphone, kept while the voice is
        # armed and its receiver is plugged in. Its failures never touch the Baseus pen.
        self.hardware = None
        self.pv60_capture = None
        self.pv60_target = None
        self.pv60_ready = False    # handshake done and its microphone open: a press may start
        self.pv60_epoch = 0
        self.pv60_seen = None
        self.pv60_state, self.pv60_message = 'absent', ''
        self.pv60_retry_at = 0.0
        self.pv60_failures = 0
        self.pv60_ready_at = None
        self.pv60_missing_since = None  # its interface first found missing while its receiver is listed
        self.pv60_stuck = False    # a close that timed out: retried; never a second session beside it
        # (kind, data) from device threads - 'pv60_ready', 'pv60_failed', 'audio_error' - on a lane of
        # their own: never lost to a full command queue, handled before the next command.
        self.side_events = deque()
        self.clock = time.monotonic  # PV60 retry scheduling
        self.abort = threading.Event()
        self.capture = None
        self.commands = queue.Queue(maxsize=300)
        self.closing = threading.Event()
        self.shutdown_released = False
        self.overflow = threading.Event()
        self.audio_lock = threading.Lock()
        # The recording's owner: {'model', 'id', 'epoch', 'receiver', 'recording', 'pressed', 'stop',
        # 'off'} and, once they happen, 'finish' (the owner pressed again during the tail), 'cut'
        # ((why, when) the audio was cut), 'off_at' and 'latch' (a Baseus latch this session switched
        # on, until the pen's own 75 / 7b). Reserved under owner_lock by the PV60's HID thread and
        # the controller thread alike; never held while waiting, notifying or closing anything.
        self.owner_lock = threading.Lock()
        self.owner = None
        self.recordings = itertools.count(1)
        # A session capture's buffers carry its pen and the generation fixed when it was made.
        self.capture_serial = itertools.count(1)
        self.capture_gens = {'baseus': None, 'pv60': None}
        self.prerolls = {'baseus': Preroll(), 'pv60': Preroll()}
        self.rec_source = None     # the pen whose buffers the recording takes
        self.unheard = None        # a PV60 recording whose pen microphone has not been heard yet
        self.heard_at = None       # ...and when it was (monotonic; None: not yet)
        self.mic_state = None      # a PV60 recording's microphone: 'warming' | 'live' | 'slow' (state)
        self.initial = []          # its pre-roll, sent once the engine has started
        self.cutting = False       # the tail is cut: buffers queued before the cut still go out
        self.cut_at = None         # ...those captured up to this time (monotonic), not later ones
        self.cut_marker = None     # the cutoff marker still to be queued (the queue was full)
        self.rec_stats = None      # a PV60 recording's levels before the DSP (trace only)
        self.tail_stats = None     # a PV60 recording's activity, tail and refreshes (trace only)
        self.timing = None         # this session's latency marks (session_metrics 'latency')
        self.last_source = None    # the pen pressed last (the wizard's meter follows it)
        self.accept_audio = False
        self.generation = 0
        self.want_armed = False
        self.phase = "disconnected"
        self.waiting = None        # what the last state waits for ('pen': on, no receiver plugged in)
        self.stop_at = None
        self.processing_at = None
        self.recording_at = None
        self.last_retry = 0
        self.last_error = ""
        self.last_codes = {}  # HID path -> last vendor code: each receiver has its own edges
        self.last_meter = 0
        self.voice_levels = deque(maxlen=6500)
        self.destination = 'input'
        self.session_destination = 'input'
        self.session_source = 'key'  # 'quick' = a ⑦ quick note
        self.note_category = 'idea'
        self.session_category = 'idea'
        self.speech_meter = None
        # 气声 front end (prefs voice.whisper: auto/on/off), read when a session starts.
        self.whisper_mode = 'auto'
        self.dsp = WhisperDSP()
        self.whisper_announced = False
        # Opt-in debug recordings (bridge.diagnostics; the core sets it, prefs
        # diagnostics.save_audio): the raw and the sent audio of each session. None: off.
        self.diagnostics = None
        self.message = ''
        self.session_id = None
        self.remote_text = ''
        # PV60 hooks, set by the core. on_device_key(device, code, down) runs on the HID thread and
        # must only enqueue; on_voice_key(device, down, at) runs here (key log, key probe).
        self.on_device_key = None
        self.on_voice_key = None
        self.pv60_trace = None  # bridge.pv60_trace.PV60Trace for PV60 sessions (None: no trace)
        # Setup wizard: test recordings (nothing typed or saved) and a volume meter while
        # no recording runs. meter_capture is opened only when the voice is paused.
        self.test_until = 0.0
        self.session_test = False
        self.meter_until = 0.0
        self.meter_capture = None
        self.meter_retry = 0.0
        self.last_meter_idle = 0.0
        # Latching presses (⑥ 74, ⑦ 7a) that switched a pen microphone on without starting a
        # session - refused (busy, a note with the hotkey bridge) or the wizard's key test - and
        # sessions a latch started that ended without the pen's own 75 / 7b (cancel, a failure,
        # the UI's stop, a time limit). receiver id -> 'refused' | 'tested' | 'ended': that pen's
        # next mic-off report (75 / 7b) is no lost start, so it gets no "start signal lost" hint.
        self.quiet_latch = {}
        self.quiet_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="baseus-sessions", daemon=True)
        self.thread.start()

    # -- engine-aware wording ----------------------------------------------------------
    def _label(self):
        return backend_label(self.backend)

    def _external(self):
        return bool(getattr(self.backend, 'external', False))

    def _cloud(self):
        return getattr(self.backend, 'partial_source', None) == 'cloud'

    # -- setup wizard ------------------------------------------------------------------
    def test_mode(self, enabled, seconds=TEST_WINDOW):
        """Wizard: recordings started in the next `seconds` are tests. Nothing is typed (an
        external app still types into the focused field - the wizard's own box) and nothing
        is saved as a note; the result is marked `test`."""
        self.test_until = time.monotonic() + seconds if enabled else 0.0

    def _testing(self):
        return self.test_until > time.monotonic()

    def meter(self, seconds):
        """Wizard: report the microphone level ('level' events, 10 Hz) for `seconds` (0 stops)
        while no recording runs. With the voice paused a capture is opened only for this."""
        self.meter_until = time.monotonic() + seconds if seconds and seconds > 0 else 0.0
        try:
            self.commands.put_nowait(('meter', None))
        except queue.Full:
            pass

    def _metering(self):
        return self.meter_until > time.monotonic()

    # -- latching presses that started nothing ---------------------------------------------
    def _latch_key(self, receiver):
        target = receiver if receiver is not None else self.capture_target
        return self._goes_by(target.get('id') if isinstance(target, dict) else None)

    def _goes_by(self, rid):
        return rid if self.follow is None else self.follow(rid)

    def latch_unused(self, receiver, reason='refused'):
        """A latching press switched this pen's microphone on but started no session."""
        with self.quiet_lock:
            if len(self.quiet_latch) > 32:
                self.quiet_latch.clear()
            self.quiet_latch[self._latch_key(receiver)] = reason

    def latch_hint(self, receiver):
        """This pen sent a mic-off report (75 / 7b). Which hint fits: 'lost' (no session was
        running and its start report never arrived), 'tested' (the wizard's key test switched it
        on), 'refused' (its press was refused: this one only switched the latch off) or 'ended'
        (a session it started ended without its 75: the latch was still on), or None while the
        wizard tests the keys. Always forgets the pen's remembered press."""
        key, reason = self._latch_key(receiver), None
        with self.quiet_lock:
            # (Remembered under the id the pen had at that press: its receiver may be told since.)
            for rid in [rid for rid in self.quiet_latch if self._goes_by(rid) == key]:
                reason = self.quiet_latch.pop(rid)
        if self._metering():
            return None
        return reason or 'lost'

    def _latch_off(self, data, key):
        """Controller thread: a Baseus 75 (⑥) or 7b (⑦), after its 'stop'. A latch that was
        refused or left on by an ended session says 'latch_off' (the pen reported its microphone
        off; `idle`: nothing records now); a lost start or the wizard's key test the old hints."""
        hint = self.latch_hint(self._receiver(data))
        if hint in ('refused', 'ended'):
            self.notify('latch_off', {'pen': pen_info(data if isinstance(data, Pen) else None),
                                      'idle': self.phase == 'idle', 'key': key, 'reason': hint})
        elif self.phase == 'idle' and hint:
            if key == '⑦':
                self.notify('mic_off', QUICK_TESTED_MIC_OFF_NOTICE if hint == 'tested' else QUICK_MIC_OFF_NOTICE)
            else:
                self.notify('mic_off', TESTED_MIC_OFF_NOTICE if hint == 'tested' else MIC_OFF_NOTICE)

    def _sync_meter(self, force=False):
        """Controller thread: the wizard's microphone check. While the voice is armed the levels
        come from the open capture of the pen it names (_meter_source): never a second capture
        on the same endpoint. Only while paused is a capture opened for the meter alone."""
        now = time.monotonic()
        wanted = self.meter_until > now
        armed = self.capture is not None or self.pv60_capture is not None or self.phase in ARMED
        if self.meter_capture is not None:
            if not wanted or armed:
                self._close_meter()
            return
        if not wanted:
            return
        if armed:
            if force:
                self.notify('meter', {'ok': True, 'message': '', 'source': self._meter_source()})
            return
        if not force and now < self.meter_retry:
            return
        self.meter_retry = now + 3
        source = self._meter_source()
        if source == 'pv60':
            self.notify('meter', {'ok': False, 'message': PV60_METER_NOTICE, 'source': source})
            return
        target = None
        if self.default_route is not None:
            try:
                target = self.default_route(source)
            except Exception:
                target = None
        try:
            capture = self._open_capture(target, SETTLE, self._meter_audio, self._meter_failed, device=source)
            self.meter_capture = capture
            capture.start()
        except Exception as exc:
            self._close_meter()
            self.notify('meter', {'ok': False, 'message': str(exc), 'source': source})
            return
        self.notify('meter', {'ok': True, 'message': '', 'source': source})

    def _meter_source(self):
        """The pen the wizard's meter listens to: the one pressed last, else the preferred one,
        else one that is plugged in - with the voice armed, one whose capture is open."""
        armed = self.capture is not None or self.pv60_capture is not None
        preferred = None if self.device == 'auto' else self.device
        for source in (self.last_source, preferred, 'baseus', 'pv60'):
            if source is None:
                continue
            if armed:
                if (self.capture if source == 'baseus' else self.pv60_capture) is not None:
                    return source
            elif (source == 'pv60' and self._pv60_here()) or (source == 'baseus' and self.baseus_present is not False):
                return source
        return 'baseus'

    def _close_meter(self):
        capture = self.meter_capture
        if capture is not None:
            try:
                capture.close()
            except Exception:
                return False
            self.meter_capture = None
        return True

    def _meter_audio(self, pcm):
        # Capture thread of the meter-only capture: volume numbers, nothing is kept.
        now = time.monotonic()
        if self.meter_until > now and now - self.last_meter_idle >= METER_EVERY:
            self.last_meter_idle = now
            self.notify('level', min(1.0, audioop.rms(pcm, 2) / 8000))

    def _meter_failed(self, message):
        try:
            self.commands.put_nowait(('meter_error', message))
        except queue.Full:
            pass

    def _state(self, phase, message="", waiting=None):
        self.phase = phase
        self.message = message
        self.waiting = waiting
        busy = phase in ("starting", "recording", "processing")
        value = {"phase": phase, "message": message,
                 "destination": self.session_destination if busy else self.destination}
        if waiting:
            value["waiting"] = waiting  # 'pen': on, with no receiver plugged in yet (no error, and no pause)
        if busy and self.dsp.engaged:
            value["whisper"] = True  # this session lifts soft / whispered speech
            self.whisper_announced = True
        owner = self.owner
        if busy and owner is not None:
            value["owner"] = {'model': owner['model'], 'receiver': owner['id']}
            if phase == 'recording':
                if owner['model'] == 'pv60':
                    value["mic"] = self.mic_state or 'warming'  # the core's start cue waits for 'live'
                if owner['stop'] is not None and not owner.get('cut'):
                    value["tail"] = True  # stopped: the last syllable is still coming in
        self.notify("state", value)

    def command(self, action, completion=None, receiver=None, model=None, epoch=None, busy=None):
        """`model` names the pen that sent a key and `receiver` which of its receivers (a target
        from bridge.instances, None when unknown); `epoch` the PV60 connection a key came from;
        `busy` whether a recording was under way at the press (None: now). Without a model it is
        the UI's own command: its stop ends whatever records."""
        # Preserve the user's pause intention even if an error clears queued work.
        if action == "disarm":
            self.want_armed = False
        elif action == "arm":
            self.want_armed = True
        if action in ('cancel', 'disarm'):
            self.abort.set()
            revoke = getattr(self.backend, 'revoke', None)
            if revoke is not None:
                revoke()   # a built-in engine types nothing of this recording from now on
            # Under the lock a PV60 press reserves with: one reserving right now is either refused
            # (it sees abort) or done, and its recording is cut here (owner_lock, then audio_lock).
            with self.owner_lock:
                with self.audio_lock:
                    self.accept_audio = False
                    self.generation += 1
                    for preroll in self.prerolls.values():
                        preroll.clear()
            self._mic_off(action)  # the PV60's microphone goes off now, not after a slow start
        if model is None and receiver is not None and action != 'route':
            model = 'baseus'  # only a pen's key names a receiver
        if model == 'baseus' and receiver is None and self.route_of is not None:
            receiver = UNKNOWN_RECEIVER  # the core could not tell which receiver sent it
        # A press is judged by the moment it was made: one made while busy is refused when it comes
        # up, never started as the next recording once the controller is idle again (_reserve).
        if busy is None:
            busy = self._busy_now()
        front = self._front() if model is not None and action in ('stop', 'stop_note', 'toggle') else ()
        data = (self._pen(model, receiver, epoch)._replace(busy=busy, front=front)
                if model is not None else receiver if receiver is not None else completion)
        try:
            self.commands.put_nowait((action, data))
        except queue.Full:
            self.overflow.set()
            if completion is not None:
                completion.set_exception(RuntimeError('控制队列已满，请稍后重试'))

    def _front(self):
        """Any thread, at a key that may end a recording: the window its text belongs to, (window,), for
        _request_stop. () with an engine that does not ask."""
        front = getattr(self.backend, 'front', None)
        return (front(),) if front is not None else ()

    def _busy_now(self):
        """Any thread: why a press made now could not start (a recording is reserved, under way or
        being recognised, or the voice is not ready) - a refusal reason, truthy - else False. Read
        under the lock the PV60's HID thread reserves recordings with."""
        with self.owner_lock:
            if self.phase == 'idle' and self.owner is None:
                return False
            return self._why_refused() or 'processing'

    def _why_refused(self):
        """owner_lock held: why a press that is not the recording's own cannot start now, from the
        real state (a refusal reason; None: nothing in the way)."""
        if not self.want_armed or self.closing.is_set():
            return 'paused'
        if self.abort.is_set() or self.phase in ('disconnected', 'error'):
            return 'reconnecting'  # a cancel re-arming, or the engine not (yet) connected
        owner = self.owner
        if owner is not None:
            if owner['stop'] is not None:
                return 'processing' if owner.get('cut') or self.phase == 'processing' else 'tail'
            return 'other_pen' if self.phase == 'recording' else 'starting'
        if self.phase == 'processing':
            return 'processing'
        if self.phase in ('starting', 'recording'):
            return 'other_pen'
        return None

    def _refused(self, reason, pen=None, key=None, latched=False):
        """A press that started nothing says why: ('refused', {reason, pen, owner, key, latched,
        message}). `key`: '⑥' / '⑦' / '语音键' (None: the UI, a learned key); `latched`: a Baseus
        74 / 7a, whose pen microphone the firmware has switched on."""
        owner = self.owner
        model = owner['model'] if owner is not None else None
        self.notify('refused', {
            'reason': reason, 'pen': pen_info(pen),
            'owner': {'model': model, 'receiver': owner['id']} if owner is not None else None,
            'key': key, 'latched': bool(latched),
            'message': refusal_message(reason, model, key, getattr(pen, 'model', None))})

    def _pen(self, model, receiver=None, epoch=None):
        """A hardware key's sender. A PV60 key is the one receiver's, from the connection `epoch`
        (None: the running one); a key from an earlier connection never acts on a later one."""
        if model == 'pv60':
            return Pen('pv60', self.pv60_target, self.pv60_epoch if epoch is None else epoch)
        return Pen(model, receiver, None)

    @staticmethod
    def _receiver(data):
        return data.receiver if isinstance(data, Pen) else data

    def disarm_and_wait(self, timeout=4):
        """Confirm this queued pause completed, not merely an earlier idle state."""
        if self.closing.is_set() or not self.thread.is_alive():
            raise RuntimeError('语音控制器已退出')
        completion = Future()
        self.command('disarm', completion)
        try:
            completion.result(timeout)
        except TimeoutError:
            raise RuntimeError('翻页笔尚未完全释放，请稍后再试') from None
        if self.phase != 'disconnected' or self.want_armed or self.capture or self.hardware or self.pv60_capture:
            raise RuntimeError('翻页笔尚未完全释放，请稍后再试')

    def set_destination(self, destination, category='idea'):
        if destination not in ('input', 'notes'):
            raise ValueError('不支持的文字去向')
        if self.phase in ('disconnected', 'error') and self.capture is None:
            # No session can start before the next arm, and every session copies the
            # destination when it starts: no need to queue behind a slow reconnect.
            self.destination = destination
            self.note_category = category if category in ('idea', 'paper') else 'idea'
            return destination
        completion = Future()
        self.commands.put(('destination', (destination, category, completion)), timeout=1)
        try:
            return completion.result(timeout=12)
        except TimeoutError:
            completion.cancel()
            raise

    def on_hid(self, event):
        # Baseus keys count whatever device is preferred: both pens stand by.
        code = report_code(event)
        if code is None:
            return
        path = event.get("path", "")
        if code == 0:
            self.last_codes.pop(path, None)
            return
        if code == self.last_codes.get(path):
            return
        if len(self.last_codes) > 64:
            self.last_codes.clear()
        self.last_codes[path] = code
        self.last_source = 'baseus'
        action = decode_report(event)
        if action:
            busy = self._busy_now()  # at the press, before the notice and the routing hook run
            self.notify("key", action)
            receiver = self.receiver_of(event)
            # 74 latches the pen microphone on: remembered if it starts no session.
            self.command('latch_start' if code == 0x74 else action, receiver=receiver, model='baseus', busy=busy)
            if code == 0x75:
                self.command("latch_off", receiver=receiver, model='baseus')  # after the stop: idle check

    def forget_paths(self, present):
        """Receivers that went away (paths not in `present`, upper-case): forget their
        half-finished key edges so the first press after re-plugging is not a repeat."""
        for path in list(self.last_codes):
            if path.upper() not in present:
                self.last_codes.pop(path, None)

    def receiver_of(self, event):
        """Which receiver sent this event (None when unknown or not wired)."""
        hook = self.route_of
        if hook is None:
            return None
        try:
            return hook(event)
        except Exception:
            return None

    def select_device(self, device, mode='toggle'):
        """The preferred device ('auto', 'baseus', 'pv60') and the PV60 voice key's mode (an older
        'hold' is still accepted, and records like 'toggle': _arbitrate). Never on a key path: both
        pens stand by whatever is preferred."""
        if device != 'auto':
            get_profile(device)
        if mode not in ('hold', 'toggle'):
            raise ValueError('录音方式无效')
        if self.phase != 'disconnected' or self.want_armed or self.capture or self.hardware or self.pv60_capture:
            raise RuntimeError('请先暂停语音输入，再切换设备或录音方式')
        self.device, self.mode = device, mode
        self.last_codes.clear()
        self.capture_target = self.session_receiver = None

    def receivers(self, baseus, pv60):
        """Core (its device thread): which pens are plugged in. `pv60` is the PV60 receiver's target
        ({'id', 'parent'}) or None. Only stored here; the controller thread acts on it."""
        self.baseus_present, self.pv60_receiver = bool(baseus), pv60
        self.receivers_known = True
        try:
            self.commands.put_nowait(('receivers', None))
        except queue.Full:
            pass

    def is_owner(self, model, receiver=None, epoch=None):
        """Whether a key of this pen belongs to the recording that runs (the core's ⑦ notes)."""
        return self._from_owner(self._pen(model, receiver, epoch))

    def busy_elsewhere(self, model, receiver=None, epoch=None):
        """Any thread, at a press: another pen's recording is reserved (a PV60 press may have
        reserved it before its start has run), starting, running or being recognised - then the
        refusal reason (truthy: 'other_pen', 'starting', 'tail', 'processing' ...), else False."""
        with self.owner_lock:
            if self.owner is None and self.phase not in ('starting', 'recording', 'processing'):
                return False
            if self._from_owner(self._pen(model, receiver, epoch)):
                return False
            return self._why_refused() or 'processing'

    def pv60_view(self):
        """Any thread: the PV60 standby for the device page and status.json - its state, why it
        last failed and what the receiver showed (PV60Session.status). Plain reads only."""
        view = {'state': self.pv60_state, 'message': self.pv60_message}
        status = getattr(self.hardware, 'status', None)
        if callable(status):
            try:
                view.update(status())
            except Exception:
                pass
        return view

    # -- PV60 standby ------------------------------------------------------------------
    def _pv60_here(self):
        """A PV60 receiver is plugged in; before the core has said so, the preferred device counts."""
        if self.receivers_known:
            return self.pv60_receiver is not None
        return self.device == 'pv60'

    def _no_pen(self):
        """The core has said which receivers are plugged in, and there is none of either model."""
        return self.receivers_known and self.pv60_receiver is None and not self.baseus_present

    def _sync_pv60(self):
        """Controller thread, every pass: one PV60 session while the voice is on (want_armed) and its
        receiver is plugged in, whatever device is preferred - also while the engine is failing or
        reconnecting, so its presses are still seen and told why nothing records. Starting never
        waits (begin(); ready or failure come back queued); a failed one is tried again after
        PV60_RETRY."""
        here = self._pv60_here()
        target = self.pv60_receiver if self.receivers_known else None
        if (target or {}).get('id') != self.pv60_seen:
            # Plugged in (again) or on another port: a fresh start, no waiting out old failures.
            self.pv60_seen = (target or {}).get('id')
            self.pv60_failures, self.pv60_retry_at = 0, 0.0
            self.pv60_missing_since = None
        session = self.hardware
        if session is not None or self.pv60_capture is not None:
            # A pause, quitting or an unplug release it (_disconnect); here only its receiver going
            # (or changing) and a close that timed out.
            moved = session is not None and (target or {}).get('id') != (session.receiver or {}).get('id')
            if here and not moved and not self.pv60_stuck:
                closing = getattr(session, 'closing', None)
                if (session is not None and self.pv60_capture is None and getattr(session, 'handshaken', False)
                        and not getattr(session, 'error', None) and not (closing is not None and closing.is_set())
                        and self.want_armed and self.phase in ARMED and not self.closing.is_set()):
                    # Ready is level-triggered: a ready event drained while the phase was not armed
                    # (during a cancel, an engine failure) opens its microphone now.
                    self._pv60_up(self.pv60_epoch)
                return
            if self.pv60_stuck and self.clock() < self.pv60_retry_at:
                return
            if not here or moved:
                self._drop_pv60_owner(PV60_GONE)
            self._pv60_release('unplugged' if not here else 'receiver changed' if moved else 'released again')
            if not self.pv60_stuck:
                self.pv60_state, self.pv60_message = ('off' if here else 'absent'), ''
            return
        if not (here and self.want_armed and self.phase in ARMED + ('disconnected', 'error')
                and not self.closing.is_set()):
            self.pv60_state, self.pv60_message = ('off' if here else 'absent'), ''
            return
        if self.clock() < self.pv60_retry_at:
            return
        from .pv60 import PV60Session
        self.pv60_epoch += 1
        epoch = self.pv60_epoch
        session = PV60Session(lambda down, at: self._pv60_voice(epoch, down, at),
                              lambda message: self._pv60_event('pv60_failed', (epoch, message)),
                              trace=self.pv60_trace, on_ready=lambda: self._pv60_event('pv60_ready', epoch),
                              epoch=epoch, active=self._pv60_active, off_backstop=PV60_OFF_BACKSTOP,
                              on_backstop=lambda recording: self._pv60_backstop(epoch, recording))
        session.receiver = target
        session.on_key = lambda code, down: self._pv60_key(code, down, epoch)
        self.hardware, self.pv60_target = session, target
        self.pv60_state, self.pv60_message = 'starting', ''
        session.begin()

    def _pv60_event(self, kind, data):
        """Device threads: news on the side lane. A full command queue never turns it into the
        global overflow, which would cancel a Baseus recording for a PV60 failure."""
        self.side_events.append((kind, data))
        try:
            self.commands.put_nowait(('side_events', None))  # wakes the loop now
        except queue.Full:
            pass  # the loop drains the lane on its next pass anyway

    def _drain_side_events(self, pv60_only=False):
        """Controller thread. Before each command (pv60_only): the PV60's news, so a PV60 that
        failed is let go before a press of it would start the engine - none of it raises. After
        the command: the rest too; a Baseus capture error may raise (the voice fails, as before)
        and the command taken from the queue has run by then. Whatever goes wrong with the PV60
        only drops the PV60."""
        kept = []
        while self.side_events:
            kind, data = self.side_events.popleft()
            if kind == 'audio_error':
                if pv60_only:
                    kept.append((kind, data))
                else:
                    self._capture_failed(*data)
                continue
            try:
                if kind == 'pv60_ready':
                    self._pv60_up(data)
                elif kind == 'pv60_heard':
                    self._pv60_heard(data)
                elif kind == 'pv60_audio_error':
                    self._capture_failed(*data)
                elif kind == 'pv60_refused':
                    reason, epoch = data
                    self._refused(reason, Pen('pv60', self.pv60_target, epoch), '语音键')
                elif kind == 'pv60_failed' and data[0] == self.pv60_epoch and self.hardware is not None:
                    self._pv60_drop(data[1])
            except Exception as exc:
                try:
                    self._pv60_drop(str(exc))
                except Exception:
                    with self.owner_lock:
                        self.pv60_ready = False  # even then no press of it claims a recording
        if kept:
            self.side_events.extendleft(reversed(kept))  # back in front, in their order

    def _pv60_up(self, epoch):
        """The PV60 handshake is done: open its microphone (no settle: it is silent until the pen's
        microphone is switched on for a recording). Then a press may start a recording."""
        session = self.hardware
        if session is None or epoch != self.pv60_epoch or self.pv60_capture is not None:
            return
        if not (self.want_armed and self.phase in ARMED):
            return  # _sync_pv60 opens it once the phase is armed again (the session is handshaken)
        began = time.monotonic()
        try:
            self.pv60_capture = self._open_capture(session.receiver, 0, device='pv60')
            self.pv60_capture.start()
        except Exception as exc:
            self._pv60_drop(str(exc))
            return
        endpoint = getattr(self.pv60_capture, 'endpoint', None) or {}
        named = ' '.join(part for part in ('#%s' % endpoint.get('index'), "'%s'" % endpoint.get('name'),
                                           endpoint.get('path')) if part) if endpoint else '(endpoint not reported)'
        self._ptrace('standby ready: capture %s for receiver %s, settle 0, open in %.0f ms; voice key mode %s' % (
            named, (session.receiver or {}).get('parent') or '(by name)', (time.monotonic() - began) * 1000,
            'toggle (单击切换)'))
        with self.owner_lock:
            self.pv60_ready = True
        self.pv60_state, self.pv60_message = 'ready', ''
        self.pv60_ready_at = self.clock()
        self.pv60_missing_since = None

    def _pv60_heard(self, recording):
        """Controller thread (side lane): the PV60 recording's first fresh audible buffer came in.
        While recording, the state says its microphone is 'live' (the core's start cue); a start
        still running picks it up from heard_at (_start). Heard only after the stop key, the state
        stays as it was - no start cue after the stop; heard_at still gives mic_ms."""
        owner = self.owner
        if owner is None or owner['recording'] != recording or self.mic_state == 'live':
            return
        if self.phase == 'recording':
            if owner['stop'] is not None:
                self._trace_heard_late(owner)
                return
            if self.mic_state == 'slow':
                self._ptrace('recording #%d: microphone live after all (%.0f ms after the key)' % (
                    recording, ((self.heard_at or time.monotonic()) - owner['pressed']) * 1000))
            self.mic_state = 'live'
            self._state('recording', self.message)

    def _trace_heard_late(self, owner):
        self._ptrace('recording #%d: microphone heard %.0f ms after the key, only after its stop key: no start cue' % (
            owner['recording'], ((self.heard_at or time.monotonic()) - owner['pressed']) * 1000))

    def _check_mic(self, now):
        """Controller thread: a PV60 recording not heard PV60_SLOW_MIC after its key says so
        ('slow'), once; its resends go on, and the first audible buffer still makes it 'live'.
        Not after its stop key: the resends have ended and only the tail is being collected."""
        owner = self.owner
        if (self.phase != 'recording' or owner is None or owner['model'] != 'pv60' or owner['stop'] is not None
                or self.mic_state != 'warming' or now - owner['pressed'] < PV60_SLOW_MIC):
            return
        self.mic_state = 'slow'
        self._ptrace('recording #%d: microphone not heard %.0f ms after the key; still opening (resends go on)' % (
            owner['recording'], (now - owner['pressed']) * 1000))
        self._state('recording', self.message)

    def _pv60_drop(self, message):
        """Only the PV60 drops: a recording of it fails like any session failure; the Baseus pen,
        the engine and the controller carry on. Tried again while its receiver is plugged in."""
        with self.owner_lock:
            self.pv60_ready = False
        # Its vendor interface was not enumerated (pv60.ReceiverMissing) while the core still
        # lists the receiver: re-enumerating after a USB blip, not a failure of the PV60.
        missing = bool(getattr(self.hardware, 'missing', False)) and self._pv60_here()
        failed = self._drop_pv60_owner(message)
        self._pv60_release('error: ' + message)
        now = self.clock()
        if self.pv60_ready_at is not None and now - self.pv60_ready_at >= PV60_STABLE:
            self.pv60_failures = 0
        self.pv60_ready_at = None
        if missing:
            if self.pv60_missing_since is None:
                self.pv60_missing_since = now
            if now - self.pv60_missing_since < PV60_MISSING_WINDOW:
                self.pv60_retry_at = max(self.pv60_retry_at, now + PV60_MISSING_POLL)
                self.pv60_state, self.pv60_message = 'retrying', PV60_REENUMERATING
                self._ptrace('standby: the PV60 interface is not enumerated although its receiver is listed '
                             '(re-enumerating?); looking again in %.0f s, not counted as a failure (%.0f s so far)' % (
                                 PV60_MISSING_POLL, now - self.pv60_missing_since))
                return
        self.pv60_failures += 1
        delay = PV60_RETRY[min(self.pv60_failures, len(PV60_RETRY)) - 1]
        self.pv60_retry_at = max(self.pv60_retry_at, now + delay)
        self.pv60_state, self.pv60_message = 'retrying', message
        self._ptrace('standby dropped: %s; tried again in %d s while the receiver is listed (failure %d)' % (
            message, delay, self.pv60_failures))
        if self.pv60_failures == 1 and not failed:
            self.notify('notice', message)  # once per run of failures; the device page keeps it

    def _drop_pv60_owner(self, message):
        """The PV60 went while it owned the recording: that recording fails like a session
        failure, and a press whose start is still queued is dropped. One whose stop key was pressed
        (its tail runs) is cut now instead: what came in up to here is queued and still goes to the
        engine. True when it said so."""
        owner = self.owner
        if owner is None or owner['model'] != 'pv60':
            return False
        if self.phase == 'recording' and owner['stop'] is not None:
            self._ptrace('recording #%d: the PV60 went during its tail (%s); what came in is recognised' % (
                owner['recording'], message))
            self._cut('dropped')  # (already cut: its marker is on its way)
            return False
        if self.phase in ('starting', 'recording'):
            self._session_failed(message)
            return True
        if self.phase != 'processing':  # (being recognised: its audio is all there already)
            self._clear_audio('failed: ' + message)
        return False

    def _pv60_release(self, reason):
        """Close the PV60 microphone and session. One whose thread does not exit stays owned and is
        closed again later: never a second session on the same interface."""
        with self.owner_lock:
            self.pv60_ready = False
        stuck = False
        capture = self.pv60_capture
        if capture is not None:
            with self.audio_lock:
                self.capture_gens['pv60'] = None  # its late buffers are dropped from now on
                self.prerolls['pv60'].clear()
            try:
                capture.close()
            except Exception:
                stuck = True
            else:
                self.pv60_capture = None
        session = self.hardware
        if session is not None:
            try:
                session.close(reason)
            except Exception:
                stuck = True
            else:
                self.hardware = None
        self.pv60_stuck = stuck
        if stuck:
            self.pv60_retry_at = self.clock() + STANDBY_RETRY
        return not stuck

    def _pv60_active(self, recording):
        """PV60 HID thread: whether a microphone resend for this recording may still go out."""
        owner = self.owner
        return (owner is not None and owner['recording'] == recording and owner['stop'] is None
                and not owner['off'] and not self.abort.is_set() and not self.closing.is_set())

    def _pv60_voice(self, epoch, down, at):
        """PV60 HID thread, a voice key edge. Ownership is decided at once in memory, with no engine
        call; a finish cuts and asks for OFF without waiting for backend startup. Returns
        ('start', recording) with the ownership reserved and this pen's buffers taken,
        ('stop', recording), ('finish', recording) (pressed again during the tail: cut now),
        ('reject', reason) or ('ignore', None); the controller thread does the rest."""
        lost = None  # a refusal the command queue had no room for
        cut = None
        front = self._front() if down else ()
        with self.owner_lock:
            verdict, value = self._arbitrate(epoch, down)
            if verdict == 'start':
                owner = self.owner = self._new_owner('pv60', self.pv60_target, epoch, pressed=at)
                value = owner['recording']
                with self.audio_lock:  # no buffer can be queued between these two
                    self._enable_recording('pv60')
                    try:
                        self.commands.put_nowait(('pv60_button', (down, at, verdict, value, epoch)))
                    except queue.Full:
                        self.owner = None
                        self._disable_recording()
                        verdict, value = 'reject', 'queue full'
                        lost = 'processing'  # the controller is backed up: said as busy
            else:
                if verdict == 'stop':
                    self.owner['stop'] = at  # even before the engine has confirmed the start
                    self.owner['front'] = front
                elif verdict == 'finish':
                    self.owner['finish'] = at
                    with self.audio_lock:
                        cut = self._cut_locked('finish', at)
                try:
                    self.commands.put_nowait(('pv60_button', (down, at, verdict, value, epoch)))
                except queue.Full:
                    # A stop / finish stays on the owner (_run); a refusal still gets said (side lane).
                    if verdict == 'reject' and down:
                        lost = value
        if cut is not None:
            self._after_cut(cut)
        if lost is not None:
            self._pv60_event('pv60_refused', (lost, epoch))  # outside the lock: the controller says it
        return verdict, value

    def _pv60_backstop(self, epoch, recording):
        """HID thread: cut before its hard OFF, even if backend startup blocks the controller."""
        with self.owner_lock:
            with self.audio_lock:
                owner = self.owner
                if (owner is None or owner['model'] != 'pv60' or owner['epoch'] != epoch
                        or owner['recording'] != recording or owner['stop'] is None or owner.get('cut')
                        or not self.accept_audio or self.rec_source != 'pv60'):
                    return
                cut = self._cut_locked('stalled', time.monotonic())
        if cut is not None:
            self._after_cut(cut)

    def _arbitrate(self, epoch, down):
        """owner_lock held: what a PV60 voice key edge does now. The voice key always toggles: its
        up edge arrives 20-25 ms after the down edge whatever the press, so it decides nothing."""
        owner = self.owner
        mine = owner is not None and owner['model'] == 'pv60' and owner['epoch'] == epoch
        if not down:
            return 'ignore', None
        if mine:
            if owner['stop'] is None:
                return 'stop', owner['recording']
            if not owner.get('cut') and self.accept_audio and self.rec_source == 'pv60':
                return 'finish', owner['recording']  # its tail runs: end it now, keep what came in
            return 'reject', 'processing'  # being recognised, as ⑥ on the Baseus pen
        if owner is not None:
            # Another pen records (or an earlier connection's): never ends it, never queued as the next one.
            return 'reject', self._why_refused() or 'other_pen'
        if not self.want_armed or self.closing.is_set():
            return 'reject', 'paused'
        if self.abort.is_set() or self.phase in ('disconnected', 'error'):
            return 'reject', 'reconnecting'
        if not self.pv60_ready or epoch != self.pv60_epoch:
            return 'reject', 'pv60_retrying' if self.pv60_state == 'retrying' else 'pv60_not_ready'
        if self._metering():
            return 'reject', 'key_test'  # the setup wizard shows the press; nothing records
        if self.phase != 'idle':
            return 'reject', self._why_refused() or 'processing'
        return 'start', None

    def _pv60_edge(self, down, at, verdict, value, epoch):
        """Controller thread: what the HID thread decided for a PV60 voice key edge."""
        hook = self.on_voice_key
        if hook is not None:
            try:
                hook('pv60', down, at)
            except Exception:
                pass  # the key log can never fail a recording
        self.notify('key', 'start' if down else 'stop')  # setup wizard step 1 shows the press
        if down:
            self.last_source = 'pv60'
        if verdict == 'start':
            self._start(claim=value)
        elif verdict == 'stop':
            owner = self.owner
            if owner is not None and owner['recording'] == value and self.phase == 'recording':
                self._request_stop()
        elif verdict == 'finish':
            owner = self.owner
            if owner is not None and owner['recording'] == value and self.phase == 'recording':
                self._cut('finish')
        elif verdict == 'reject' and down and value != 'queue full':
            # Said now; it never starts a recording later.
            self._refused(value, Pen('pv60', self.pv60_target, epoch), '语音键')

    def _pv60_key(self, code, down, epoch=None):
        # Runs on the PV60 HID thread; the callback must only enqueue work. `epoch`: the session's.
        self.last_source = 'pv60'
        callback = self.on_device_key
        if callback:
            callback('pv60', code, down, epoch)

    def _toggle(self, pen=None):
        """`pen`: a hardware key's sender (None: the UI) - it may only end its own recording."""
        if self.phase == "recording":
            if self._from_owner(pen):
                self._request_stop(pen.front if pen is not None else ())
            elif pen is not None:
                with self.owner_lock:
                    reason = self._why_refused() or 'other_pen'
                self._refused(reason, pen)
        else:
            self._start(pen=pen)

    def _tail(self):
        return TAILS.get(self.rec_source or self._owner_model(), TAILS['baseus'])

    def _tail_point(self):
        """Current capture deadline, also before the controller has handled a PV60 stop edge.
        Only the capture thread advances an adaptive deadline, under audio_lock."""
        owner = self.owner
        if owner is not None and owner['stop'] is not None:
            return owner.get('tail_point', owner['stop'] + self._tail())
        return self.stop_at

    def _request_stop(self, front=(), button=False):
        """End the recording after its pen's tail (TAILS): the last syllable is still on its way.
        A PV60 stop counts from its press, even when the engine was still starting then. The
        capture thread cuts once it passes the cut point (_audio); a capture that stalls is cut
        CUT_STALL later (_run). The state says the tail runs. `front`: the window in front at the
        press (_front); `button`: ended with 说完了 in DotVoice's own window."""
        if self.stop_at is None:
            owner = self.owner
            if owner is not None and owner['stop'] is None:
                owner['stop'] = time.monotonic()  # no PV60 microphone resend after a stop
            stopping = getattr(self.backend, 'stopping', None)
            if stopping is not None:
                # A built-in engine types into the window in front at the press, whatever is there later.
                front = front or (owner or {}).get('front') or ()
                stopping(*front, **({'button': True} if button else {}))
            pressed = owner['stop'] if owner is not None else time.monotonic()
            self.stop_at = pressed + self._tail()  # the cut point (capture time)
            if self.phase == 'recording' and owner is not None and not owner.get('cut'):
                self._state('recording', '正在收尾…')

    def _owner_model(self):
        owner = self.owner
        return owner['model'] if owner is not None else None

    # -- audio ------------------------------------------------------------------------
    def _audio(self, pcm, source=None, generation=None, began=None):
        """Capture threads. `source` and `generation` were fixed when the capture was made: a late
        buffer from a capture that was closed or replaced is dropped, another pen's buffers only
        refresh its own pre-roll. A direct call (tests) stands for the pen that is recording,
        else the Baseus microphone. `began`: when the buffer's first sample was captured
        (monotonic; AudioCapture works it out, also for buffers handed over late in a burst);
        unknown, it is taken as just before now."""
        now = time.monotonic()
        seconds = len(pcm) / (RATE * 2)
        if began is None:
            began = now - seconds
        level = heard = refresh = cut = None
        notes = []
        with self.audio_lock:
            if source is None:
                source = self.rec_source or 'baseus'
            elif generation != self.capture_gens.get(source):
                return
            if self.accept_audio and source == self.rec_source:
                owner = self.owner
                stop = owner['stop'] if owner is not None else None
                finish = owner.get('finish') if owner is not None else None
                point = self._tail_point()
                if stop and source == 'pv60' and not finish and began > point and not owner.get('tail_extended'):
                    ended, loud = owner.get('last_buffer', (0, False))
                    # The preceding buffer must still be loud and fresh at the base cut. Allow
                    # one buffer's timestamp granularity (+547 ms in the trace), never old speech.
                    if loud and ended >= point - CHUNK_SECONDS:
                        owner['tail_extended'] = True
                        point = owner['tail_point'] = stop + PV60_TAIL_MAX
                if stop and (began > point or (finish and began > finish)):
                    # The first buffer that began after the cut point: the capture has passed it, so
                    # every buffer captured before it (the one straddling it too, whole) is queued.
                    # Cut here, once: this one and later ones are not the recording's, and are not
                    # queued either - an engine still starting would see the queue fill up.
                    self._tail_dropped(pcm, began)
                    cut = self._cut_locked('drain', now)
                else:
                    if now - self.last_meter >= 0.1:
                        self.last_meter = now
                        # Show the level that is being sent: a lifted whisper moves the meter.
                        level = min(1.0, audioop.rms(pcm, 2) * self.dsp.meter_gain / 8000)
                        self.voice_levels.append(level)
                    try:
                        # Stamped with when this buffer began: one that straddles the cut point counts.
                        self.commands.put_nowait(("pcm", (self.generation, pcm, began)))
                    except queue.Full:
                        self.overflow.set()
                    if source == 'pv60' and owner is not None:
                        heard, refresh = self._pv60_buffer(owner, pcm, began, now, seconds, notes)
                        if (owner.get('tail_extended') and owner.get('tail_quiet') is not None
                                and began + seconds >= owner['tail_point'] - 1 / RATE):
                            # Quiet has already reached Q: queue its straddling buffer before the
                            # one-shot marker. A new utterance at that boundary cannot reopen it.
                            cut = self._cut_locked('drain', now)
            else:
                if source == self.rec_source:
                    self._tail_dropped(pcm, began)
                self.prerolls[source].append(pcm)
                if (self.meter_until > now and now - self.last_meter_idle >= METER_EVERY
                        and source == self._meter_source()):
                    # Setup wizard's microphone check: the level while nobody is recording.
                    self.last_meter_idle = now
                    level = min(1.0, audioop.rms(pcm, 2) / 8000)
        if cut is not None:
            self._after_cut(cut)
        hardware = self.hardware
        if heard is not None:
            self._pv60_event('pv60_heard', heard[0])  # the state says 'live' (controller thread)
            hook = getattr(hardware, 'audio_heard', None)
            if hook is not None:
                try:
                    hook(*heard)  # queued to its HID thread: no more microphone resends
                except Exception:
                    pass
        if refresh is not None:
            hook = getattr(hardware, 'mic_refresh', None)
            if hook is not None:
                try:
                    hook(*refresh)  # queued to its HID thread, which checks it may still be on
                except Exception:
                    pass
        for text in notes:
            self._ptrace(text)
        if level is not None:
            self.notify("level", level)

    def _pv60_buffer(self, owner, pcm, began, now, seconds, notes):
        """audio_lock held: a buffer of the PV60's recording, queued. Its first fresh audible buffer
        (not the pre-roll, not from before the press) shows the microphone is on; the levels go
        into the trace's activity strip and, once a tail is extended (speech at the cut), decide
        where it ends (PV60_TAIL_QUIET); a stream that fell back to digital zero after it was heard
        asks for one more MIC_ON (PV60_ZERO_REFRESH). Returns (heard, refresh) for outside the lock."""
        heard = refresh = None
        peak = audioop.max(pcm, 2)
        recording = owner['recording']
        if self.unheard is not None and peak >= PV60_HEARD_PEAK and began >= owner['pressed'] - CHUNK_SECONDS:
            heard, self.unheard = (self.unheard, peak), None
            self.heard_at = now
        stats = self.tail_stats
        if stats is None:
            return heard, refresh
        loud = audioop.rms(pcm, 2) >= ACTIVITY_LOUD
        previous_end = owner.get('last_buffer', (began, False))[0]
        owner['last_buffer'] = (began + seconds, loud)
        if owner.get('tail_extended'):
            owner['tail_seen'] = now
            if loud:
                owner['tail_quiet'] = None
                owner['tail_point'] = owner['stop'] + PV60_TAIL_MAX
            else:
                quiet = owner.get('tail_quiet') or 0
                if began > previous_end + PV60_TAIL_JITTER:
                    quiet = 0  # missing buffers cannot prove a continuous quiet run
                owner['tail_quiet'] = quiet + seconds
                if quiet + seconds >= PV60_TAIL_QUIET - 1 / RATE:
                    owner['tail_point'] = min(began + seconds, owner['stop'] + PV60_TAIL_MAX)
        cell = int((began - owner['pressed']) / ACTIVITY_STEP)
        if 0 <= cell < ACTIVITY_CELLS:
            cells = stats['cells']
            if len(cells) <= cell:
                cells.extend([-1] * (cell + 1 - len(cells)))
            cells[cell] = max(cells[cell], 2 if loud else 1 if peak > 1 else 0)
        if loud:
            stats['last_loud'] = began + seconds
        if self.heard_at is None or owner['stop'] is not None:
            return heard, refresh
        if peak > 1:
            if stats['pending'] is not None:
                count, asked = stats['pending']
                stats['pending'], stats['resumed'] = None, stats['resumed'] + 1
                notes.append('recording #%d: audio back %.0f ms after ON refresh %d' % (recording, (now - asked) * 1000, count))
            stats['zero_since'] = None
            return heard, refresh
        if stats['zero_since'] is None:
            stats['zero_since'] = began
        ended = began + seconds  # capture time, like the zero run (a burst handed over late counts right)
        zero = ended - stats['zero_since']
        if (zero >= PV60_ZERO_REFRESH and stats['refreshes'] < PV60_REFRESH_MAX
                and (stats['refreshed_at'] is None or ended - stats['refreshed_at'] >= PV60_REFRESH_GAP)):
            if stats['pending'] is not None:
                notes.append('recording #%d: ON refresh %d brought no audio back within %.0f ms' % (
                    recording, stats['pending'][0], (now - stats['pending'][1]) * 1000))
            stats['refreshes'] += 1
            stats['refreshed_at'] = ended
            stats['pending'] = (stats['refreshes'], now)
            refresh = (recording, 'refresh %d/%d after %.0f ms of digital zero' % (
                stats['refreshes'], PV60_REFRESH_MAX, zero * 1000))
            notes.append('recording #%d: ON refresh %d/%d asked: %.0f ms of digital zero at +%.1f s' % (
                recording, stats['refreshes'], PV60_REFRESH_MAX, zero * 1000, began - owner['pressed']))
        return heard, refresh

    def _tail_dropped(self, pcm, began):
        """audio_lock held: a buffer of the recording's pen not taken after its cut point - counted
        for the trace up to 1 s after it (was speech still coming?)."""
        stats, owner = self.tail_stats, self.owner
        if stats is None or owner is None or owner['stop'] is None:
            return
        if began <= (self.cut_at if self.cut_at is not None else self._tail_point()) + 1.0:
            stats['dropped'] += 1
            if audioop.rms(pcm, 2) >= ACTIVITY_LOUD:
                stats['dropped_loud'] += 1

    def _cut_locked(self, why, now):
        """audio_lock held: the recording's audio ends here - once (a later drain, finish or stall
        finds it done). Nothing more is accepted; the marker queued now sits behind every buffer
        accepted before it, and ends the recording once they went out (_finish_stop). Buffers are
        kept up to the cut point (stop + tail) by when they were captured. Returns what
        _after_cut needs, or None."""
        owner = self.owner
        if self.cutting or self.rec_source is None or (owner is not None and owner.get('cut')):
            return None
        if owner is not None and owner['stop'] is not None:
            point = self._tail_point()
            if owner.get('finish'):
                point = min(point, owner['finish'])  # pressed again: nothing after that press
        elif self.stop_at is not None:
            point = self.stop_at
        else:
            return None  # not stopped: nothing to cut
        self.accept_audio = False
        self.cutting = True
        self.cut_at = point
        if owner is not None:
            owner['cut'] = (why, now)
        self.cut_marker = self.generation
        try:
            self.commands.put_nowait(('cutoff', self.cut_marker))
        except queue.Full:
            pass  # _run queues it once there is room: never skipped, those buffers go out first
        else:
            self.cut_marker = None
        return owner, why, now

    def _cut(self, why):
        """Controller thread: cut now ('finish': the owner pressed again during the tail; 'stalled':
        the capture never passed the cut point; 'dropped': the PV60 went during the tail). The same
        one-shot cut as the capture's drain."""
        with self.audio_lock:
            now = time.monotonic()
            if why == 'stalled':
                point = self._tail_point()
                owner = self.owner
                if owner is not None and owner.get('tail_extended'):
                    point = min(point, owner.get('tail_seen', point))
                # The capture may have extended or resumed since the controller's clock check.
                if point is None or now < point + CUT_STALL:
                    return
            cut = self._cut_locked(why, now)
        if cut is not None:
            self._after_cut(cut)

    def _after_cut(self, cut):
        """Any thread, after a cut (outside the lock): the PV60's microphone goes off now - after the
        audio up to the cut point came in, not at the stop key."""
        owner, why, at = cut
        if owner is None:
            return
        if owner['model'] == 'pv60' and owner['stop'] is not None:
            self._ptrace('recording #%d: cutoff (%s) %.0f ms after the stop key; tail %.0f ms%s' % (
                owner['recording'], why, (at - owner['stop']) * 1000, TAILS['pv60'] * 1000,
                ', extended: speech at the cut' if owner.get('tail_extended') else ''))
        self._mic_off('cutoff', owner)  # that recording's, even if another owns the pen by now

    def _audio_error(self, message, source=None, generation=None):
        # The side lane, any capture. The PV60's only drops the PV60 (never raises): handled before
        # the next command like its other news.
        self._pv60_event('pv60_audio_error' if source == 'pv60' else 'audio_error', (message, source, generation))

    def _capture_failed(self, message, source, generation):
        """Controller thread: a session capture failed. The PV60's only drops the PV60; the Baseus
        microphone's does the same while a PV60 stands by, else it is an error as before - except
        after the stop key: what was said is in (or on its way to) the engine, and its result is
        still waited for (as _drop_pv60_owner does)."""
        if source == 'pv60':
            if generation == self.capture_gens.get('pv60') and self.pv60_capture is not None:
                self._pv60_drop(message)
            return
        if not self.capture or (source is not None and generation != self.capture_gens.get('baseus')):
            return
        owner = self.owner
        tail = (self.phase == 'recording' and owner is not None and owner['model'] == 'baseus'
                and owner['stop'] is not None)
        if not self._pv60_here() and not tail and self.phase != 'processing':
            raise (NotPluggedIn if self.receivers_known and not self.baseus_present else RuntimeError)(message)
        if tail:
            self._cut('dropped')  # (already cut: its marker is on its way)
        elif self.phase in ('starting', 'recording') and self._owner_model() == 'baseus':
            self._session_failed(message)
        self._release_baseus()
        self.baseus_retry_at = time.monotonic() + STANDBY_RETRY
        self.notify('notice', message)

    def _release_baseus(self):
        """Let the Baseus microphone go (it failed beside a standing-by PV60). A close that timed
        out keeps it owned; _sync_baseus closes it again later."""
        capture = self.capture
        if capture is None:
            return True
        with self.audio_lock:
            self.capture_gens['baseus'] = None  # its late buffers are dropped from now on
            self.prerolls['baseus'].clear()
        try:
            capture.close()
        except Exception:
            return False
        self.capture = self.capture_target = None
        return True

    def _sync_baseus(self):
        """Controller thread, every pass while armed and idle without a Baseus microphone (absent
        when the voice was enabled, or dropped beside the PV60): open it once a Baseus receiver is
        here. With no PV60 either, a failure is an error and the voice re-arms, as before."""
        if self.phase != 'idle' or not self.want_armed:
            return
        now = time.monotonic()
        if self.capture is not None:
            if self.capture_gens.get('baseus') is None and now >= self.baseus_retry_at:
                self.baseus_retry_at = now + STANDBY_RETRY
                self._release_baseus()  # a close that timed out
            return
        pv60 = self._pv60_here()
        if (pv60 and not self.baseus_present) or now < self.baseus_retry_at:
            return
        self.baseus_retry_at = now + STANDBY_RETRY
        try:
            self._open_baseus(self._baseus_target(), SETTLE)
        except Exception as exc:
            if not pv60:
                raise
            self._release_baseus()
            self._ptrace('Baseus microphone beside the PV60 failed: %s' % exc)

    def _baseus_target(self):
        if self.default_route is None:
            return None
        try:
            return self.default_route('baseus')
        except Exception:
            return None

    def _open_baseus(self, target, settle):
        self.capture_target = target
        self.capture = self._open_capture(target, settle)
        self.capture.start()

    def _enable_recording(self, source):
        """audio_lock held: from now on this pen's buffers belong to the recording, its pre-roll first."""
        self.generation += 1
        self.rec_source = source
        self.initial = self.prerolls[source].take()
        self.voice_levels.clear()
        self.last_meter = 0
        self.accept_audio = True
        self.cutting = False
        self.cut_at = self.cut_marker = None
        # A PV60 recording: its first audible buffer tells the HID thread its microphone is on.
        owner = self.owner
        pv60 = source == 'pv60' and owner is not None
        self.unheard = owner['recording'] if pv60 else None
        self.heard_at = None
        self.tail_stats = ({'cells': [], 'last_loud': None, 'dropped': 0, 'dropped_loud': 0, 'zero_since': None,
                            'refreshes': 0, 'refreshed_at': None, 'pending': None, 'resumed': 0} if pv60 else None)

    def _disable_recording(self):
        """audio_lock held."""
        self.accept_audio = False
        self.generation += 1
        self.rec_source, self.initial = None, []
        self.unheard = None
        self.tail_stats = None

    def _clear_audio(self, reason='ended'):
        """The recording is over (or never started): the PV60's microphone goes off, the owner and
        every pen's pre-roll are dropped. A Baseus latch this session switched on and its pen did
        not switch off (cancel, a failure, the UI's stop, a time limit) is remembered: that pen's
        next 75 / 7b only switches it off ('ended', no "start signal lost" hint)."""
        owner = self.owner
        if owner is not None and owner.get('latch'):
            self.latch_unused(owner['receiver'], 'ended')
        self._mic_off(reason)
        self._trace_end(reason)
        with self.audio_lock:
            self._disable_recording()
            for preroll in self.prerolls.values():
                preroll.clear()
            self.voice_levels.clear()
            self.cutting = False
            self.cut_at = self.cut_marker = None
        with self.owner_lock:
            self.owner = None
        self.session_id = None  # a late result or partial of it is never shown or typed (_backend_event)
        self._diagnose('abort')  # a debug recording not finished by now was no session
        self.dsp.reset()
        self.stop_at = self.processing_at = self.recording_at = None
        self.mic_state = self.timing = None

    def _mic_off(self, reason, owner=None):
        """Any thread: switch the PV60's microphone off for its recording now - queued to its HID
        thread, never waited for. Once per recording. `owner`: the recording to switch off (a cut
        on a capture thread names the one it cut: by the time it gets here another recording may
        own the pen, and its OFF must not land on that one); None: the current one."""
        owner = self.owner if owner is None else owner
        session = self.hardware
        if owner is None or owner['model'] != 'pv60' or owner['off'] or session is None:
            return
        owner['off'] = True
        owner['off_at'] = time.monotonic()
        try:
            session.mic_off(owner['recording'], reason)
        except Exception:
            pass

    def _diagnose(self, method, *args):
        # Debug recordings (opt-in) can never fail a recording either.
        diagnostics = self.diagnostics
        if diagnostics is not None:
            try:
                getattr(diagnostics, method)(*args)
            except Exception:
                pass

    def _ptrace(self, text):
        trace = self.pv60_trace
        if trace is not None:
            trace.write(text)

    def _trace_end(self, outcome):
        """A PV60 recording's last trace lines: its audio before the DSP and how it ended, then its
        tail (levels only)."""
        owner, stats = self.owner, self.rec_stats
        self.rec_stats = None
        if owner is None or owner['model'] != 'pv60' or owner.get('traced'):
            return
        owner['traced'] = True
        if stats and stats['rms']:
            levels = stats['rms']
            audio = 'pcm before DSP: %d blocks, %.2f s, RMS max %d median %d, peak %d' % (
                len(levels), stats['bytes'] / (RATE * 2), max(levels), statistics.median(levels), stats['peak'])
        else:
            audio = 'pcm before DSP: none'
        self._ptrace('recording #%d end: %s · %s' % (owner['recording'], outcome, audio))
        with self.audio_lock:
            tail = self.tail_stats
            tail = dict(tail, cells=list(tail['cells'])) if tail is not None else None
        self._ptrace(self._tail_line(owner, tail))

    @staticmethod
    def _tail_line(owner, tail):
        """'tail #N: cut drain +612 ms after the key, OFF +613 ms, ... · activity ▁██▁·' - how the
        recording's end went, relative to its stop key, and one character per ACTIVITY_STEP of it
        from the press: █ loud, ▁ quiet but not zero, · digital zero (a blank: no buffer)."""
        stop = owner['stop']

        def after(at):
            return '%+.0f ms' % ((at - stop) * 1000)
        parts = []
        if stop is None:
            parts.append('no stop key')
        else:
            cut = owner.get('cut')
            parts.append('cut %s %s after the key' % (cut[0], after(cut[1])) if cut else 'not cut')
            if owner.get('tail_extended'):
                parts.append('extended to %s (speech at the cut)' % after(cut[1] if cut else owner['tail_point']))
            parts.append('OFF %s' % after(owner['off_at']) if owner.get('off_at') else 'OFF not asked')
        if tail is not None:
            if stop is not None:
                parts.append('%d buffer%s dropped after the cut (%d loud)' % (
                    tail['dropped'], '' if tail['dropped'] == 1 else 's', tail['dropped_loud']))
                parts.append('last loud %s' % after(tail['last_loud']) if tail['last_loud'] else 'nothing loud')
            if tail['refreshes']:
                parts.append('ON refresh ×%d, audio back after %d%s' % (
                    tail['refreshes'], tail['resumed'], ', the last brought none' if tail['pending'] else ''))
            strip = ''.join(' ·▁█'[mark + 1] for mark in tail['cells'])
        else:
            strip = '(none)'
        return 'tail #%d: %s · activity %s' % (owner['recording'], ', '.join(parts), strip or '(none)')

    def _disconnect(self, cancel=True, reason=None, keep_pv60=False):
        """Release the engine and the standby resources (all of them, or - keep_pv60, a cancelled
        recording - all but the PV60's, which carries on standing by)."""
        hardware = self.hardware
        if not keep_pv60:
            with self.owner_lock:
                self.pv60_ready = False  # no press claims a recording while everything closes
            if reason and getattr(hardware, 'close_reason', '') is None:
                hardware.close_reason = reason  # why the PV60 session ended (its trace)
        self._finish_metrics('interrupted')
        self._clear_audio(reason or 'interrupted')
        close_error = None
        for name in ('capture',) if keep_pv60 else ('capture', 'pv60_capture', 'hardware'):
            resource = getattr(self, name)
            if resource:
                if name != 'hardware':
                    with self.audio_lock:
                        self.capture_gens['pv60' if name == 'pv60_capture' else 'baseus'] = None
                try:
                    resource.close()
                except Exception as exc:
                    # Keep ownership until a later close confirms it has stopped.
                    close_error = close_error or exc
                else:
                    setattr(self, name, None)
        if not keep_pv60:
            self.pv60_stuck = self.hardware is not None or self.pv60_capture is not None
            self.pv60_state, self.pv60_message = ('off' if self._pv60_here() else 'absent'), ''
        try:
            if cancel:
                self.backend.cancel()
        finally:
            self.backend.close()
        if close_error:
            raise close_error

    def _fail(self, message, unplugged=False):
        """The engine (or the Baseus microphone with no PV60 beside it) failed: release it and
        re-arm after 5 s. The PV60 keeps standing by while the voice is on - its presses are still
        seen and told why nothing records ('reconnecting'); only a pause, quitting or an unplug
        release it. `unplugged`: there only is no pen. That is waited for, and no error - unless a
        recording was lost with it."""
        waiting = unplugged and self.phase not in ('starting', 'recording', 'processing')
        # The same failure again (the five-second re-arm while OpenLess is away): nothing new to say.
        # Each repeat used to pop the capsule's red error card again, 2.8 s of every 5.
        repeat = self.phase == 'error' and self.message == message
        self._keep_note(message)
        with self.owner_lock:
            if self.phase in ARMED:
                self.phase = 'error'  # no PV60 press reserves a recording while this one is torn down
        keep = self.want_armed and not self.closing.is_set()
        close_error = None
        try:
            self._disconnect(reason=message, keep_pv60=keep)
        except Exception as exc:
            close_error = exc
        self.overflow.clear()
        # Discard pending actions as well as PCM; recovering never replays a key.
        pauses = []
        while True:
            try:
                action, data = self.commands.get_nowait()
                if action == 'disarm':
                    pauses.append(data)
                elif action == 'destination' and not data[2].done():
                    data[2].set_exception(RuntimeError('连接变化，切换已取消'))
            except queue.Empty:
                break
        if keep and not self.want_armed:
            # Paused (or quitting) while the engine was being released: the PV60 kept for the
            # reconnect goes too - nothing else lets go of it while paused (its pause is drained here).
            if not self._pv60_release('quit' if self.closing.is_set() else 'pause'):
                close_error = close_error or RuntimeError('翻页笔尚未完全释放，请稍后再试')
            self.pv60_state, self.pv60_message = ('off' if self._pv60_here() else 'absent'), ''
        self.last_retry = time.monotonic()
        self.last_error = message
        paused = bool(pauses) and not self.want_armed and close_error is None
        if waiting and self.want_armed and not self.closing.is_set():
            self._state('disconnected', WAITING_FOR_PEN, waiting='pen')
        elif paused:
            self._state('disconnected', '已暂停，麦克风已释放')
        elif not repeat:
            self._state('error', message)
        for completion in pauses:
            if completion is not None:
                if paused:
                    completion.set_result(None)
                else:
                    completion.set_exception(RuntimeError(str(close_error or message)))

    def _arm(self):
        self.last_retry = time.monotonic()
        if self.capture is not None:
            # A capture whose close timed out (its WinMM thread was still in waveInReset): release
            # it first; a second one is never opened beside it.
            self.capture.close()
            self.capture = None
        self.abort.clear()
        if self._no_pen():
            # Nothing to record with yet: the engine's settings are checked (no network, no app) and
            # the voice waits for a pen. 0.14.12 connected the engine every five seconds instead -
            # OpenLess paired and dropped DotVoice all day long and its log grew by megabytes.
            check = getattr(self.backend, 'preflight', None) or self.backend.connect
            check()
            raise NotPluggedIn(WAITING_FOR_PEN)
        self.backend.connect()
        if self.abort.is_set() or self.closing.is_set():
            raise RuntimeError('启用已取消')
        if not self._close_meter():  # the session capture takes over only after release
            raise RuntimeError('试音麦克风尚未完全释放，请稍后重试')
        # The PV60 stands by on its own (_sync_pv60) and never holds this up. Without one the
        # Baseus microphone opens as before: a failure is an error and the voice re-arms.
        pv60 = self._pv60_here()
        if not pv60 or self.baseus_present:
            try:
                self._open_baseus(self._baseus_target(), SETTLE)
            except Exception as exc:
                if not pv60:
                    raise
                self._release_baseus()
                self.baseus_retry_at = time.monotonic() + STANDBY_RETRY
                self.notify('notice', str(exc))
        else:
            self.capture_target = None
        self._state("idle", "连接成功；把光标放进编辑框后使用笔上录音键")

    def _open_capture(self, target, settle, callback=None, on_error=None, device='baseus'):
        if callback is None:
            # A session capture: each buffer carries its pen and this capture's generation.
            generation = next(self.capture_serial)
            with self.audio_lock:
                self.capture_gens[device] = generation
            callback = lambda pcm, began=None: self._audio(pcm, device, generation, began)  # noqa: E731
            on_error = lambda message: self._audio_error(message, device, generation)  # noqa: E731
            timed = True
        else:
            timed = False
        on_error = on_error or self._audio_error
        if self.capture_factory is AudioCapture:
            return AudioCapture(callback, on_error, device, target=target, settle=settle, timed=timed)
        options = {}
        if self.factory_takes_target:
            options['target'] = target
        if self.factory_takes_device:
            options['device'] = device
        if self.factory_takes_settle:
            options['settle'] = settle
        return self.capture_factory(callback, on_error, **options)

    def _owns(self, receiver):
        return self.capture_target is not None and self.capture_target.get('id') == receiver.get('id')

    def _from_owner(self, pen):
        """Whether `pen` may end (or repeat into) the recording. None is the UI's own, explicit
        global command; a hardware key must match the owner exactly: model, receiver, PV60 epoch."""
        if pen is None:
            return True
        if (pen.receiver or {}).get('unknown'):
            return False  # a receiver nobody could tell: never this recording's
        owner = self.owner
        return (owner is not None and owner['model'] == pen.model
                and owner['id'] == (pen.receiver or {}).get('id')
                and (pen.model != 'pv60' or owner['epoch'] == pen.epoch))

    def _route(self, target):
        """Move the open Baseus microphone to the receiver whose key was pressed. Only one Baseus
        microphone is open at a time; the pre-roll belonged to the old one."""
        adopt = getattr(self.capture, 'adopt', None)
        if adopt is not None and self._baseus_open() and adopt(target):
            # Opened by name before this receiver could be told, and its own: closing it only to
            # open it again would cost the first words of this very press.
            self.capture_target = target
            return
        if self.capture is not None:
            self.capture.close()
            self.capture = None
        with self.audio_lock:
            self.capture_gens['baseus'] = None
            self.prerolls['baseus'].clear()
        self.capture_target = target
        self.capture = self._open_capture(target, ROUTE_SETTLE)
        self.capture.start()

    def _baseus_open(self):
        """The Baseus microphone is open and heard. One whose close timed out is still owned (and
        closed again later), but its buffers are dropped: a recording from it would be silent."""
        return self.capture is not None and self.capture_gens.get('baseus') is not None

    def _default_source(self):
        """The UI's start: the Baseus microphone when open, else a PV60 standing by."""
        if self._baseus_open() or (self.capture is not None and not self.pv60_ready):
            return 'baseus'
        return 'pv60' if self.pv60_ready else None

    def _new_owner(self, model, receiver, epoch=None, pressed=None):
        return {'model': model, 'id': (receiver or {}).get('id'), 'epoch': epoch, 'receiver': receiver,
                'recording': next(self.recordings), 'stop': None, 'off': False,
                'pressed': time.monotonic() if pressed is None else pressed}

    def _reserve(self, pen, latch, key=None):
        """A Baseus press or the UI asks to start: decided under the lock the PV60's HID thread
        decides with, so two pens pressed at once never both start. None: refused (and said why)."""
        receiver = pen.receiver if pen is not None else None
        reason = None
        # What was in the way when the key was pressed (_busy_now at the press): said as such, even
        # when the recording it was refused for has moved on (started, ended) by now.
        then = pen.busy if pen is not None and isinstance(pen.busy, str) else None
        with self.owner_lock:
            if (self.phase in ("starting", "recording") and self._from_owner(pen) and latch
                    and self.owner is not None and self.owner['stop'] is not None):
                # The owner pen's latch pressed again after its own stop (75), while the tail runs:
                # its microphone is on again - refused as such and remembered (its next 75 / 7b
                # only switches it off), never mistaken for a repeated report.
                verdict, reason = 'refused', 'tail'
            elif self.phase in ("starting", "recording") and self._from_owner(pen):
                verdict = 'repeat'  # firmware pulses / repeated reports cannot create a second session
            elif self.phase in ("starting", "recording"):
                # Another pen pressing now is told to wait (one session at a time).
                verdict, reason = 'refused', then or self._why_refused() or 'other_pen'
            elif self._metering():
                verdict, reason = 'refused', 'key_test'
            elif self.phase != "idle" or self.owner is not None:
                verdict, reason = 'refused', then or self._why_refused() or 'processing'
            elif pen is not None and pen.busy:
                # Pressed while another recording ran (or the voice was not ready): one press, one
                # decision - refused for what was in the way then.
                verdict, reason = 'refused', then or 'processing'
            elif pen is not None and (pen.receiver or {}).get('unknown'):
                verdict, reason = 'refused', 'unknown_receiver'  # maybe any pen's: no guessed microphone
            else:
                model = pen.model if pen is not None else self._default_source()
                if model == 'pv60' and (not self.pv60_ready or (pen is not None and pen.epoch != self.pv60_epoch)):
                    model = None  # not standing by, or a key from an earlier connection
                if model is None:
                    verdict = 'refused'
                    reason = (('pv60_retrying' if self.pv60_state == 'retrying' else 'pv60_not_ready')
                              if self._pv60_here() else 'reconnecting')
                else:
                    verdict = 'ok'
                    if model == 'pv60':
                        self.owner = self._new_owner('pv60', self.pv60_target, self.pv60_epoch)
                    else:
                        self.owner = self._new_owner('baseus', receiver if pen is not None else self.capture_target)
        if verdict == 'ok':
            return self.owner
        if verdict == 'refused':
            self._refused(reason, pen, key, latch)
        if latch and verdict != 'repeat':
            # Setup wizard step 1 tests the keys: the press is shown there ('key' event), and
            # nothing records - no session, no audio to any engine.
            self.latch_unused(receiver, 'tested' if reason == 'key_test' else 'refused')
        return None

    def _start(self, destination=None, source='key', pen=None, latch=False, claim=None, key=None):
        """One press, one recording. `pen`: the hardware key's sender (None: the UI); `claim`: the
        recording a PV60 press reserved on its HID thread - its microphone is already on. `key`:
        the pen key that asked ('⑥' / '⑦'), for a refusal."""
        receiver = pen.receiver if pen is not None else None
        if claim is not None:
            owner = self.owner
            if owner is None or owner['recording'] != claim or self.abort.is_set():
                return  # ended meanwhile; whatever ended it also switched the microphone off
            if not self.pv60_ready or owner['epoch'] != self.pv60_epoch:
                self._clear_audio('standby lost')  # its session went before this start was handled
                return
        else:
            if self.abort.is_set():
                if not self.closing.is_set():
                    # Paused, or a cancel re-arming: said, never started later.
                    with self.owner_lock:
                        reason = self._why_refused() or 'reconnecting'
                    self._refused(reason, pen, key, latch)
                    if latch:
                        self.latch_unused(receiver)
                return
            owner = self._reserve(pen, latch, key)
            if owner is None:
                return
        model = owner['model']
        self.last_source = model
        if latch:
            self.latch_hint(receiver)  # this pen's latch is in use now: forget an old refusal
            if model == 'baseus':
                owner['latch'] = 'quick' if source == 'quick' else 'voice'  # until its own 75 / 7b
        if model == 'baseus':
            try:
                if not self._baseus_open():
                    # Plugged in after the voice was enabled (or dropped beside the PV60): open it now.
                    self._route(receiver if receiver is not None else self._baseus_target())
                elif receiver is not None and not self._owns(receiver):
                    if self.capture_target is None and not receiver.get('parent'):
                        # Opened by name before the receivers were known: the only one.
                        self.capture_target = receiver
                    else:
                        self._route(receiver)
            except Exception as exc:
                if not self._pv60_here():
                    raise  # as before: an error, and the voice re-arms
                self._release_baseus()  # beside the PV60 only this press fails
                self._refuse(str(exc))
                if latch:
                    self.latch_unused(receiver)
                return
        external = self._external()
        # A setup-wizard test is never typed or saved as a note: its text goes to the wizard.
        self.session_test = self._testing()
        self.session_receiver = self.capture_target if model == 'baseus' else owner['receiver']
        self.session_destination = 'input' if self.session_test else (destination or self.destination)
        if external and self.session_destination != 'input':
            # The other app types at the cursor itself: there is no text to keep as a note.
            # Said at once, before any key is sent or a session is shown.
            self._refuse(EXTERNAL_NOTES_NOTICE)
            if latch:
                self.latch_unused(receiver)
            return
        self.session_source = source
        self.session_category = self.note_category
        self.dsp.begin(self.whisper_mode)
        self.whisper_announced = False
        label = self._label()
        self._state("starting", f"正在唤起{label}" if external
                    else f"正在连接{label}，开头音频会暂存于内存" if self._cloud()
                    else "正在等待 OpenLess 确认，开头音频会暂存于内存")
        # An external app types by itself: a test with it types into the wizard's own box.
        self.backend.insert_text = self.session_destination == 'input' and (external or not self.session_test)
        # A built-in engine whose recognition breaks off keeps the text heard so far (a test only fails).
        self.backend.keep_heard = not self.session_test
        self.speech_meter = SpeechMeter()
        if claim is None:
            with self.audio_lock:
                self._enable_recording(model)
            if model == 'pv60' and self.hardware is not None:
                self.hardware.mic_on(owner['recording'])  # the UI or a bound key: through its HID thread
        with self.audio_lock:
            initial, self.initial = self.initial, []
        began = time.monotonic()
        self.timing = {'ready': None, 'partials': 0, 'first_partial': None}
        if model == 'pv60':
            self.rec_stats = {'bytes': 0, 'rms': [], 'peak': 0}
            self._ptrace('recording #%d: start (pv60, receiver %s, epoch %s, pre-roll %d ms) · engine starting' % (
                owner['recording'], owner['id'], owner['epoch'], sum(map(len, initial)) * 1000 // (RATE * 2)))
        try:
            self.backend.start()
        except BackendBusy:
            self._busy(pen, key, latch)
            if latch:
                self.latch_unused(receiver)
            return
        except ExternalAppOnly:
            self._refuse(EXTERNAL_NOTES_NOTICE)  # a note with the hotkey bridge: not a failure
            if latch:
                self.latch_unused(receiver)
            return
        if self.closing.is_set() or self.overflow.is_set():
            raise RuntimeError("录音启动已取消")
        if self.abort.is_set():
            # 取消本段 / 暂停 during the wait: its queued command ends this press (no error,
            # and 取消 re-arms at once). Only close() still fails it, above.
            return
        self.session_id = uuid.uuid4().hex
        self.remote_text = ''
        ready = self.timing['ready'] = time.monotonic()
        self._diagnose('begin', {'session': self.session_id, 'engine': self._label(), 'device': model,
                                 'destination': self.session_destination, 'source': self.session_source,
                                 'whisper_mode': self.dsp.mode, 'test': self.session_test})
        if model == 'pv60':
            self._ptrace('recording #%d: engine ready after %.0f ms' % (owner['recording'], (ready - began) * 1000))
        for pcm in initial:
            if self.abort.is_set():
                return  # as above: the queued 取消 / 暂停 finishes this press
            self._feed(pcm)
        self.recording_at = time.monotonic()
        if model == 'pv60':
            # Heard while the engine started ('live' at once), else 'warming' - or 'slow' already.
            # Heard only after a stop key pressed meanwhile (or in the same clock tick): not 'live' - no
            # start cue after the stop.
            with self.audio_lock:
                heard = self.heard_at
            if heard is not None and owner['stop'] is not None:
                # Stopped while the engine was still starting: not 'live' now - no start cue after
                # the stop, however early the microphone was heard.
                if heard >= owner['stop']:
                    self._trace_heard_late(owner)
                else:
                    self._ptrace('recording #%d: heard before the stop key, but the engine was ready only after it: '
                                 'no start cue' % owner['recording'])
                heard = None
            self.mic_state = 'live' if heard is not None else 'warming'
        else:
            self.mic_state = None
        self._state("recording", self._recording_hint())
        self._check_mic(time.monotonic())
        if owner['stop'] is not None:
            self._request_stop()  # its end was pressed while the engine was still starting

    def _recording_hint(self):
        """How this recording ends: the PV60's voice key always toggles; the Baseus pen either way."""
        if self._owner_model() == 'pv60':
            return "正在录音；再按一次语音键结束"
        return "正在录音；松开长按或再次短按结束"

    def _busy(self, pen=None, key=None, latched=False):
        """OpenLess said busy: another client (Tidepool, its own hotkey) is in a session.
        Drop what this press captured and stay connected and idle; it is not an error. Said as a
        refused press ('engine_busy')."""
        with self.audio_lock:
            self.accept_audio = False
        self.speech_meter = None  # no session took place: nothing to record
        self._clear_audio('busy')
        self.session_receiver = None
        self._refused('engine_busy', pen, key, latched)
        self._state('idle', OTHER_DEVICE_NOTICE)

    def _refuse(self, message, kind='refused'):
        """This press could not record (a note with an external app, the Baseus microphone failing
        beside the PV60): drop what it captured and stay connected and idle. Not an error: no
        reconnect cycle. A plain notice - no refusal reason applies (_refused)."""
        with self.audio_lock:
            self.accept_audio = False
        self.speech_meter = None  # no session took place: nothing to record
        self._clear_audio(kind)
        self.session_receiver = None
        self.notify(kind, {'message': message, 'destination': self.session_destination})
        self._state('idle', message)

    def _feed(self, pcm):
        # The 气声 front end may hold the first syllables until it knows how loud
        # they are, then release them lifted; normal speech passes untouched.
        self._diagnose('raw', pcm)
        stats = self.rec_stats
        if stats is not None:  # a PV60 recording: what its microphone delivered (trace only)
            stats['bytes'] += len(pcm)
            stats['rms'].append(audioop.rms(pcm, 2))
            stats['peak'] = max(stats['peak'], audioop.max(pcm, 2))
        for chunk in self.dsp.process(pcm):
            self._send(chunk)
        if self.dsp.engaged and not self.whisper_announced and self.phase == 'recording':
            self._state('recording', self.message)  # boosting began mid-session

    def _send(self, pcm):
        self._diagnose('sent', pcm)
        self.backend.feed(pcm)
        if self.speech_meter:
            self.notify('audio_usage', self.speech_meter.feed(pcm))

    def _drain(self):
        """End of a recording: whatever the front end still holds goes out first."""
        for chunk in self.dsp.flush():
            self._send(chunk)

    def _silent(self):
        if self.speech_meter is None:
            return False
        if self._external():
            # The app records from its own microphone choice; what DotVoice hears says
            # nothing about it, and cancelling would make it discard the dictation.
            return False
        heard = self.speech_meter.snapshot()
        if heard['audio_seconds'] < SILENT_MIN_AUDIO or heard['speech_seconds'] >= SILENT_SPEECH:
            return False
        # The VAD heard (almost) nothing; a whisper may still be there.
        return not (self.dsp.active and self.dsp.speech_seconds >= WHISPER_SPEECH)

    def _discard_silent(self):
        with self.audio_lock:
            self.accept_audio = False
        self.stop_at = None
        self.backend.cancel()
        self._finish_metrics('empty')
        self._clear_audio('silent')
        # The engine already heard the (silent) audio; nothing comes of it.
        message = '没有听到说话，本段已取消，不会输入文字'
        value = {'destination': self.session_destination, 'message': message}
        if self.session_test:
            value['test'] = True
        self.notify('empty', value)
        self._state('idle', message)

    def _session_failed(self, message, cancelled=False):
        """This recording could not be recognised; the microphone and the engine stay ready
        for the next press (no reconnect cycle). Nothing was typed. `cancelled`: the engine
        cancelled it on its side (OpenLess's global Esc, its capsule) - someone's choice, ended like
        the local cancel: outcome 'cancelled', no 'failed' (no error cue, no failure card)."""
        how = 'cancelled' if cancelled else 'failed'
        with self.audio_lock:
            self.accept_audio = False
        self.stop_at = None
        self._mic_off(how + ': ' + message)  # before the engine call, which may be slow
        try:
            self.backend.cancel()
        except Exception:
            pass
        if not cancelled and self._keep_note(message):
            self.session_receiver = None
            return
        self._finish_metrics(how)
        self._clear_audio(how + ': ' + message)
        self.session_receiver = None
        if not cancelled:
            value = {'message': message, 'destination': self.session_destination}
            if self.session_test:
                value['test'] = True
            self.notify('failed', value)
        else:
            # Quiet like a local cancel, but said: an idle state's message shows nowhere, so until
            # 0.14.12 a recording OpenLess cancelled (its Esc works in any window) just vanished.
            self.notify('notice', message)
        self._state('idle', message)

    def _keep_note(self, message):
        """A note that broke off keeps the words already shown (OpenLess; a built-in engine sends such
        a result itself). Notes only: in input mode OpenLess may still type them, so twice."""
        text = self.remote_text.strip()
        if not text or self.session_id is None or self.session_destination != 'notes' or self.session_test:
            return False
        self._backend_event({'type': 'result', 'text': text, 'interrupted': message})
        return True

    def _finish_metrics(self, outcome, text=None):
        if self.speech_meter is not None:
            heard = self.speech_meter.snapshot()
            self.notify('session_metrics', {**heard, 'outcome': outcome, 'ended': time.time(),
                                            'latency': self._latency(outcome)})
            self.speech_meter = None
            # The debug recording (if on) gets the front end's numbers before they reset.
            self._diagnose('finish', outcome, {'dsp': self.dsp.stats(), 'vad': heard, 'text': text})

    def _latency(self, outcome):
        """This session's latency marks in ms (None: unknown): stop key to the final text with the
        tail ('结束操作到出字'), the tail itself (stop key to the cut), key to engine ready, PV60 key
        to its first audio, live partials (non-final, before the stop key: how many, key to the
        first) and the engine."""
        owner, timing = self.owner, self.timing or {}
        pressed = owner.get('pressed') if owner is not None else None
        stop = owner.get('stop') if owner is not None else None
        cut = owner.get('cut') if owner is not None else None

        def ms(at, since):
            return max(0, round((at - since) * 1000)) if at is not None and since is not None else None
        return {'stop_to_text_ms': ms(time.monotonic(), stop) if outcome == 'completed' else None,
                'tail_ms': ms(cut[1], stop) if cut else None,
                'start_ms': ms(timing.get('ready'), pressed),
                'mic_ms': ms(self.heard_at, pressed) if owner is not None and owner['model'] == 'pv60' else None,
                'partials': timing.get('partials', 0),
                'first_partial_ms': ms(timing.get('first_partial'), pressed),
                'engine': self._label()}

    def _queue_cut(self):
        """The cutoff marker goes behind the buffers captured before it. With the queue full it
        waits for room (_run tries again each pass): never skipped, those buffers go out first."""
        with self.audio_lock:
            marker = self.cut_marker
            if marker is None:
                return
            try:
                self.commands.put_nowait(('cutoff', marker))
            except queue.Full:
                return
            self.cut_marker = None

    def _finish_stop(self):
        self.cutting = False
        self.cut_marker = None
        self._drain()
        if self._silent():
            self._discard_silent()
        else:
            self.stop_at = None
            self.processing_at = time.monotonic()
            self.backend.stop()
            self._state("processing", self._processing_message())

    def _run(self):
        try:
            while not self.closing.is_set():
                try:
                    if self.overflow.is_set():
                        raise RuntimeError("音频缓冲已满，本段已取消；请重新录音")
                    try:
                        action, data = self.commands.get(timeout=0.02 if self.phase in ("recording", "processing") else 0.2)
                    except queue.Empty:
                        action, data = None, None
                    try:
                        self._drain_side_events(pv60_only=True)  # a failed PV60's queued press starts nothing
                        deferred = None
                    except Exception as exc:
                        deferred = exc  # raised once the command taken from the queue has run (a pause's completion)
                    if action == 'destination':
                        destination, category, completion = data
                        if completion.cancelled():
                            pass  # the caller gave up waiting
                        elif self.phase not in ('idle', 'disconnected', 'error'):
                            completion.set_exception(RuntimeError('请等本段结束，再切换文字去向'))
                        else:
                            self.destination = destination
                            self.note_category = category if category in ('idea', 'paper') else 'idea'
                            completion.set_result(destination)
                    elif action == "arm":
                        # 'error' with a capture still held: its close failed; _arm retries it.
                        if self.want_armed and self.phase in ('disconnected', 'error'):
                            self._arm()
                    elif action == "disarm":
                        try:
                            self._disconnect(reason='pause')
                            self._state("disconnected", "已暂停，麦克风已释放")
                        except Exception as exc:
                            if data is not None:
                                data.set_exception(exc)
                            raise
                        else:
                            if data is not None:
                                data.set_result(None)
                    elif action in ("start", "latch_start"):
                        # A Baseus pen's start is ⑥ (74 short, 76 long); a learned key names none.
                        baseus = isinstance(data, Pen) and data.model == 'baseus'
                        self._start(pen=data, latch=action == "latch_start", key='⑥' if baseus else None)
                    elif action in ("start_note", "latch_note"):
                        self._start('notes', 'quick', pen=data, latch=action == "latch_note",
                                    key='⑦' if action == 'latch_note' else None)
                    elif action == "route":
                        # A receiver came or went while idle: keep the open microphone on a present one.
                        if (self.phase == "idle" and self.capture is not None and data is not None
                                and not self._owns(data)):
                            try:
                                self._route(data)
                            except Exception as exc:
                                if not self._pv60_here():
                                    raise  # as before: an error, and the voice re-arms
                                self._release_baseus()  # beside the PV60 only this microphone is missing
                                self.baseus_retry_at = time.monotonic() + STANDBY_RETRY
                                self.notify('notice', str(exc))
                    elif action == "toggle":
                        self._toggle(data if isinstance(data, Pen) else None)
                    elif action == "pv60_button":
                        self._pv60_edge(*data)
                    elif action in ("stop", "stop_note"):
                        owner = self.owner
                        if isinstance(data, Pen) and owner is not None and self._from_owner(data):
                            owner['latch'] = None  # its own 75 / 77 / 7b: the pen switched its microphone off
                        if (self.phase == "recording" and self._from_owner(data)
                                and (action == "stop" or self.session_source == 'quick')):
                            pen = isinstance(data, Pen)  # (else the page's own button)
                            self._request_stop(data.front if pen else (), button=not pen)
                    elif action == "latch_off":
                        self._latch_off(data, '⑥')
                    elif action == "quick_off":
                        # ⑦'s 7b, after any 7a still queued: idle now means its start was lost.
                        self._latch_off(data, '⑦')
                    elif action == "cancel":
                        # This recording only: the PV60 carries on standing by.
                        keeps = self._external() and not getattr(self.backend, 'discards', True)
                        sent = self._external() and getattr(self.backend, 'stop_sent', False) is True
                        label = self._label()
                        self._disconnect(reason='cancel', keep_pv60=True)
                        self.last_retry = 0
                        self._state("disconnected", f"已结束本段；{label}已收到结束指令，可能仍会输入文字" if sent
                                    else f"已结束本段；{label}没有取消功能，可能仍会输入文字" if keeps
                                    else "本段已取消")
                    elif action == "pcm":
                        generation, pcm, at = data
                        cut = self.cut_at if self.cut_at is not None else self._tail_point()
                        if generation == self.generation and self.phase == "recording" and (cut is None or at <= cut):
                            self._feed(pcm)
                    elif action == "cutoff":
                        if data == self.generation and self.cutting and self.phase == "recording":
                            self._finish_stop()
                    elif action == "meter_error":
                        self._close_meter()
                        self.notify('meter', {'ok': False, 'message': data})
                    if deferred is not None:
                        raise deferred
                    # The wizard's meter must never fail the voice session.
                    try:
                        self._sync_meter(force=action == 'meter')
                    except Exception:
                        pass
                    self._drain_side_events()
                    try:
                        self._sync_pv60()
                    except Exception as exc:
                        self._pv60_drop(str(exc))  # the PV60 standby never fails the voice either
                    self._sync_baseus()
                    owner = self.owner
                    if self.phase == "recording" and self.stop_at is None and owner is not None and owner['stop']:
                        self._request_stop()  # a PV60 stop whose queued edge was lost: the owner keeps it
                    if (self.phase == "recording" and owner is not None and owner.get('finish')
                            and not self.cutting):
                        self._cut('finish')  # ...and a finish whose queued edge was lost
                    if self.cut_marker is not None:
                        self._queue_cut()  # the queue was full at the cut: there is room now
                    now = time.monotonic()
                    if (self.stop_at and now >= self.stop_at + CUT_STALL and not self.cutting
                            and self.phase == "recording"):
                        self._cut('stalled')  # the capture never passed the cut point
                    self._check_mic(now)
                    limit = NOTE_LIMIT if self.session_destination == 'notes' else INPUT_LIMIT
                    if self.phase == "recording" and now - self.recording_at > limit:
                        notes = self.session_destination == 'notes'
                        if not notes and not self._cloud():
                            raise RuntimeError(f"录音超过 {limit // 60} 分钟，已取消以避免持续占用")
                        if self.stop_at is None:
                            # A note types nothing, so ending it here loses nothing. A stop
                            # report lost at range used to throw the whole note away. A cloud
                            # engine has ten minutes of text: typing it beats losing it.
                            self._request_stop()
                            self.notify("notice", (NOTE_LIMIT_NOTICE if notes else CLOUD_LIMIT_NOTICE)
                                        .format(minutes=int(limit // 60)))
                    if self.processing_at and now - self.processing_at > 120:
                        raise RuntimeError("识别超过两分钟未完成，已请求取消；不会重放音频")
                    if self.want_armed and self.phase in ('disconnected', 'error') and now - self.last_retry >= 5:
                        if self.waiting == 'pen' and self._no_pen():
                            self.last_retry = now  # still no pen: nothing to try, nothing to say again
                        else:
                            self._arm()
                    elif (not self.want_armed and self.phase == 'error'
                            and (self.capture or self.hardware or self.pv60_capture)
                            and now - self.last_retry >= 5):
                        # A pause whose release timed out: finish it once the device lets go.
                        self.last_retry = now
                        self._disconnect(reason='pause')
                        self._state("disconnected", "已暂停，麦克风已释放")
                    # Queued audio first: a look for OpenLess's answer takes up to 31 ms, which let what had
                    # piled up while it was starting drain hardly faster than new audio came in.
                    if self.phase in ARMED and (action != 'pcm' or self.commands.empty()):
                        event = self.backend.poll()
                        if event:
                            self._backend_event(event)
                except Exception as exc:
                    try:
                        self._fail(str(exc), unplugged=isinstance(exc, NotPluggedIn))
                    except Exception:
                        # Even recovery failed (a broken listener): keep the loop - and the
                        # pen - alive and let the 5 s re-arm try again.
                        self.last_retry = time.monotonic()
                        self.closing.wait(.2)
        finally:
            meter_released = self._close_meter()
            try:
                self._disconnect(reason='quit')
                self.shutdown_released = meter_released
            except Exception:
                pass

    def _processing_message(self):
        label = self._label()
        if self._external():
            return handed_to(label) + '，等它输入文字'
        if self.session_test:
            return f"{label} 正在识别（试说，不会输入）"
        return f"{label} 正在识别" + ('，完成后保存为笔记' if self.session_destination == 'notes' else '并输入文字')

    def _session_error(self, event):
        """The engine says this error ended only the session (backend.session_error, e.g. OpenLess's
        'Provider' or its own cancel) and its connection is still usable. Absent: False."""
        check = getattr(self.backend, 'session_error', None)
        if not callable(check):
            return False
        try:
            return check(event) is True
        except Exception:
            return False

    def _backend_event(self, event):
        live = self.phase in ("starting", "recording", "processing")
        if event.get("kind") == "error":
            message = event.get("message") or f"{self._label()} 识别失败"
            if message == "Provider":
                message = "OpenLess 识别服务未能完成本段，请查看其识别设置或历史记录"
            session_level = self._session_error(event)
            if live and (self._cloud() or session_level):
                # A built-in engine connects per recording: its error (network, server busy,
                # a key it refused) belongs to this recording only - as does one the engine
                # calls per-session. The pen (and the PV60 standby) stays armed. A cancel on the
                # engine's side (backend 'cancelled', e.g. OpenLess's Esc) is no failure.
                self._session_failed(message, cancelled=session_level and event.get('cancelled') is True)
                return
            if session_level:
                return  # a session that has ended already; the connection is fine
            raise RuntimeError(message)
        if event.get("type") in ("result", "partial") and (not live or self.session_id is None):
            # Late, of a session that failed, was cancelled or found silent: never shown or typed.
            return
        if event.get("type") == "result":
            elapsed = time.monotonic() - self.processing_at if self.processing_at else None
            metrics = self.speech_meter.snapshot() if self.speech_meter else {}
            # Whether this text came from lifted soft speech, and how much of it the
            # whisper-aware detector heard (the VAD's speech_seconds misses whispers).
            whisper = {'whisper': self.dsp.engaged, 'voice_seconds': round(self.dsp.speech_seconds, 3)}
            with self.audio_lock:
                envelope = list(self.voice_levels)
            session = self.session_id
            # A built-in engine's recognition that broke off: why. The text is what was heard by then.
            interrupted = event.get('interrupted')
            interrupted = interrupted if isinstance(interrupted, str) and interrupted else None
            self._finish_metrics('interrupted' if interrupted else 'completed', event.get('text', ''))
            self._clear_audio('interrupted' if interrupted else 'completed')
            # Volume history is memory-only, not PCM or word timing. It survives
            # a hidden UI and trailing pauses; usage records never store it.
            value = {"text": event.get("text", ""), "seconds": elapsed,
                     "envelope": envelope, "destination": self.session_destination,
                     "category": self.session_category, "session": session,
                     **metrics, **whisper}
            app = None
            if event.get("external"):
                # The hotkey bridge: the other app typed the words; DotVoice never saw them.
                app = event.get("app") or self._label()
                value.update(external=True, app=app)
            if self.session_test:
                value["test"] = True
            if interrupted:
                value["interrupted"] = interrupted
            not_typed = event.get("not_typed") if self.session_destination == 'input' else None
            if not_typed:
                value["not_typed"] = not_typed  # the core keeps the text (clipboard) and says so
            self.notify("result", value)  # (a note is saved by the core, which says whether that worked)
            self._state("idle", "识别中断，只留下了已识别的部分" if interrupted
                        else "本段已结束；按笔继续记录下一段" if self.session_destination == 'notes'
                        else handed_to(app) if app
                        else "试说完成；文字没有输入到光标处" if self.session_test
                        else NOT_TYPED_MESSAGE if not_typed == 'elevated'
                        else "文字没能输入，已保留在本次结果里" if not_typed
                        else "本段已完成；请核对目标编辑框中的文字")
        elif event.get("type") == "partial":
            self._remote_partial(event)
        elif event.get("kind") == "notice":
            # A built-in engine's remark (polish failed, text not typed): never an error.
            message = event.get("message")
            if isinstance(message, str) and message:
                self.notify("notice", message)
        elif event.get("kind") == "polishing" and self._cloud():
            if self.phase == "processing":
                self._state("processing", "正在润色文字")  # the relay's model, not the recogniser
        elif event.get("kind") in ("transcribing", "polishing"):
            self.notify("notice", f"{self._label()} 正在" + ("识别" if event["kind"] == "transcribing" else "处理文字"))

    def _remote_partial(self, event):
        text, offset = event.get('text'), event.get('offset', 0)
        if not isinstance(text, str) or type(offset) is not int or offset < 0:
            return
        timing, owner = self.timing, self.owner
        if (timing is not None and not event.get('final') and self.phase == 'recording'
                and owner is not None and owner['stop'] is None):
            # Live text only: a non-final partial before the stop key. OpenLess's closing partial
            # (final: true, also without streaming) and text after the stop never count - the core's
            # slow-channel hint reads 0 as "no streaming text during the recording".
            timing['partials'] += 1
            if timing['first_partial'] is None:
                timing['first_partial'] = time.monotonic()
        # Same rule as OpenLess's TranscriptAccumulator: the delta replaces from offset.
        current = self.remote_text if offset <= len(self.remote_text) else self.remote_text.ljust(offset)
        self.remote_text = current[:offset] + text
        self.notify('partial', {'session': self.session_id, 'text': self.remote_text,
                                'final': bool(event.get('final')), 'source': self._partial_source(event)})

    def _partial_source(self, event):
        """'remote' for OpenLess; 'cloud' when a built-in engine says so, either per event
        ({"type": "partial", "source": "cloud", ...}) or once on the engine object
        (`partial_source = 'cloud'`). Anything else counts as OpenLess."""
        source = event.get('source')
        if source not in PARTIAL_SOURCES:
            source = getattr(self.backend, 'partial_source', 'remote')
        return source if source in PARTIAL_SOURCES else 'remote'

    def close(self):
        self.want_armed = False
        self.abort.set()
        self.closing.set()
        self._mic_off('quit')  # now, not after a slow engine call on this thread's way out
        self.thread.join(12)
        session = self.hardware
        if self.thread.is_alive() and session is not None:
            # Still stuck in an engine call: the PV60 still gets its OFF and its handle back.
            try:
                session.close('quit')
            except Exception:
                pass
