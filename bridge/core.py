"""Headless DotVoice core: devices, voice sessions, notes and telemetry.

The Tauri shell owns every window; this process never opens one. The speech engine
chosen in prefs (engine.kind) is the single insertion path: OpenLess, a built-in cloud
engine (bridge.engines.cloud types the final text itself) or another dictation app
driven by its hotkey. The core never types a result twice.
"""
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import uuid

from . import secrets
from .airmouse import AirMouse
from .backend import VoiceBackend
from .battery import baseus_battery
from .controller import (BUSY_NOTICE, EXTERNAL_NOTES_NOTICE, QUICK_MIC_OFF_NOTICE,  # noqa: F401
                         QUICK_TESTED_MIC_OFF_NOTICE, Controller, backend_label, report_code)
from .devices import PROFILES, available_profiles, pv60_mode
from .diagnostics import AudioDiagnostics
from .elevation import UipiWatch, kept_message
from .engines import hotkey
from .engines.cloud import (SECRET_DASHSCOPE_API_KEY, SECRET_LLM_API_KEY, SECRET_VOLC_ACCESS_TOKEN,
                            SECRET_VOLC_API_KEY, create_backend)
from .fast_insert import type_text
from .instances import InstanceRegistry, told_apart
from .keymap import ACTION_SLOTS, WHEEL_ROLES, Keymap
from .notes import NOTE_MAX, NoteStore, clean_note, note_size
from .openless_store import OpenLessStore
from .prefs import Preferences
from .pv60 import KEY_NAMES as PV60_KEYS, VOICE_KEY as PV60_VOICE_KEY, battery_percent as pv60_percent
from .pv60_trace import PV60Trace
from .housekeeping import clean_runtime
from .sounds import SOUND_VERSION, KeepAwake, Sounds, on_battery
from .upstream import UpstreamWatch
from .updates import UpdateWatch
from .tidepool import CANCEL_FAILED, CANCEL_UNCONFIRMED, TidepoolAdapter
from .usage import UsageLedger

VERSION = '0.14.15'
BUSY = ('starting', 'recording', 'processing')
RESTORE_QUIET = 90  # s: restoring the voice at logon, failed connects make no error cue
# s between tries to restore it when Tidepool cannot be paused for it yet (随拿随用 off; its receiver
# may still be starting): only an arm the controller was given is retried by the controller.
RESTORE_RETRY = (5, 10, 20, 30, 60, 60, 120)
# s between tries to hand a Tidepool pause back once 随拿随用 is on (the receiver still cancels, or is away).
HAND_BACK_RETRY = (0, 1, 2, 5, 10, 20, 60, 120)
SHELL_EXE = 'dotvoice.exe'  # the shell: DotVoice's own windows
MODES = ('input', 'notes', 'present')
# Present-mode pointer tools, cycled by double-clicking the air-mouse key.
# Double-click ⑤ cycles in this order; "mouse" draws nothing (plain air mouse).
TOOLS = ('laser', 'spotlight', 'magnifier', 'mouse')
ZOOMS = (125, 150, 200, 250, 300, 400)  # magnifier steps for the pen's volume keys, percent
TOOL_PREVIEW = 3.0
DOUBLE_CLICK = .6
KEY_LOG = 600  # recent key edges kept for diagnosis (codes and times only)
# ⑤ quick tap (no hold), key log 2026-10-05: a left click in input / notes modes; two within
# AIR_DOUBLE_WINDOW are a double-click there, and the next pointer tool in present mode.
AIR_TAP = 0x71
AIR_DOUBLE_WINDOW = .55
REREPORT = .15     # pressing ⑤ during a ③ hold makes the pen re-send 6B ~15 ms after 72/73
DRAG_KEY = 0x6B    # ③ long press: 6B while held, 00 on release
LASER_KEY = 0x64  # ② 激光键 (measured: press sends 64, no release code)
POINTER_HOLD_MAX = 90  # s: a ⑤ hold longer than this is a lost release report
HOLD_KEY_MAX = 90      # s: likewise for ⑧ (68 held, 69 lost): annotation pen / Ctrl
PV60_REFRESH = 10      # s: the device page's PV60 times are sent again at most this often
# -- refused presses (controller 'refused' -> 'refusal' for the capsule) ------------------
BUSY_CUE_GAP = 1.2     # s: the 'busy' cue at most this often, however often a pen is pressed
ENGINE_BUSY_SAME = .5  # s: an OpenLess "busy" told twice for one press ('busy' and 'refused') is one
MIC_OFF_SAME_PRESS = .3  # s: a 'mic_off' and a 'latch_off' this close are one press (another pen's is not)
LATCH_HINT = 'BS-OH085 笔灯在闪，再按一下 ⑥ 可熄灭'
PEN_KEYS = {'baseus': '⑥', 'pv60': '语音键'}
LATCH_OFF_TITLE = 'BS-OH085 笔麦已关闭'
LATCH_OFF_HINT = {'⑥': '再按 ⑥ 开始说话', '⑦': '再短按 ⑦ 记闪念笔记'}  # with nothing recording
LATCH_REMINDER = ('BS-OH085 笔灯还亮着', '按一下 ⑥ 熄灭')
NOT_STARTED = '没有开始录音'  # a refused press with no reason of its own (the capsule's own word)
# -- OpenLess slow channel: two recordings in a row like this get one notice per run ---------
SLOW_SPEECH = 2.5          # s of speech at least
SLOW_BASE_MS = 1500        # cut -> text slower than this + SLOW_PER_SECOND_MS per audio second
SLOW_PER_SECOND_MS = 150
SLOW_CHANNEL_NOTICE = ('最近两段录音期间没有收到 OpenLess 的流式文字，结束操作到出字分别用了 {first:.1f} 秒和 '
                       '{second:.1f} 秒。想更快出字，可以在 OpenLess 设置的「语音识别渠道」里换一个流式渠道，'
                       '或在点声设置里改用内置豆包。')
# -- keep-awake stream (prefs sounds.keep_awake) ---------------------------------------------
KEEP_AWAKE_IDLE = 30 * 60  # s: on battery it stops after this long without pen activity
KEEP_AWAKE_CUE = 3.0       # s: the stream a cue just played on is kept that long
POWER_CHECK = 30           # s between battery / mains reads
STATUS_HEARTBEAT = 60      # s: status.json is written when it changes, and at least this often


# One reply is at most rpc.MAX_OUTPUT (about 960 KB): the note list goes out in pages of whole notes
# of about this size. A single note longer than NOTE_MAX (bridge.notes) cannot be sent (beside it: the
# envelope); saving allows none, so only a file made by hand or an older version is one.
NOTES_PAGE = 600 << 10

EMPTY_REPLY = re.compile(r'(转写|识别|输入)(的)?(内容|文本|结果)?(为空|是空的)|没有(实质|有效|可整理|任何)(的)?内容|'
                         r'无(实质|有效)(性)?内容|请(提供|输入).{0,8}(文本|内容|转写)')

# -- speech engines (bridge.engines) -----------------------------------------------------
# The only secrets the UI may set; values stay in bridge.secrets (DPAPI) and are never
# returned, logged, put in a snapshot / status.json or written to prefs.json.
SECRET_NAMES = (SECRET_VOLC_API_KEY, SECRET_VOLC_ACCESS_TOKEN, SECRET_DASHSCOPE_API_KEY, SECRET_LLM_API_KEY)
ENGINE_NAMES = {'openless': 'OpenLess', 'volc': '豆包语音', 'dashscope': '阿里云百炼', 'hotkey': '其他语音软件'}
VOLC_MODES = {'bigmodel_async': 'async', 'bigmodel': 'stream', 'bigmodel_nostream': 'nostream'}
VOLC_AUTH = {'key': 'api_key', 'legacy': 'app'}
BAILIAN_MODEL = 'fun-asr-realtime'  # offered in both regions
ENGINE_BUSY = '正在录音或识别，请等本段结束后再更改语音引擎'
PROBE_KINDS = ('volc', 'dashscope', 'polish')
# Where to get keys: opened by the settings page's help links (besides GitHub reminders). The
# last is Bailian's international (Singapore) console. core_client.rs allowed_url mirrors the list.
HELP_URLS = (
    'https://www.volcengine.com/docs/6561/1354869',
    'https://console.volcengine.com/',
    'https://help.aliyun.com/zh/model-studio/get-api-key',
    'https://bailian.console.aliyun.com/',
    'https://modelstudio.console.alibabacloud.com/',
)
# Files an earlier DotVoice leaves in runtime/: their presence means this is not a fresh
# install, so the first-run wizard does not open by itself.
EXISTING_MARKERS = ('usage.json', 'usage-pv60.json', 'instances.json', 'devices.json', 'bindings.json', 'notes')


def cloud_settings(engine, hotwords=None):
    """bridge.engines.cloud.create_backend settings from prefs['engine'] (no keys in here).
    hotwords: Doubao's hotword source (a callable read when a recording starts), left out
    when prefs engine.volc.hotwords is False (a missing pref counts as on)."""
    volc, dashscope = engine['volc'], engine['dashscope']
    settings = {'engine': engine['kind'],
                'volc': {'auth': VOLC_AUTH[volc['auth']], 'app_id': volc['app_id'],
                         'resource_id': volc['resource_id'], 'mode': VOLC_MODES[volc['endpoint']]},
                'dashscope': {'model': dashscope['model'], 'region': dashscope['region']},
                'polish': dict(engine['polish'])}
    if hotwords is not None and volc.get('hotwords', True) is not False:
        settings['volc']['hotwords'] = hotwords
    return settings


def engine_signature(engine):
    """What the active backend is built from: a change means a rebuild (and a swap)."""
    kind = engine['kind']
    if kind == 'openless':
        return ('openless',)
    if kind == 'hotkey':
        return ('hotkey', json.dumps(engine['hotkey'], sort_keys=True))
    return (kind, json.dumps(engine[kind], sort_keys=True), json.dumps(engine['polish'], sort_keys=True))


def hotkey_profile(conf):
    """The hotkey bridge's profile from prefs engine.hotkey (ValueError: a message for the user)."""
    keys = conf.get('keys') or None
    if conf.get('profile') == hotkey.CUSTOM:
        return hotkey.get_profile(hotkey.CUSTOM, keys=keys, style=conf.get('style') or 'toggle')
    return hotkey.get_profile(conf.get('profile'), keys=keys)


class UnavailableBackend(VoiceBackend):
    """Stands in for an engine whose settings cannot be used yet (e.g. a custom shortcut not
    recorded): enabling the voice shows why; nothing falls back to another engine silently."""

    def __init__(self, label, message):
        self.label, self.message = label, message
        self.insert_text = True

    def connect(self):
        raise RuntimeError(self.message)

    def start(self):
        raise RuntimeError(self.message)

    def feed(self, pcm):
        pass

    def stop(self):
        pass

    def poll(self):
        return None

    def cancel(self):
        pass

    def close(self):
        pass


def _copy_to_clipboard(text):
    from .clipboard import copy_text
    copy_text(text)


def _foreground_hwnd():
    """The foreground window's handle (0 when none)."""
    from .elevation import foreground_window
    return foreground_window()[0]


def _typing_target():
    """The window a recording's text belongs to, asked when the user ends it: a built-in engine
    types only there (0: unknown, typed where the cursor is when the text comes). DotVoice's own
    window is unknown too: its 说完了 button was clicked there, on the way back to the text box."""
    from .elevation import foreground_window, process_name
    hwnd, pid = foreground_window()
    return 0 if pid and process_name(pid) == SHELL_EXE else hwnd


def _dotvoice_in_front():
    """One of DotVoice's own windows is in front: no dictation is ever typed into it."""
    from .elevation import foreground_window, process_name
    _, pid = foreground_window()
    return bool(pid) and process_name(pid) == SHELL_EXE


def _broken_off(reason):
    """An engine's error as the reason a recording was cut short: it may end in '，本段已取消', but
    what was heard by then is kept."""
    return re.sub(r'[，,；;]\s*本段(已取消|未完成)[。.]?$', '', reason.strip())


def sound_player_is_fake(sounds):
    """Tests inject a recording player; they must not open a real audio device."""
    from .sounds import _winsound_player
    return sounds.player is not _winsound_player


def windows_directory():
    """The Windows folder as the system reports it (GetWindowsDirectoryW), never %SystemRoot%:
    an elevated core must not start whatever program a user-set variable points at. None when
    it cannot be read."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(261)
        size = ctypes.WinDLL('kernel32').GetWindowsDirectoryW(buffer, len(buffer))
    except (OSError, AttributeError, ValueError):
        return None
    return Path(buffer.value) if 0 < size < len(buffer) and buffer.value else None


def _empty_transcript(result):
    """Nothing was really said: no text, or the polisher's reply to an empty
    transcript ("转写内容为空……请提供……") after very little voiced audio."""
    text = (result.get('text') or '').strip()
    if not text.strip('。，,.!！?？ \n') or not clean_note(text):
        return True  # also hesitation sounds alone ("嗯。"): the note would be empty
    speech = result.get('speech_seconds')
    if speech is not None:
        # The VAD misses whispers (controller.py WHISPER_SPEECH); the whisper detector does not.
        speech = max(speech, result.get('voice_seconds') or 0)
    return EMPTY_REPLY.search(text) is not None and (speech is None or speech < 1.5)


def _rid(receiver):
    """A receiver id from a controller notification: the id itself, or a target {'id', ...}."""
    if isinstance(receiver, dict):
        receiver = receiver.get('id')
    return receiver if isinstance(receiver, str) else None


def _spaced(label, text):
    """'PV60' + '正在录音' -> 'PV60 正在录音' (a space after Latin letters or digits)."""
    return label + (' ' if label[-1:].isascii() and label[-1:].isalnum() else '') + text


def _press(key):
    """'再按 ⑥' / '再按语音键'."""
    return '再按' + ('' if '一' <= key[:1] <= '鿿' else ' ') + key


def refusal_text(reason, pen, owner, key, latched=False, engine='OpenLess'):
    """(title, hint) for a refused press: who records or what is going on, and what to do now.
    `pen` / `owner` are the pens' labels (bridge.instances pen_label), `key` the key pressed. A
    refused Baseus latch (its microphone is on, the LED blinks) is told how to switch it off. No
    `pen` (the UI, a hotkey): the title names none."""
    owner = owner or '另一支笔'
    press = _press(key)
    wait = pen + ' · 请稍候' if pen else '请稍候'
    others = {'other_pen': (_spaced(owner, '正在录音'), '，说完' + press),
              'starting': (_spaced(owner, '正在接入'), '，说完' + press),
              'tail': (_spaced(owner, '正在收尾'), '，稍后' + press)}
    if reason in others:
        busy, then = others[reason]
        # Latched: the title says who records, the line how to put the LED out.
        return (busy, LATCH_HINT) if latched else (wait, busy + then)
    texts = {'processing': ('上一段还在识别', '稍等几秒，识别完' + press),
             'paused': ('语音输入已暂停', '点托盘图标或主窗口的「启用语音」后再按'),
             'reconnecting': ('正在重新连接 ' + engine, '连上后会响一声，' + press),
             'pv60_not_ready': (_spaced(pen or 'PV60', '还没准备好'), '正在连接接收器，几秒后再按语音键'),
             'pv60_retrying': (_spaced(pen or 'PV60', '还没准备好'), '接收器连接失败，正在自动重试'),
             'unknown_receiver': ('还认不出是哪支笔', '接收器刚插上？等几秒再按'),
             'engine_busy': ('另一台设备正在说话', '等它说完' + press),
             'external_notes': ('该软件只能输入到光标处', '笔记请用豆包、百炼或 OpenLess')}
    title, hint = texts.get(reason, (wait, '稍等几秒' + press))
    return title, LATCH_HINT if latched else hint


class Core:
    def __init__(self, base, backend, emit, smoke=False, monitor_factory=None,
                 tidepool=None, sound_player=None, controller_factory=Controller,
                 device_tree=None, openless_settings=None,
                 engine_factory=None, probe_factory=None, update_factory=UpdateWatch):
        """`backend` is the OpenLess engine (prefs engine.kind 'openless'); the other engines
        are built from prefs: `engine_factory(kind, engine_prefs)` and
        `probe_factory(kind, engine_prefs) -> (ok, message)` stand in for them in tests."""
        self.base, self.smoke = Path(base), smoke
        self._emit = emit
        self.lock = threading.RLock()
        self.mode_lock = threading.Lock()
        self.switch_lock = threading.Lock()
        self.apply_lock = threading.Lock()  # _apply_airmouse runs from RPC, HID and key threads
        self.engine_lock = threading.RLock()  # engine swaps (prefs_set from RPC threads)
        self.probe_lock = threading.Lock()
        self.probing = set()
        self.closed = threading.Event()
        self.actions = ThreadPoolExecutor(max_workers=1, thread_name_prefix='key-action')
        self.runtime = self.base / 'runtime'
        prefix = 'smoke-' if smoke else ''
        # Decided before anything below writes to runtime/: has DotVoice run here before?
        prefs_path = self.runtime / (prefix + 'prefs.json')
        existing = prefs_path.exists() or (not smoke and any((self.runtime / name).exists()
                                                              for name in EXISTING_MARKERS))
        # API keys: DPAPI-encrypted in runtime/secrets.json (bridge.secrets), never in prefs.
        self.secrets = secrets.configure(self.runtime)
        self.openless_backend = backend
        self.engine_factory, self.probe_factory = engine_factory, probe_factory
        self.hotkey_scan = hotkey.scan               # read-only app detection (tests replace these)
        self.process_names = hotkey.running_processes
        self.state = {'phase': 'disconnected', 'message': ''}
        self.result = None
        self.arm_epoch = 0
        self.rearm = None  # (arm epoch, token) while an engine swap's re-arm is on its way (_rearm)
        self.visible = True
        self.probe = False
        self.last_key = None
        self.last_codes = {}  # HID path -> last vendor code (edges per receiver)
        self.pending_mode = None
        self.live_text = ''
        self.live_source = None  # 'remote' | 'cloud': the recognizer that provides the final text
        self.tool = 'laser'
        self.pointer_down = False
        self.laser_on = False
        self.last_air_double = float('-inf')
        self.last_air_edge = float('-inf')
        self.annotate_at = None
        self.key_log = deque(maxlen=KEY_LOG)
        self.key_log_dirty = False
        self.key_log_start = time.monotonic()
        self.battery_alerted = {}  # receiver id -> alert levels already shown
        self.ring = None  # the battery figure the pages last had for the pen its ledger follows
        # Several identical receivers: names, battery, which one records (instances.json).
        self.instances = InstanceRegistry(self.runtime / (prefix + 'instances.json'), tree=device_tree)
        self.notes_store = NoteStore(self.runtime / (prefix + 'notes'))
        self.note_pages = OrderedDict()  # listing id -> its replies after the first (notes())
        self.note_pages_lock = threading.Lock()
        # The preferred device (devices.json 'device'): 'auto' unless the user picked one. Both pens
        # stand by either way; a choice only names the pen the pages describe and its 续航 ledger.
        self.preference = 'auto'
        self.device_options = [{**v, 'present': False} for v in PROFILES.values()]
        self.pv60_mode = None  # the user's own PV60 recording mode (devices.json pv60_mode); None: never chosen
        settings_path = self.runtime / 'devices.json'
        if settings_path.exists() and not smoke:
            try:
                settings = json.loads(settings_path.read_text(encoding='utf-8'))
                if isinstance(settings, dict):  # null / [] / {"device": []}: keep the defaults
                    device = settings.get('device')
                    if isinstance(device, str) and (device in PROFILES or device == 'auto'):
                        self.preference = device
                    self.pv60_mode = pv60_mode(settings.get('pv60_mode'))
                    if 'hold' in (settings.get('pv60_mode'), settings.get('mode')):
                        # 按住说话 is retired (0.12): saved as 单击切换, so no old file brings it back.
                        self._write_devices({**settings, 'mode': 'toggle',
                                             **({'pv60_mode': 'toggle'} if self.pv60_mode else {})})
            except (OSError, ValueError):
                pass
        # The recording mode is the PV60 voice key's (the Baseus pen's keys encode both ways). Its
        # down and up arrive together (~20-25 ms apart) and a long press of it is the firmware air
        # mouse (0x0D, no 0x17), so only 单击切换 works; an older 'hold' is read as 'toggle'.
        self.mode = self.pv60_mode or 'toggle'
        self.pv60_status = {}       # controller.pv60_view() for the device page
        self.pv60_shown = ('absent', '', None, None, None, 0, 0)  # what the page was last sent
        self.pv60_battery_at = None
        # One 续航 ledger per model: a recording counts for the pen it was made with, whichever the
        # pages show. (Before 0.14.12 usage.json took the PV60's too, unless it was the preferred one;
        # nobody can tell those apart any more, so they stay there.)
        self.ledgers = {'baseus': UsageLedger(self.runtime / (prefix + 'usage.json')),
                        'pv60': UsageLedger(self.runtime / (prefix + 'usage-pv60.json'))}
        self.recorder = (None, None)  # (model, receiver id) of the current recording, or the last one
        self.prefs = Preferences(prefs_path, self._legacy_prefs(), existing=existing)
        self.prefs_emit_lock = threading.Lock()
        self._repair_prefs()
        if not smoke and not existing:
            # Kept at once: usage.json written on exit must not turn an unfinished wizard into "done".
            self._save_prefs()
        # Learning progress is emitted directly: it runs under the keymap lock,
        # and snapshot() takes the core lock before the keymap lock.
        self.keymap = Keymap(self.runtime / (prefix + 'bindings.json'), on_learn=self._learn_progress)
        self.sounds = Sounds(self.runtime / 'sounds', lambda: self.prefs.get('sounds'), sound_player)
        self.keep_awake = KeepAwake()
        # An output device kept awake needs no lead-in silence before a cue (a stream started a
        # moment ago, on battery after an idle spell, has not woken the device yet).
        self.sounds.awake = lambda: self.keep_awake.awake()
        self.upstream = None if smoke else UpstreamWatch(self.runtime / 'openless-live-text.json')
        self.app_updates = None if smoke else update_factory(self.runtime / 'app-update.json', VERSION)
        self.tidepool = tidepool or TidepoolAdapter()
        self.tidepool_state = {'installed': False, 'receiver_running': None,
                               'control_supported': False, 'device_online': None,
                               'message': '正在检查本机 Tidepool 接收器…'}
        self.tidepool_polled = threading.Event()  # the first status above has been read
        # _restore_arm at logon: OpenLess may still be starting, so the first failed connects
        # stay quiet until this monotonic time (or the first 'idle'); the retries go on as usual.
        self.restore_quiet_until = 0.0
        self.log_lock = threading.Lock()  # ui-errors.log: RPC workers, ticker and key actions
        self.airmouse = AirMouse(lambda: self.prefs.get('airmouse'),
                                 lambda: self.keymap.airmouse_vks('baseus'))
        self.airmouse.remap_enabled = False  # _apply_airmouse decides once receivers are known
        # Runs inside the keyboard hook: hand off at once, never emit from there.
        self.airmouse.on_lock = lambda locked, how: self._submit(self.emit, 'drag', {'locked': locked, 'how': how})
        self.airmouse.on_wheel = self._magnifier_wheel
        # ④'s long press right-clicks only while 6D is bound to it (its B then never types).
        self.airmouse.right_click_bound = lambda: '6d' in self.keymap.bindings('baseus').get('right_click', {}).get('fire', ())
        # Administrator windows drop synthetic input (UIPI, bridge.elevation): every click,
        # scroll, typed text and hotkey asks first, and the user is told once per window.
        self.uipi = UipiWatch()
        self.airmouse.before_input = self._input_check
        self.clipboard = _copy_to_clipboard  # text an administrator window refused is kept here
        engine = self.prefs.get('engine')
        self.engine_kind = engine['kind']
        # Refused presses and the Baseus latch they leave on (set before the controller can notify).
        self.latches = {}             # receiver id (None: unknown) -> its label, while its microphone is on
        self.latch_reminder = False   # one was refused during a recording: remind when that has ended
        self.busy_cue_at = float('-inf')
        self.cue_lock = threading.Lock()  # the busy cue's decision and its rate limit, from any thread
        self.engine_busy_at = {}           # 'busy' / 'refused' -> when OpenLess busy last came that way
        self.mic_off_at = float('-inf')
        self.start_cued = False       # this recording's start cue has played
        self.slow_runs = []           # stop -> text (ms) of the OpenLess recordings in a row that looked slow
        self.slow_hinted = False      # the slow-channel notice is shown once per run
        self.live_partials = 0        # OpenLess live (non-final) partials of this recording
        # Keep-awake stream: on battery only while the pens are in use (pen keys, movement, arm).
        self.pen_active_at = time.monotonic()
        self.pv60_pen_at = None
        self.power = on_battery       # () -> bool; tests replace it
        self.power_state = (float('-inf'), False)
        self.keep_awake_lock = threading.Lock()  # one start / stop decision at a time (_apply_keep_awake)
        self.keep_awake_waking = False  # a 'keep-awake' thread a pen report started has not finished
        self.keep_awake_idle = False  # stopped on battery for idleness (pen activity restarts it)
        self.status_signature, self.status_at = None, float('-inf')
        self.controller = controller_factory(self.notify, self._backend_or_placeholder(engine),
                                             device=self.preference, mode=self.mode)
        # PV60 keys: handed off from its HID thread (the receiver's keepalive runs there).
        self.controller.on_device_key = self._queue_device_key
        self.controller.on_voice_key = self._voice_key
        # PV60 HID diagnostics (runtime/pv60-trace.txt): report bytes, timings and errors only.
        self.pv60_trace = None if smoke else PV60Trace(self.runtime / 'pv60-trace.txt', version=VERSION)
        self.controller.pv60_trace = self.pv60_trace
        self.controller.route_of = self._route_of
        self.controller.default_route = self._default_route
        self.controller.follow = self.instances.follow
        self.controller.whisper_mode = self.prefs.get('voice', 'whisper')
        # Opt-in (prefs diagnostics.save_audio): the last recordings, raw and as sent, for
        # tuning the 气声 front end. Local files only, never uploaded (bridge.diagnostics).
        self.diagnostics = AudioDiagnostics(
            self.runtime / 'diagnostics',
            enabled=lambda: not self.smoke and bool(self.prefs.get('diagnostics', 'save_audio')))
        self.diagnostics.context = {'version': VERSION}
        self.controller.diagnostics = self.diagnostics
        self.app_mode = self.prefs.get('mode')
        self.airmouse.buttons = self.app_mode != 'present'  # ⑤ clicks, ③ grabs, ④ right-clicks
        # Present mode: the pen's own letters (④ long press: B = black screen) stay native.
        self.airmouse.guard.letters = self.app_mode != 'present'
        self.tool = self.prefs.get('present', 'tool')
        self.tool_preview = None  # (timer, tool) while preview_tool shows one
        self.preview_lock = threading.Lock()
        try:
            self.controller.set_destination('notes' if self.app_mode == 'notes' else 'input')
        except (ValueError, RuntimeError, TimeoutError, queue.Full):
            pass
        from .fast_insert import OpenLessSettings
        self.openless = openless_settings or OpenLessSettings()
        factory = monitor_factory
        if factory is None:
            from .rawinput import RawMonitor
            factory = RawMonitor
        self.monitor = factory(self.on_hid, lambda error: self.notify('notice', error),
                               self._devices_changed)
        self.guard = self.airmouse.guard  # pen shortcut guard (prefs pen.guard_shortcuts)

    @property
    def selected(self):
        """The model the pages describe (its record key, the wizard, the 续航 ledger): the user's
        own choice, else - automatic - the PV60 when it is the only pen plugged in."""
        if self.preference in PROFILES:
            return self.preference
        present = {d['id'] for d in self.device_options if d['present']}
        return 'pv60' if present == {'pv60'} else 'baseus'

    @property
    def ledger(self):
        """The 续航 ledger the pages show (`selected`)."""
        return self.ledgers[self.selected]

    @ledger.setter
    def ledger(self, value):
        self.ledgers[self.selected] = value

    def _counting(self):
        """The ledgers time passes for: the PV60's only once one was here (no empty file before)."""
        return [ledger for model, ledger in self.ledgers.items()
                if model in ('baseus', self.selected) or ledger.dirty or self.instances.knows(model)]

    def _recorder_ledger(self):
        """(ledger, receiver id) of the pen that records or recorded last."""
        model, receiver = self.recorder
        return self.ledgers.get(model) or self.ledger, told_apart(receiver)

    def _count(self, problem, method, value=None):
        """Put the recording pen's numbers in its ledger. Whatever is wrong with that file, the
        recording goes on: the 续航 page says `problem`."""
        ledger, receiver = self._recorder_ledger()
        try:
            call = getattr(ledger, method)
            call(pen=receiver) if value is None else call(value, pen=receiver)
        except Exception:
            ledger.warning = problem

    def _recent_sessions(self):
        """Both pens' newest recordings, oldest first."""
        sessions = [record for ledger in self.ledgers.values() for record in ledger.recent_sessions()]
        sessions.sort(key=lambda record: record['ended'] if isinstance(record.get('ended'), (int, float)) else 0)
        return sessions[-20:]

    def _legacy_prefs(self):
        """Carry 0.6 settings forward the first time prefs.json is created.
        The old floating-note switch is not migrated: the capsule is a new
        feature (mode feedback), so it starts enabled."""
        saved = self.ledgers['pv60' if self.preference == 'pv60' else 'baseus'].data
        patches = []
        if isinstance(saved.get('reduced_motion'), bool):
            patches.append({'appearance': {'reduced_motion': saved['reduced_motion']}})
        return patches

    def _repair_prefs(self):
        """A choice an earlier version offered that cannot work (Bailian's Paraformer is Beijing-only):
        what the settings page does when the region is switched."""
        conf = self.prefs.get('engine', 'dashscope')
        if conf['region'] == 'intl' and str(conf['model']).startswith('paraformer'):
            try:
                self.prefs.update({'engine': {'dashscope': {'model': BAILIAN_MODEL}}}, persist=False)
            except ValueError:
                return
            self._save_prefs()

    # -- lifecycle ------------------------------------------------------------
    def start(self):
        try:
            self.notes_store.purge_trash()
        except OSError:
            pass
        self.diagnostics.purge()  # debug recordings older than 24 h go, switched on or not
        self._apply_keep_awake()  # first: whether cues need their lead-in silence
        if not self.smoke:
            # Old cue caches and self-test dumps this app wrote earlier (allow-list only).
            clean_runtime(self.runtime, SOUND_VERSION, {self.prefs.get('sounds', 'volume')})
        self.sounds.prepare()
        if not self.smoke:
            self.monitor.start()
            threading.Thread(target=self._poll_tidepool, name='tidepool-poll', daemon=True).start()
        threading.Thread(target=self._ticker, name='core-ticker', daemon=True).start()
        self._apply_airmouse()
        if not self.smoke and self.prefs.get('general', 'restore_armed') and self.prefs.get('voice', 'armed'):
            # Like the arm key: off this thread, as an exclusive arm may wait for Tidepool.
            threading.Thread(target=self._restore_arm, name='restore-arm', daemon=True).start()

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.monitor.close()
        except Exception:
            pass
        self.airmouse.stop()
        self.keep_awake.stop()
        self.keymap.learn_cancel()
        self.controller.close()
        if self.pv60_trace is not None:
            self.pv60_trace.flush(force=True)
        # A presenter borrows Tidepool's input slot; quitting returns it only
        # after our microphone/backend are released, preserving manual pauses.
        if not self.smoke and self.controller.shutdown_released:
            with self.switch_lock:
                try:
                    for _ in range(3):  # its receiver may still be cancelling: a moment, then it stays paused
                        if self.tidepool.restore_presenter_pause() or getattr(self.tidepool, 'presenter_pause', None) is None:
                            break
                        time.sleep(.5)
                except (OSError, ValueError, RuntimeError) as error:
                    self.log_ui_error('tidepool-restore', str(error))
        self.actions.shutdown(wait=False, cancel_futures=True)
        with self.lock:
            for ledger in self._counting():
                try:
                    ledger.tick('disconnected')
                    if not self.smoke:
                        ledger.save()
                except OSError:
                    pass

    def emit(self, kind, value):
        try:
            self._emit(kind, value)
        except Exception:
            pass  # A closed shell pipe must never stop audio or HID cleanup.

    # -- events from the controller ------------------------------------------
    STATEFUL = ('state', 'result', 'audio_usage', 'session_metrics', 'key')

    def notify(self, kind, value):
        if kind == 'refused' and isinstance(value, dict) and value.get('reason'):
            self._refusal(value)  # a pen's press refused: {reason, pen, owner, key, latched}
            return
        if kind == 'busy':
            # OpenLess serves one session at a time and another device (Tidepool, or another
            # client) is talking: this press is refused like any other. The connection stays up.
            self._refusal({'reason': 'engine_busy'}, 'busy')
            return
        if kind == 'latch_off':
            self._latch_off(value if isinstance(value, dict) else {})
            return
        if kind == 'refused':
            # No reason of its own (controller _refuse): the hotkey bridge cannot keep a note, the
            # Baseus receiver failed to open beside the PV60. On the capsule like any refused press.
            self._plain_refusal(value if isinstance(value, dict) else {})
            return
        if kind == 'failed':
            # A built-in engine could not finish this one recording (network, server). Not an
            # error state; the connection stays up. The capsule says so (it would otherwise just
            # fold away), and the wizard shows a failed test where its result would be.
            self.emit('notice', value.get('message') or BUSY_NOTICE)
            self.emit('session_failed', {'message': value.get('message') or ''})
            if value.get('test'):
                self.emit('wizard_result', {'text': '', 'test': True, 'error': value.get('message') or ''})
            self.sounds.play('error')
            return
        if kind == 'mic_off':
            # A press that only switched off a pen microphone whose "on" report was lost (or that
            # the wizard's key test switched on): the stop cue says this press arrived, the capsule
            # says to press once more.
            self._mic_off(value)
            return
        if kind == 'empty':
            # No speech, nothing sent: the same cue as the other empty outcomes, so a hold-mode
            # release is heard.
            self.emit(kind, value)
            self.sounds.play('disarmed')
            return
        if kind not in self.STATEFUL:
            if kind == 'partial':
                # Backend live text: OpenLess ('remote') or a built-in cloud engine ('cloud').
                self.live_text, self.live_source = value.get('text', ''), value.get('source')
                if value.get('source') == 'remote':
                    if not value.get('final'):
                        self.live_partials += 1  # streamed while this one records (_slow_channel)
                    if self.upstream:
                        self.upstream.supported()  # OpenLess forwards live text: no reminder needed
            self.emit(kind, value)  # level, notice, partial, tidepool…: no shared state
            return
        if kind == 'result' and value.get('not_typed') and not value.get('test'):
            value = self._keep_text(value)  # clipboard first: outside the lock
        sound = None
        saved = None
        notice = None
        event = kind
        with self.lock:
            if kind == 'state':
                previous = self.state['phase']
                value = {**value, 'armed': self.controller.want_armed}
                phase = value['phase']
                owner = value['owner'] if isinstance(value.get('owner'), dict) else None
                if owner is not None:
                    # The pen recording (mic / owner / tail pass through as the controller sent them).
                    value['owner_label'] = self._pen_label(owner)
                if owner is not None or phase == 'starting':
                    self.recorder = ((owner or {}).get('model'), _rid((owner or {}).get('receiver')))
                if phase == 'idle' and (self.result or {}).get('note_error') and previous in BUSY:
                    value['message'] = self.result['note_error']  # never "saved" beside it
                self.state = value
                if phase == 'starting':
                    self.result = None
                    self.live_text, self.live_source = '', None
                    self.live_partials = 0
                recording, receiver = self._recorder_ledger()
                for ledger in self._counting():
                    mine = ledger is recording
                    try:
                        # (a voice switched on / off is saved after the cue)
                        ledger.tick(phase if mine or phase not in BUSY else 'idle', defer=True, pen=receiver if mine else None)
                    except OSError:
                        ledger.phase = phase
                        ledger.warning = '续航记录写入失败；语音输入仍可使用。'
                sound = self._phase_sound(previous, phase, value)
                if phase not in BUSY and self.pending_mode:
                    self._submit(self._apply_pending)
            elif kind == 'result' and value.get('test'):
                # A setup-wizard test: shown in the wizard only. Nothing was typed (an external
                # app typed into the wizard's own box) and nothing is saved as a note.
                event = 'wizard_result'
                self._count('本次时长未能保存；语音输入仍可使用。', 'completed')
                heard = (value.get('text') or '').strip() or value.get('external')
                # Never the success chime: it says "typed at the cursor", and nothing was. The
                # wizard shows the text; the capsule says it was a test (overlay).
                sound = None if heard else 'disarmed'
            elif kind == 'result':
                # A built-in engine's recognition broke off: why. The text is what was heard by then,
                # and only here is it known what became of it.
                broken = _broken_off(value['interrupted']) if value.get('interrupted') else ''
                if value.get('destination') == 'notes' and _empty_transcript(value):
                    value = {**value, 'note_skipped': True}
                    sound = 'disarmed'
                    notice = f'{broken}；还没有识别出可以保存的内容' if broken else None
                elif value.get('destination') == 'notes':
                    # The whole recording becomes one note; you decide when it ends.
                    try:
                        note = self.notes_store.add(value.get('text', ''), [], value.get('audio_seconds'),
                                                    interrupted=bool(broken))
                        value = {**value, 'note_id': note['id'] if note else None}
                        saved = note
                        notice = f'{broken}；已识别的部分已保存为笔记' if broken else None
                    except (OSError, ValueError):
                        value = {**value, 'note_error': '笔记未能保存，请从本次结果复制文字。'}
                        notice = f'{broken}；已识别的部分未能保存为笔记，请从本次结果复制' if broken else None
                elif not value.get('external') and not (value.get('text') or '').strip():
                    # Nothing recognised, so nothing was typed: no success chime. (The hotkey
                    # bridge never sees the words: its empty text means "handed over".)
                    value = {**value, 'empty_text': True}
                    sound = 'disarmed'
                    notice = f'{backend_label(self.controller.backend)} 没有识别出文字，没有输入任何内容'
                self.result = value
                self._count('本次时长未能保存；语音输入仍可使用。', 'completed')
                if not value.get('note_skipped') and not value.get('empty_text'):
                    sound = 'done_notes' if value.get('destination') == 'notes' else 'done_input'
                if value.get('not_typed') or value.get('note_error') or broken:
                    # Nothing reached the window, the note was not saved, or it is not all of what was
                    # said: no success chime.
                    sound = 'error'
            elif kind == 'audio_usage':
                self._count('本次时长未能保存；语音输入仍可使用。', 'audio', value)
                return
            elif kind == 'session_metrics':
                # With its latency: recent_sessions and status.json.
                self._count('本次时长未能保存；语音输入仍可使用。', 'session', value)
                notice = self._slow_channel(value)
                event = None  # bookkeeping only; the pages read it from the usage view
            elif kind == 'key':
                self.last_key = {'action': value, 'at': time.time()}
        if event is not None:
            self.emit(event, value)
        if sound:
            self.sounds.play(sound)  # feedback first; bookkeeping below may touch the disk
        if notice:
            self.emit('notice', notice)
        if kind == 'state':
            self._sync_active(value['phase'])
            self._latch_phase(value)
            with self.lock:
                for ledger in self._counting():
                    try:
                        ledger.save_pending()
                    except OSError:
                        ledger.warning = '续航记录写入失败；语音输入仍可使用。'
        if saved:
            self.emit('note_saved', {'id': saved['id']})

    # -- administrator windows (UIPI) ---------------------------------------------
    def _input_check(self, kind):
        """Right before a click, scroll or hotkey (HID, timer or keyboard-hook thread): an
        administrator window in front drops it. It is still sent; the first time per window
        the user is told why nothing happened (handed off: never emit from the hook)."""
        info = self.uipi.blocked(kind)
        if info is not None and info.get('first'):
            self._submit(self.emit, 'elevated', self._elevated_view(info))
        return info

    def _guard_sender(self, sender):
        """The hotkey bridge's key sender, asking _input_check first."""
        def send(events):
            self._input_check('hotkey')
            return sender(events)
        send.inner = sender
        return send

    @staticmethod
    def _elevated_view(info):
        return {key: info.get(key) for key in ('kind', 'process', 'first', 'message')}

    def _keep_text(self, value):
        """Typed text did not reach the window (administrator window, lock screen, UAC prompt,
        another window in front, a recognition that broke off): put it on the clipboard and say so
        with the result; it is never lost."""
        text = (value.get('text') or '').strip()
        copied = False
        if text and not self.smoke:
            try:
                self.clipboard(text)
                copied = True
            except (ValueError, OSError):
                pass
        can_elevate = bool(self.uipi.own().get('can_elevate'))
        return {**value, 'copied': copied,
                'not_typed_message': kept_message(copied, can_elevate, value.get('not_typed'),
                                                  _broken_off(value.get('interrupted') or ''))}

    # -- receivers (several identical pens) ---------------------------------------
    def pens_view(self):
        """The pens as the pages list them. A pen has one battery figure everywhere: the one its
        ledger follows gets the figure of the 续航 page's ring (a small rebound smoothed away)."""
        pens = self.instances.snapshot()
        battery, _ = self.ledgers['baseus'].battery_view()
        if battery:
            named = battery.get('pen')  # None: a ledger older than that note, or a pen Windows cannot place yet
            mine = [pen for pen in pens if pen['model'] == 'baseus' and named in (None, pen['id'])]
            # Only for the very report the ring shows, and only when it is certain whose it is.
            if len(mine) == 1 and mine[0]['battery'] and mine[0]['battery']['percent'] == battery['raw']:
                mine[0]['battery']['percent'] = battery['percent']
        return pens

    def _emit_instances(self):
        self.emit('instances', self.pens_view())

    def _sync_active(self, phase):
        """instances[].active follows the pen that is recording; starting stamps last_used."""
        rid = None
        if phase in ('starting', 'recording'):
            receiver = getattr(self.controller, 'session_receiver', None)
            rid = receiver.get('id') if receiver else None
            owner = getattr(self.controller, 'owner', None)
            if rid is None and isinstance(owner, dict) and owner.get('model') == 'pv60':
                rid = self.instances.first_present('pv60')
        if self.instances.set_active(rid, used=phase == 'starting' and rid is not None):
            self._emit_instances()

    def _route_of(self, event):
        """Controller hook: the receiver an HID event came from, as a capture target."""
        return self.instances.target_for(event.get('path', ''))

    def _default_route(self, device):
        """Controller hook: which receiver's microphone to open when arming."""
        return self.instances.default_target(device) if device == 'baseus' else None

    def _reroute(self):
        """The Baseus receiver whose microphone is open went away: move to a present one."""
        control = self.controller
        if getattr(control, 'capture', None) is None:
            return
        current = getattr(control, 'capture_target', None)
        if current is not None and self.instances.is_present(current['id']):
            return
        best = self._default_route('baseus')
        if best is not None and (current or {}).get('id') != best['id']:
            control.command('route', receiver=best)

    def rename_instance(self, id=None, label=''):
        """RPC {id, label}: name a pen ("我的 BS-OH085"); an empty label restores "BS-OH085 #n"."""
        try:
            self.instances.rename(id, label)
        except KeyError:
            return {'error': '没有找到这支笔'}
        except ValueError as error:
            return {'error': str(error)}
        listing = self.pens_view()
        self.emit('instances', listing)
        return {'instances': listing}

    def _phase_sound(self, previous, phase, value=None):
        value = value or {}
        notes = self.controller.session_destination == 'notes'
        if phase != 'recording':
            self.start_cued = False
        elif not self.start_cued and (value.get('mic') == 'live' and not self._stopped(value) if 'mic' in value
                                      else previous == 'starting'):
            # The engine confirmed the session. A PV60 recording (its state says 'mic') is cued only
            # once its pen microphone is heard: never while it is still opening ('warming', 'slow'),
            # nor first heard after its stop key (the stop cue alone answers that press).
            self.start_cued = True
            return 'start_notes' if notes else 'start_input'
        if previous == 'recording' and phase == 'processing':
            return 'stop'
        if phase == 'idle':
            self.restore_quiet_until = 0.0  # connected: later errors are heard again
        if phase == 'error' and previous != 'error':
            return None if time.monotonic() < self.restore_quiet_until else 'error'
        if previous in ('disconnected', 'error') and phase == 'idle':
            return 'armed'
        if phase == 'disconnected' and previous != 'disconnected' and not self.controller.want_armed:
            return 'disarmed'
        return None

    def _stopped(self, value):
        """A 'recording' state (controller thread, under _state): its stop key was pressed. Its tail
        runs ('tail'), or is cut already - a 'live' state can come after the cut (a capture burst,
        or a stop pressed while the engine started): the owner's own stop time says so."""
        if value.get('tail'):
            return True
        owner = getattr(self.controller, 'owner', None)
        return isinstance(owner, dict) and owner.get('stop') is not None

    # -- refused presses and the Baseus latch ---------------------------------------
    def _pen_label(self, pen):
        """{'model', 'receiver'} -> 'BS-OH085' / 'PV60' / 'BS-OH085 #2' / the user's own name."""
        if not isinstance(pen, dict):
            return None
        receiver = pen.get('receiver', pen.get('id'))
        return self.instances.pen_label(pen.get('model'), _rid(receiver))

    def _overlay_enabled(self):
        try:
            return bool(self.prefs.get('overlay', 'enabled'))
        except (KeyError, TypeError):
            return True

    def _fallback_notice(self, title, hint):
        """The capsule shows refusals and the latch; with it switched off, the main window does."""
        if not self._overlay_enabled():
            self.emit('notice', f'{title}：{hint}' if hint else title)

    def _recording_now(self):
        """A recording is starting, running or collecting its tail: say nothing out loud."""
        return self.state.get('phase') in ('starting', 'recording')

    def _refusal(self, value, kind='refused'):
        """A press that started nothing (controller 'refused', OpenLess busy, a quick note): the
        capsule says who records and what to do; the 'busy' cue only when nobody records (it must
        never reach a pen microphone), at most every BUSY_CUE_GAP. OpenLess busy is someone else
        talking: never a cue. Any thread. `kind`: the controller notification it came as
        ('refused' / 'busy')."""
        reason = value.get('reason')
        if reason == 'key_test':
            return  # the setup wizard tests the keys and shows the press itself
        now = time.monotonic()
        paired = False
        if reason == 'engine_busy':
            # An older controller told OpenLess's "busy" twice for one press ('busy', then
            # 'refused'): shown once. Two presses are two refusals (the capsule counts ×2).
            other = 'refused' if kind == 'busy' else 'busy'
            if now - self.engine_busy_at.get(other, float('-inf')) < ENGINE_BUSY_SAME:
                self.engine_busy_at[other] = float('-inf')  # paired: the next one is a new press
                paired = True
            else:
                self.engine_busy_at[kind] = now
        pen = value.get('pen') if isinstance(value.get('pen'), dict) else {}
        owner = value.get('owner') if isinstance(value.get('owner'), dict) else None
        model = pen.get('model')
        if model is None and reason == 'engine_busy':
            model = getattr(self.controller, 'last_source', None)
        elif model is None and reason in ('pv60_not_ready', 'pv60_retrying'):
            model = 'pv60'  # the UI or the hotkey asked for the PV60 that stands by
        key = value.get('key') or PEN_KEYS.get(model, '录音键')
        latched = bool(value.get('latched'))
        # No pen (the UI, the tray, a hotkey): the title names none.
        pen_label = self._pen_label({**pen, 'model': model}) if model else ''
        owner_label = self._pen_label(owner)
        engine = 'OpenLess' if self.engine_kind == 'openless' else backend_label(getattr(self.controller, 'backend', None))
        title, hint = refusal_text(reason, pen_label, owner_label, key, latched, engine)
        # OpenLess busy: another client is in a session (Tidepool's pen, OpenLess's own hotkey on
        # this PC's microphone), maybe recording right now - quiet, though nothing of ours records.
        quiet = reason == 'engine_busy' or self._recording_now() or (
            owner is not None and reason in ('other_pen', 'starting', 'tail'))
        if latched and model in ('baseus', None):
            rid = self.instances.follow(_rid(pen.get('receiver')))
            self.latches[rid] = pen_label or 'BS-OH085'
            recording = self.state.get('phase') in BUSY or getattr(self.controller, 'owner', None) is not None
            if reason != 'engine_busy' and recording:
                # Still on when this recording (or the PV60 press reserving one) has ended: say so once.
                # Not after OpenLess busy: its busy phase is this press's own 'starting', and the other
                # device's recording ends unseen here (the refusal already says how to put the LED out).
                # Nor when this press is handled only after that recording ended: this refusal, shown
                # now, says it - never after the next recording.
                self.latch_reminder = True
            if self.instances.set_latched(rid, True):
                self._emit_instances()
        if paired:
            return  # the same press, told twice: its latch is remembered, it is shown once
        self.emit('refusal', {'reason': reason, 'title': title, 'hint': hint, 'pen_label': pen_label,
                              'owner_label': owner_label, 'latched': latched, 'quiet': quiet,
                              'at': time.time(), 'model': model})
        # Decided again right before the cue: a recording may have started meanwhile.
        with self.cue_lock:
            now = time.monotonic()
            if not quiet and not self._recording_now() and now - self.busy_cue_at >= BUSY_CUE_GAP:
                self.busy_cue_at = now
                self.sounds.play('busy')
        self._fallback_notice(title, hint)

    def _plain_refusal(self, value):
        """controller 'refused' {message} with no reason (_refuse): a note with the hotkey bridge,
        the Baseus receiver failing to open beside the PV60. Mostly said before any 'starting', so
        no card is up: the capsule says it like any refused press. The error cue as before (pressing
        again will not help); nobody else records, the press got past the reservation. Without the
        capsule the main window says it, in the controller's own words."""
        message = value.get('message') or BUSY_NOTICE
        model = getattr(self.controller, 'last_source', None)  # the pen this press came from
        pen_label = self._pen_label({'model': model}) if model else ''
        if message == EXTERNAL_NOTES_NOTICE:
            reason = 'external_notes'
            title, hint = refusal_text(reason, pen_label, None, PEN_KEYS.get(model, '录音键'))
        else:
            reason, title, hint = 'refused', NOT_STARTED, message
        self.emit('refusal', {'reason': reason, 'title': title, 'hint': hint, 'pen_label': pen_label,
                              'owner_label': None, 'latched': False, 'quiet': False, 'at': time.time(), 'model': model})
        if not self._overlay_enabled():
            self.emit('notice', message)
        self.sounds.play('error')

    def _mic_off(self, message):
        """controller 'mic_off': a Baseus 75 / 7b while idle, and no refused press remembered for
        that pen (its start report was lost, or the wizard's key test switched it on). Its microphone
        is off and nothing records: on the capsule as the pen's own mic-off report; the stop cue says
        this press arrived. Without the capsule the main window keeps the whole explanation."""
        quick = message in (QUICK_MIC_OFF_NOTICE, QUICK_TESTED_MIC_OFF_NOTICE)
        self.emit('latch', {'kind': 'off', 'title': LATCH_OFF_TITLE, 'hint': LATCH_OFF_HINT['⑦' if quick else '⑥'],
                            'pen_label': self._pen_label({'model': 'baseus'})})
        if not self._overlay_enabled():
            self.emit('notice', message)
        self.mic_off_at = time.monotonic()
        self.sounds.play('stop')

    def _latch_off(self, value):
        """controller 'latch_off' {pen, idle}: a pen reported its microphone off (75 / 7b) after a
        press that started nothing: the LED is out. A soft tick unless someone records."""
        pen = value.get('pen') if isinstance(value.get('pen'), dict) else {}
        rid = self.instances.follow(_rid(pen.get('receiver')))
        self._follow(self.latches)
        label = self.latches.pop(rid, None)
        if label is None and rid is None and len(self.latches) == 1:
            rid, label = self.latches.popitem()  # the receiver was not told apart: the one that is on
        if not self.latches:
            self.latch_reminder = False
        if self.instances.set_latched(rid, False):
            self._emit_instances()
        quiet = self._recording_now()
        idle = value.get('idle')
        if idle is None:
            idle = self.state.get('phase') == 'idle'
        hint = ''  # another pen still records or is recognised: a press now would be refused again
        if idle:
            hint = LATCH_OFF_HINT['⑦' if value.get('key') == '⑦' else '⑥']
        self.emit('latch', {'kind': 'off', 'title': LATCH_OFF_TITLE, 'hint': hint,
                            'pen_label': self._pen_label(pen) if pen.get('model') else (label or 'BS-OH085')})
        # One press, one cue: a 'mic_off' for the same press already played the stop cue.
        if not quiet and time.monotonic() - self.mic_off_at > MIC_OFF_SAME_PRESS:
            self.sounds.play('latch_off')
        self._fallback_notice(LATCH_OFF_TITLE, hint)

    def _latch_phase(self, value):
        """After a state change: a pen that records now has no latch left on; once the recording
        a refused latch happened in has ended, its LED still blinking is pointed out once."""
        phase = value.get('phase')
        if phase in ('starting', 'recording'):
            owner = value.get('owner')
            if not isinstance(owner, dict):
                current = getattr(self.controller, 'owner', None)
                owner = {'model': current.get('model'), 'receiver': current.get('id')} if isinstance(current, dict) else None
            if owner and owner.get('model') == 'baseus':
                rid = self.instances.follow(_rid(owner.get('receiver', owner.get('id'))))
                self._follow(self.latches)
                if rid in self.latches:
                    self.latches.pop(rid, None)
                    if self.instances.set_latched(rid, False):
                        self._emit_instances()
        elif phase == 'idle' and self.latch_reminder:
            self.latch_reminder = False
            if self.latches:
                labels = list(dict.fromkeys(self.latches.values()))
                title, hint = LATCH_REMINDER
                self.emit('latch', {'kind': 'reminder', 'title': title, 'hint': hint, 'pen_label': '、'.join(labels)})
                self._fallback_notice(title, hint)

    def _follow(self, table):
        """What `table` (by receiver id) keeps of a pen that went by its model's stand-in moves to
        the receiver it turned out to be."""
        for old in list(table):
            now = self.instances.follow(old)
            if now != old:
                kept = table.pop(old, None)
                if kept is not None:
                    table.setdefault(now, kept)

    def _forget_latches(self):
        """Receivers unplugged: their latch is nothing to point out any more."""
        self._follow(self.latches)
        for rid in list(self.latches):
            gone = (not self.instances.present_count('baseus')) if rid is None else not self.instances.is_present(rid)
            if gone:
                self.latches.pop(rid, None)
        if not self.latches:
            self.latch_reminder = False

    def _slow_channel(self, value):
        """OpenLess recordings with no live text and a slow answer, twice in a row: one notice per
        run saying what was seen and where to change it (the cause is not known here). Only for an
        OpenLess known to forward live text (openless-live-text.json 'supported'): before #1147 it
        sends none on any channel. Live text is its non-final partials (live_partials): it sends
        its final words on every channel. The answer is timed from the cut - the tail is DotVoice's
        own wait - while the notice says stop -> text, as the voice page does."""
        if self.engine_kind != 'openless':
            self.slow_runs = []  # another engine in between: the next OpenLess run starts afresh
            return None
        if self.slow_hinted:
            return None
        if value.get('outcome') != 'completed':
            self.slow_runs = []  # failed / cancelled / silent in between: "twice in a row" no more
            return None
        if not (self.upstream and self.upstream.state.get('status') == 'supported'):
            return None  # "no live text" would tell nothing apart
        latency = value.get('latency') if isinstance(value.get('latency'), dict) else {}
        took, tail = latency.get('stop_to_text_ms'), latency.get('tail_ms')
        audio, speech = value.get('audio_seconds'), value.get('speech_seconds')

        def number(x):
            return isinstance(x, (int, float)) and not isinstance(x, bool)
        if not all(number(x) for x in (took, audio, speech)):
            self.slow_runs = []  # not measured: no evidence either way, the run is broken
            return None
        answer = took - (tail if number(tail) else 0)
        if not (speech >= SLOW_SPEECH and self.live_partials == 0 and answer > SLOW_BASE_MS + SLOW_PER_SECOND_MS * audio):
            self.slow_runs = []
            return None
        self.slow_runs.append(took)
        if len(self.slow_runs) < 2:
            return None
        self.slow_hinted = True
        first, second = self.slow_runs[-2:]
        return SLOW_CHANNEL_NOTICE.format(first=first / 1000, second=second / 1000)

    # -- HID ------------------------------------------------------------------
    def on_hid(self, event):
        kind = event.get('kind')
        if kind == 0:
            mouse = event.get('mouse') or {}
            if mouse.get('dx') or mouse.get('dy'):
                self.airmouse.activity()
                self._pen_active()
            if self.probe and mouse.get('buttons'):
                self.emit('probe', {'interface': 'mouse', 'buttons': mouse['buttons']})
            return
        if kind == 1:
            key = event.get('keyboard')
            if key:
                self._pen_active()
                # First: the keyboard hook may be waiting for exactly this report.
                self.guard.raw_key(key['vk'], key['down'], pen=True)
                self._log_key('keyboard', 'VK%02X' % key['vk'], key['down'])
                self.keymap.keyboard('baseus', key['vk'], key['down'])
                if self.probe:
                    self.emit('probe', {'interface': 'keyboard', 'vk': key['vk'], 'down': key['down']})
            return
        path = event.get('path', '')
        receiver, appeared = None, False
        if kind == 2 and 'MI_03' in path.upper():
            receiver, appeared = self.instances.observe(path)
        # Before the key: a pen seen for the first time is listed before its first action.
        self._battery_report(event, receiver, appeared)
        self._vendor_key(event, kind, path)

    def _battery_report(self, event, receiver, appeared):
        percent = baseus_battery(event)
        if percent is not None:
            if self.instances.battery(receiver, percent):
                appeared = True
            # Its ledger follows one pen at a time: the lowest-numbered receiver present (with a
            # single receiver that is always it); a charge cycle stays with the pen it began with.
            if receiver is not None and receiver == self.instances.primary('baseus'):
                with self.lock:
                    ledger = self.ledgers['baseus']
                    try:
                        ledger.battery(percent, told_apart(receiver))
                    except OSError:
                        ledger.warning = '电量已读取，但本机记录写入失败。'
                    ring = ledger.battery_view()[0]
                # The smoothed figure can move with a report the list has already (a low reading
                # is 15 minutes old now): the pages hear of it, or they would differ from the ring.
                if ring and ring['percent'] != self.ring:
                    self.ring, appeared = ring['percent'], True
            self._battery_alert(percent, receiver)
        if appeared:
            self._emit_instances()

    def _vendor_key(self, event, kind, path):
        code = report_code(event)
        if code is None:
            if self.probe and kind == 2:
                interface = 'vendor-raw' if 'MI_03' in path.upper() else 'consumer'
                self.emit('probe', {'interface': interface, 'hex': event.get('hex', '')[:32]})
            return
        if code:
            self.guard.pen_activity(code)  # first: the hook may be waiting for this code (④'s B)
            self._pen_active()
        last = self.last_codes.get(path)
        if code == 0:
            if last is not None:
                self._log_key('vendor', '00')
            if last == DRAG_KEY:
                self.airmouse.end_drag()
            self.airmouse.wheel_release()  # a held volume key (78 / 79) was let go
            self.last_codes.pop(path, None)
            # A hold key being recorded may have no release code: its neutral report is it.
            if not self.keymap.neutral('baseus') and last is not None:
                hold = self.keymap.neutral_release('baseus', last)
                if hold:
                    self._hold_key(*hold)
        elif code != last:
            if len(self.last_codes) > 64:
                self.last_codes.clear()
            self.last_codes[path] = code
            self._log_key('vendor', format(code, '02X'))
            if self.probe:
                self.emit('probe', {'interface': 'vendor', 'code': format(code, '02X')})
            # Any new code ends a held wheel key (⑤'s 73, another key); a wheel code below
            # starts its own press again.
            self.airmouse.wheel_release()
            # A guided recording takes the code instead (⑤'s own codes keep working while a
            # wheel key is recorded: "按住 ⑤ + 音量 +" may be pressed just so).
            learning = self.keymap.learns('baseus', code)
            if code in (0x72, 0x73):
                self.last_air_edge = time.monotonic()
            if code == AIR_TAP and not learning:
                # A tap means ⑤ is not held: a lost 73 must not keep the volume keys scrolling,
                # nor (present mode) the pointer tool up.
                self.airmouse.tapped()
                if self.pointer_down:
                    self._pointer(False)
                now = time.monotonic()
                second = now - self.last_air_double <= AIR_DOUBLE_WINDOW
                self.last_air_double = float('-inf') if second else now
                if self.app_mode == 'present':
                    if second:  # single tap: nothing; double tap: the next pointer tool
                        self._submit(self._cycle_tool)
                else:
                    # Input / notes: a left click at once (no wait for a second tap); the
                    # second tap of a double-tap clicks again, so Windows sees a double-click.
                    self.airmouse.tap(second)
                return
            if code == DRAG_KEY and not learning:
                # ③ long press: a grab in input / notes modes; present mode keeps the pen's
                # own Shift+F5 (start the slideshow). No recent ⑤ use is needed any more.
                if self.app_mode != 'present' and time.monotonic() - self.last_air_edge > REREPORT:
                    self.airmouse.begin_drag()
                return
            hold = self.keymap.hold_slot('baseus', code)
            if hold and not learning:
                self._hold_key(*hold)
                return
            outcome = self.keymap.vendor('baseus', code)
            if outcome in WHEEL_ROLES:
                # ⑤ held + volume + / − (78 / 79): scroll, or zoom the magnifier, and keep going
                # while the key is held. Without ⑤ nothing happens (the key's own function).
                self.airmouse.wheel_press(WHEEL_ROLES[outcome])
                return
            if outcome == 'right_click':
                # ④ long press (6D): a right click in input / notes modes. Present mode keeps
                # the pen's own key, B = black screen (the shortcut guard lets it through).
                if self.app_mode != 'present':
                    self.airmouse.right_click()
                return
            if outcome in ACTION_SLOTS:
                # ⑦'s quick note records from this Baseus pen whatever device is preferred.
                receiver = self._route_of(event)
                self._submit(self._run_slot, outcome, code, receiver, 'baseus', self._busy_elsewhere('baseus', receiver))
                return
            if outcome in ('ignored', 'learning'):
                return
            if code == LASER_KEY and self.app_mode == 'present':
                self._toggle_laser()
                return
        self.controller.on_hid(event)

    def _queue_device_key(self, device, code, down, epoch=None):
        """PV60 HID thread (controller._pv60_key): hand the key off at once. The key log, the key
        probe, learning (which saves bindings.json) and actions run on the key-action thread.
        `epoch`: the PV60 connection it came from - an action never reaches a later one."""
        self._pen_active()
        busy = bool(down) and self._busy_elsewhere(device, None, epoch)
        self._submit(self._device_key, device, code, down, time.monotonic(), busy, epoch)

    def _busy_elsewhere(self, model, receiver=None, epoch=None):
        """At the press, on its HID thread: another pen's recording is reserved, starting, running
        or being recognised (decided by the controller under its lock). A quick note pressed then
        is refused when its action runs - never started later, once that recording has ended (the
        key-action thread may still be busy). False when free; else what was going on at the press
        ({'reason', 'owner'}), for the refusal."""
        control = self.controller
        check = getattr(control, 'busy_elsewhere', None)
        try:
            if check is not None:
                busy = check(model, receiver, epoch)
            elif getattr(control, 'phase', None) not in ('starting', 'recording', 'processing'):
                busy = False
            else:
                owns = getattr(control, 'is_owner', None)
                busy = owns is not None and not owns(model, receiver)
            if not busy:
                return False
            context = self._busy_context()
            if isinstance(busy, str):
                context['reason'] = busy  # decided under the controller's lock, at the press
            return context
        except Exception:
            return False  # undecided here: the action decides as before

    def _busy_context(self):
        """Why a press is refused while another recording holds the voice, and whose it is."""
        control = self.controller
        phase = getattr(control, 'phase', None)
        owner = getattr(control, 'owner', None)
        owner = owner if isinstance(owner, dict) else None
        if phase == 'processing':
            reason = 'processing'
        elif phase == 'recording' and owner is not None and owner.get('stop') is not None:
            reason = 'tail'  # its stop was pressed: the last words are being collected
        elif phase == 'starting' or (phase != 'recording' and owner is not None):
            reason = 'starting'  # reserved (a PV60 press) or the engine is starting
        else:
            reason = 'other_pen'
        return {'reason': reason,
                'owner': {'model': owner.get('model'), 'receiver': owner.get('id')} if owner else None}

    def _device_key(self, device, code, down, at=None, busy=False, epoch=None):
        name = PV60_KEYS.get(code, '') if device == 'pv60' else ''
        self._log_key(device, format(code, '02X'), down, at, name)
        if self.probe:
            probe = {'interface': device, 'code': format(code, '02X'), 'down': down}
            if name:
                probe['label'] = name  # 0D: the voice key's long press, the firmware air mouse
            self.emit('probe', probe)
        outcome = self.keymap.pv60(code, down) if device == 'pv60' else None
        if outcome in ACTION_SLOTS:
            if epoch is not None and epoch != getattr(self.controller, 'pv60_epoch', epoch):
                return  # from a connection that has ended since: it never acts on the new one (cancel too)
            # The receiver is the controller's one PV60 (a second one is refused); `epoch` its connection.
            self._run_slot(outcome, None, None, device, busy, epoch)

    def _voice_key(self, device, down, at=None):
        """Controller thread: a PV60 voice-key edge, for the key log and the key probe."""
        self._pen_active()
        code, name = format(PV60_VOICE_KEY, '02X'), PV60_KEYS[PV60_VOICE_KEY]
        self._log_key(device, code, down, at, name)
        if self.probe:
            self.emit('probe', {'interface': device, 'code': code, 'down': down, 'label': name})

    def _pv60_native(self, event):
        """Key probe only (RawMonitor, read-only; Windows delivers the input as usual): the PV60
        receiver's own keyboard, mouse-button / wheel and media-key input. Codes and times only."""
        if not self.probe:
            return
        kind = event.get('kind')
        if kind == 1:
            vk, down = event.get('vk', 0), bool(event.get('down'))
            self._log_key('pv60-kbd', 'VK%02X' % vk, down)
            self.emit('probe', {'interface': 'pv60-kbd', 'vk': vk, 'down': down})
        elif kind == 0:
            buttons, wheel = event.get('buttons', 0), event.get('wheel')
            self._log_key('pv60-mouse', 'W%+d' % wheel if wheel is not None else 'B%04X' % buttons)
            probe = {'interface': 'pv60-mouse', 'buttons': buttons}
            if wheel is not None:
                probe['wheel'] = wheel
            self.emit('probe', probe)
        elif kind == 2:
            data = str(event.get('hex', ''))
            self._log_key('pv60-cc', data[:16])
            self.emit('probe', {'interface': 'pv60-cc', 'hex': data[:32]})

    def _submit(self, function, *args):
        try:
            future = self.actions.submit(function, *args)
        except RuntimeError:
            return  # executor already shut down
        future.add_done_callback(self._action_done)

    def _action_done(self, future):
        """A key action that raised would otherwise vanish inside the executor."""
        if future.cancelled():
            return
        error = future.exception()
        if error is not None:
            self.log_ui_error('key-action', repr(error))

    def _run_slot(self, slot, code=None, receiver=None, model='baseus', busy=False, epoch=None):
        """`busy`: another pen was recording at the press (_busy_elsewhere); `epoch`: a PV60 key's
        connection."""
        if slot == 'toggle_mode':
            self.toggle_mode('key')
        elif slot == 'quick_note':
            self._quick_note(code, receiver, model, busy, epoch)
        elif slot == 'arm_toggle':
            if self.controller.want_armed:
                self.action('disarm')
            else:
                # Exclusive mode may wait up to 15 s for Tidepool to pause; never hold up
                # the key thread (mode switches, notes) for that.
                threading.Thread(target=self._key_arm, name='key-arm', daemon=True).start()
        elif slot == 'cancel':
            self.action('cancel')

    def _key_arm(self, remember=True, epoch=None):
        """remember=False: not the user's own arm (an engine swap, restoring the last state).
        epoch: the arm epoch it was decided at - a 暂停 / 取消 since then cancels it, quietly."""
        answer = self.action('arm') if remember else self._action('arm', epoch=epoch)
        if answer.get('error') and not answer.get('superseded') and not self.closed.is_set():
            self.emit('notice', answer['error'])

    def _restore_arm(self):
        """Core.start: the voice was on when DotVoice last stopped (logon, reboot, update), so it
        comes back on the way the arm key does it. The controller keeps retrying while the
        receiver or the engine is not there yet; an exclusive arm that cannot pause Tidepool never
        reaches it, and is tried again here. 暂停 / 取消 pressed meanwhile ends it, and so does giving
        Tidepool the voice (恢复收音)."""
        epoch = self.arm_epoch
        self.restore_quiet_until = time.monotonic() + RESTORE_QUIET
        if not self._coexist():
            # Exclusive: the arm pauses Tidepool first, which needs its first status.
            self.tidepool_polled.wait(20)
        for turn, pause in enumerate(RESTORE_RETRY + (None,)):
            if self.closed.is_set():
                return
            answer = self._action('arm', epoch=epoch)
            if not answer.get('error') or answer.get('superseded') or self.closed.is_set():
                return
            if pause is None:
                self.emit('notice', f"{answer['error']}；笔的语音输入仍是暂停，请点「启用语音」重试")
                return
            if turn == 0:
                self.emit('notice', f"{answer['error']}；会自动重试启用笔的语音输入")
            self.closed.wait(pause)

    def _remember_armed(self, armed):
        """The user's own 启用 / 暂停 (UI, tray, keys, hotkey, wizard), kept in prefs voice.armed
        for general.restore_armed. Errors, unplugging and engine swaps never come here."""
        try:
            if self.smoke or self.prefs.get('voice', 'armed') == armed:
                return
            self.prefs.update({'voice': {'armed': armed}}, persist=False)
        except (KeyError, TypeError, ValueError):  # like _coexist: never fails the arm itself
            return
        self._save_prefs()
        self._emit_prefs()

    def _emit_prefs(self):
        """The settings as they are now, for the pages. Changes come from several threads: read and
        sent in one piece, the last one sent is never an older state."""
        with self.prefs_emit_lock:
            self.emit('prefs', self.prefs.snapshot())

    def _quick_note(self, code=None, receiver=None, model='baseus', busy=False, epoch=None):
        """⑦ short press: 7a turns the pen microphone on (start a note in any mode),
        7b turns it off (end it). Other learned keys toggle (a PV60 key: `model` 'pv60').
        `receiver` is the pen that pressed: its own microphone records, another pen's 7b is
        ignored. `busy`: another pen was recording at the press - refused, whatever runs now
        (_busy_elsewhere: why, and whose recording it was). Refusals reach the capsule (_refusal)."""
        control = self.controller
        pen = {'model': model, 'receiver': _rid(receiver)}
        key = '⑦' if model == 'baseus' else '这个键'
        if busy and code != 0x7b:
            context = busy if isinstance(busy, dict) else self._busy_context()
            self._refusal({**context, 'pen': pen, 'key': key, 'latched': code == 0x7a})
            if code == 0x7a and hasattr(control, 'latch_unused'):
                control.latch_unused(receiver)  # its microphone latch is on, no session: no hint later
            return
        if code == 0x7a:
            action = 'latch_note'  # 7a latches the pen microphone on (remembered if refused)
        elif code == 0x7b:
            # Same firmware latch as ⑥: decided on the controller thread, after any 7a still
            # queued or running there (like ⑥'s 75), so a note that starts late is still ended.
            # Idle then means the 7a was lost: never record, the microphone is off; no hint after
            # a 7a that was refused (it said why) or was the wizard's key test.
            control.command('stop_note', receiver=receiver, model=model, epoch=epoch)
            control.command('quick_off', receiver=receiver, model=model, epoch=epoch)
            return
        else:
            quick = control.session_source == 'quick' and control.phase in ('starting', 'recording')
            action = 'stop_note' if quick else 'start_note'
        if action in ('start_note', 'latch_note') and control.phase not in ('idle',):
            refused, context = True, None
            if control.phase == 'disconnected':
                # Paused by the user, or switched on and still connecting.
                context = {'reason': 'reconnecting' if getattr(control, 'want_armed', False) else 'paused'}
            elif control.phase == 'error':
                context = {'reason': 'reconnecting'}  # reconnecting by itself
            elif control.phase in ('starting', 'recording'):
                owns = getattr(control, 'is_owner', None)
                if owns is not None:
                    refused = not owns(model, receiver, epoch)  # strict: model, receiver, PV60 connection
                else:
                    current = getattr(control, 'session_receiver', None)
                    refused = receiver is not None and current is not None and current.get('id') != receiver.get('id')
                if refused:
                    context = self._busy_context()  # another pen is recording
            elif control.phase == 'processing':
                context = self._busy_context()  # the last one is still being recognised
            else:
                refused = False
            if refused:
                self._refusal({**context, 'pen': pen, 'key': key, 'latched': action == 'latch_note'})
                if action == 'latch_note' and hasattr(control, 'latch_unused'):
                    control.latch_unused(receiver)
            return
        control.command(action, receiver=receiver, model=model, epoch=epoch)

    def _log_key(self, interface, value, down=None, at=None, note=''):
        """`at`: the monotonic time of the edge when it is logged later (PV60 keys are handed off
        from their HID thread); `note`: a key's name ('语音键长按（飞鼠）')."""
        when = time.monotonic() if at is None else at
        self.key_log.append((round(when - self.key_log_start, 3), self.app_mode, interface, value, down, note))
        self.key_log_dirty = True

    def _flush_key_log(self):
        if not self.key_log_dirty or self.smoke:
            return
        self.key_log_dirty = False
        lines = ['%9.3f %-7s %-8s %-6s %s' % (t, mode, iface, value, '' if down is None else ('down' if down else 'up'))
                 + ('  ' + note if note else '')
                 for t, mode, iface, value, down, note in list(self.key_log)]
        try:
            (self.runtime / 'key-log.txt').write_text(
                '# 最近的按键边沿（只有键码与时间，用于排查 ⑤ 双击等问题）\n' + '\n'.join(lines) + '\n', encoding='utf-8')
        except OSError:
            pass

    def _battery_alert(self, percent, receiver=None):
        """Low-battery cue once per level and per pen (two pens never re-arm each other)."""
        self._follow(self.battery_alerted)
        alerted = self.battery_alerted.setdefault(receiver, set())
        if percent >= 50:
            alerted.clear()
            return
        for level in (10, 20):
            if percent <= level:
                if level not in alerted:
                    alerted.update(l for l in (10, 20) if l >= level)
                    alert = {'percent': percent, 'level': level}
                    if receiver is not None:
                        alert.update(instance=receiver, label=self.instances.label(receiver))
                    self.emit('battery_alert', alert)
                    self.sounds.play('battery_low')
                return

    def _devices_changed(self, found):
        options = available_profiles(found)
        with self.lock:
            had_pen = any(d['id'] == 'baseus' and d['present'] for d in self.device_options)
            had_any = any(d['present'] for d in self.device_options)
            changed = options != self.device_options
            shown = self.selected
            self.device_options = options
            shown = self.selected != shown  # 自动: the pages now describe the other model
        self._forget_gone(found)
        if had_pen and not any(d['id'] == 'baseus' and d['present'] for d in options):
            self._release_pen()
        if self.instances.update_present(found):
            self._forget_latches()
            self._emit_instances()
            self._reroute()
        self._sync_receivers(options)
        if not had_any and any(d['present'] for d in options):
            self._pen_active()   # plugged in: the keep-awake stream starts now, before the first press
        if changed:
            self._emit_devices()
            if shown:
                self.emit('usage', self.usage_view())  # with its own numbers
            self._apply_airmouse()

    def _sync_receivers(self, options):
        """Tell the controller which pens are plugged in: both stand by while the voice is on."""
        hook = getattr(self.controller, 'receivers', None)
        if hook is None:
            return
        present = {d['id'] for d in options if d['present']}
        pv60 = None
        if 'pv60' in present:
            rid = self.instances.first_present('pv60')
            pv60 = self.instances.target(rid) if rid else {'id': None, 'parent': None}
        hook('baseus' in present, pv60)

    def _devices_view(self):
        """The model list for the pages, with the PV60's standby (controller.pv60_view)."""
        status = self.pv60_status
        return [{**d, 'standby': dict(status)} if d['id'] == 'pv60' and status else dict(d)
                for d in self.device_options]

    def _emit_devices(self):
        with self.lock:
            value = {'devices': self._devices_view(), 'selected': self.selected, 'mode': self.mode,
                     'preference': self.preference}
        self.emit('devices', value)

    def _forget_gone(self, found):
        """A receiver unplugged mid-press never sends its neutral report: forget its last
        code (here and in the controller), or the same key on the same port would be
        taken for a repeat and ignored on the first press after re-plugging."""
        present = {str(d.get('path', '')).upper() for d in found or ()}
        for path in list(self.last_codes):
            if path.upper() not in present:
                self.last_codes.pop(path, None)
        forget = getattr(self.controller, 'forget_paths', None)
        if forget:
            forget(present)

    def _release_pen(self):
        """The last receiver went away mid-gesture: nothing it held may stay held
        (laser on screen, air-mouse button down, annotation pen down)."""
        self.airmouse.forget()
        self.airmouse.release_all()
        self._pointer(False)
        self._toggle_laser(False)
        if self.annotate_at is not None:
            self.annotate_at = None
            self.emit('annotate', {'action': 'draw', 'down': False})

    def _hold_key(self, slot, down):
        """Air-mouse key, Ctrl (multi-select) and annotation: press/release keys."""
        now = time.monotonic()
        if slot == 'airmouse_activity':
            if down:
                self.airmouse.press()
                if self.app_mode == 'present':
                    # Tool switching is the firmware's double-tap (71 pairs), never two holds.
                    self._pointer(True)
            else:
                self.airmouse.release()
                self._pointer(False)
        elif slot == 'airmouse_ctrl':
            self.airmouse.set_ctrl(down and self.app_mode != 'present')
            if self.app_mode == 'present':
                self._hold_key('annotate', down)
        elif slot == 'annotate' and self.app_mode == 'present':
            if down:
                self.annotate_at = now
                self.emit('annotate', {'action': 'draw', 'down': True})
            else:
                started, self.annotate_at = self.annotate_at, None
                quick = started is not None and now - started < .35
                # A short press undoes the last stroke; a long press drew one.
                self.emit('annotate', {'action': 'undo' if quick else 'draw', 'down': False})

    def _pointer(self, active):
        active = active and self.tool != 'mouse'  # the plain air mouse needs no overlay
        if active != self.pointer_down:
            self.pointer_down = active
            self.emit('pointer', {'tool': self.tool, 'active': active, 'hide_cursor': self._hide_cursor(),
                                  'zoom': self._zoom()})

    def _zoom(self):
        return int(self.prefs.get('present', 'zoom') or 200)

    def _magnifier_wheel(self, role):
        """HID, repeat-timer or hook thread: while the magnifier is held, the volume keys zoom
        instead of scrolling. Hands off at once (never emits from those threads)."""
        if not (self.pointer_down and self.tool == 'magnifier'):
            return False
        self._submit(self._step_zoom, 1 if role == 'wheel_up' else -1)
        return True

    def _step_zoom(self, step):
        current = self._zoom()
        if step > 0:
            zoom = next((z for z in ZOOMS if z > current), ZOOMS[-1])
        else:
            zoom = next((z for z in reversed(ZOOMS) if z < current), ZOOMS[0])
        if zoom == current:
            return
        try:
            self.prefs.update({'present': {'zoom': zoom}}, persist=False)
        except ValueError:
            return
        self.emit('magnifier', {'zoom': zoom})
        self._emit_prefs()
        self._save_prefs()

    def _toggle_laser(self, on=None):
        """② toggles a latched laser dot in present mode, independent of the ⑤ tool."""
        on = (not self.laser_on) if on is None else on
        if on != self.laser_on:
            self.laser_on = on
            self.emit('pointer', {'tool': 'laser', 'active': on, 'latched': True, 'hide_cursor': self._hide_cursor()})

    def _keep_awake_wanted(self, now=None):
        """Whether the keep-awake stream should play now: switched on in settings and, on battery,
        while the pens are in use - a recording (its tail too), pen activity or an arm in the last
        KEEP_AWAKE_IDLE - and to the end of a cue playing on it (never started for a cue alone: it
        could not wake the device in time). On mains power: always while a pen is plugged in.

        Without a pen nothing plays a start cue, and there is nothing to keep the speaker awake for:
        up to 0.14.13 the endless silent buffer ran all day anyway, waking this process and the
        Windows audio engine a hundred times a second and keeping the sound device powered."""
        if not self._keep_awake_setting():
            return False
        now = time.monotonic() if now is None else now
        if self.state.get('phase') in BUSY:
            return True
        if (any(d['present'] for d in self.device_options)
                and (not self._on_battery(now) or now - self.pen_active_at < KEEP_AWAKE_IDLE)):
            return True
        return self.keep_awake.wanted and now - self.sounds.last_played < KEEP_AWAKE_CUE

    def _on_battery(self, now):
        checked, battery = self.power_state
        if now - checked >= POWER_CHECK:
            try:
                battery = bool(self.power())
            except Exception:
                battery = False  # unknown: behave as on mains power
            self.power_state = (now, battery)
        return battery

    def _keep_awake_setting(self):
        settings = self.prefs.get('sounds')
        return bool(settings.get('enabled', True) and settings.get('keep_awake', True))

    def _keep_awake_managed(self):
        return not (self.smoke or self.closed.is_set() or sound_player_is_fake(self.sounds))

    def _apply_keep_awake(self):
        """Start or stop the stream as _keep_awake_wanted says now (start, settings, the ticker, a
        pen waking it): one decision at a time, each made afresh under the lock, so a ticker's stale
        "idle" never stops a stream a pen press has just asked for."""
        with self.keep_awake_lock:
            if not self._keep_awake_managed():
                return
            if not self._keep_awake_wanted():
                self.keep_awake.stop()
                # Stopped for idleness alone (on battery): the next pen activity starts it again.
                self.keep_awake_idle = self._keep_awake_setting()
                if not (self.keep_awake_idle and self._keep_awake_wanted()):
                    return
                # A press came while it stopped: that press saw it running and woke nothing.
            # Not idle before the open, which can take a while on a sleeping (Bluetooth) device:
            # pen reports meanwhile start no other thread (_pen_active).
            self.keep_awake_idle = False
            self.keep_awake.start()

    def _wake_keep_awake(self):
        """The 'keep-awake' thread a pen report starts (_pen_active): one at a time."""
        try:
            self._apply_keep_awake()
        finally:
            self.keep_awake_waking = False

    def _tick_keep_awake(self, due):
        """Every second: on battery the stream stops after the pens have been idle a while; one that
        plays is fed and follows the default output device. None to play on: _tick_audio in a minute."""
        if not self._keep_awake_managed():
            return
        if self._keep_awake_wanted() != self.keep_awake.wanted:
            self._apply_keep_awake()
        elif not self.keep_awake.feed():
            due['audio'] = min(due['audio'], time.monotonic() + 60)

    def _pen_active(self):
        """Any pen key or movement, an arm (HID / key threads; cheap): a keep-awake stream stopped
        on battery for idleness starts again at once, off this thread."""
        self.pen_active_at = time.monotonic()
        if getattr(self, 'keep_awake_idle', False) and not self.keep_awake_waking:
            self.keep_awake_waking = True
            threading.Thread(target=self._wake_keep_awake, name='keep-awake', daemon=True).start()

    def _check_upstream(self):
        reminder = self.upstream.check()
        if reminder:
            self.upstream.state['reminder'] = reminder
            self.upstream._save()
            self.emit('reminder', reminder)

    def open_url(self, url=''):
        """Open a GitHub page (the reminder's link) or a key-help page in the default browser."""
        if (not isinstance(url, str) or not (url.startswith('https://github.com/') or url in HELP_URLS)
                or self.smoke):
            return {'error': '只能打开 GitHub 或获取密钥的帮助页面'}
        try:
            if self.uipi.own().get('elevated'):
                # Running as administrator: explorer.exe hands the link to the normal desktop
                # shell, so the browser (and the update it downloads) never starts elevated.
                folder = windows_directory()
                if folder is None:
                    return {'error': '无法打开链接：找不到 Windows 目录'}
                subprocess.Popen([str(folder / 'explorer.exe'), url], creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.startfile(url)
        except OSError as error:
            return {'error': f'无法打开链接：{error}'}
        return {'ok': True}

    def dismiss_reminder(self):
        if self.upstream and self.upstream.state.pop('reminder', None):
            self.upstream._save()
        return {'ok': True}

    def check_updates(self, force=True):
        if self.app_updates is None:
            return {'update': None}
        value = self.app_updates.check(force=bool(force))
        if not self.closed.is_set():
            self.emit('app_update', value)
        return {'update': value}

    def dismiss_update(self, version=None):
        value = self.app_updates.dismiss(version) if self.app_updates else None
        self.emit('app_update', value)
        return {'update': value}

    def _hide_cursor(self):
        return bool(self.prefs.get('present', 'hide_cursor'))

    def _remember_tool(self):
        try:
            self.prefs.update({'present': {'tool': self.tool}}, persist=False)
        except ValueError:
            pass

    def _save_prefs(self):
        try:
            self.prefs.save()
        except OSError:
            pass

    def _cycle_tool(self):
        self._pointer(False)
        self.tool = TOOLS[(TOOLS.index(self.tool) + 1) % len(TOOLS)]
        self._remember_tool()
        self.emit('tool', {'tool': self.tool})
        self.sounds.play('tool')
        self._save_prefs()  # the disk write comes after the feedback

    def preview_tool(self, tool):
        """Show a pointer tool at the cursor for a few seconds, without the pen,
        so the display path can be checked in any mode."""
        if tool not in TOOLS or tool == 'mouse':
            return {'error': '这个工具没有画面可以预览'}

        def off(name):
            self.emit('pointer', {'tool': name, 'active': False, 'preview': True, 'hide_cursor': self._hide_cursor()})

        def finish():
            with self.preview_lock:
                if self.tool_preview is not entry:
                    return  # another preview has taken its place
                self.tool_preview = None
                off(tool)
        timer = threading.Timer(TOOL_PREVIEW, finish)
        timer.daemon = True
        entry = (timer, tool)
        with self.preview_lock:
            previous, self.tool_preview = self.tool_preview, entry
            if previous is not None:
                previous[0].cancel()
                if previous[1] != tool:
                    off(previous[1])  # a lens on screen goes; only its own end would take it away
            self.emit('pointer', {'tool': tool, 'active': True, 'preview': True, 'hide_cursor': self._hide_cursor(),
                                  'zoom': self._zoom()})
        timer.start()
        return {'tool': tool, 'seconds': TOOL_PREVIEW}

    def set_tool(self, tool):
        if tool not in TOOLS:
            return {'error': '未知的指针工具'}
        self._pointer(False)
        self.tool = tool
        self._remember_tool()
        self.emit('tool', {'tool': tool})
        self._save_prefs()
        return {'tool': tool}

    def _apply_airmouse(self):
        """One keyboard hook serves the air-mouse remap and the pen shortcut guard; it
        runs while either needs it."""
        if self.smoke or self.closed.is_set():
            return
        with self.apply_lock:
            settings = self.prefs.get('airmouse')
            # Any plugged-in Baseus receiver: it stands by (and types its shortcuts) whatever
            # device is preferred.
            pen = any(d['id'] == 'baseus' and d['present'] for d in self.device_options)
            # The pen as a mouse: ⑤ clicks, ③ grabs, ④ right-clicks (input / notes modes) and
            # the volume keys scroll while ⑤ is held (every mode); PowerPoint / WPS slideshows
            # keep the pen's own keys (skip_slideshow). The page keys are never remapped.
            remap = bool(settings['enabled'] and pen)
            guard = bool(pen and self.prefs.get('pen', 'guard_shortcuts'))
            was_remapping = self.airmouse.remap_enabled
            self.airmouse.remap_enabled = remap
            self.guard.enabled = guard
            self.airmouse.refresh()
            if was_remapping and not remap:
                self.airmouse.release_all()  # no button or drag lock outlives the remap
            try:
                if remap or guard:
                    self.airmouse.start()
                else:
                    self.airmouse.stop()
            except RuntimeError as error:
                self.emit('notice', str(error))
                remap = guard = False
                self.guard.enabled = self.airmouse.remap_enabled = False
            try:
                # Other keyboards' modifiers tell the guard (and typed_by_pen's ③ F5 check) a real
                # Shift/Ctrl apart from the pen's.
                self.monitor.on_foreign_key = ((lambda vk, down: self.guard.raw_key(vk, down, pen=False))
                                               if (remap or guard) else None)
            except AttributeError:
                pass
            try:
                # Zero-cost activity via a vendor code when known; otherwise mouse raw input.
                self.monitor.set_mouse(remap and not self.keymap.activity_codes('baseus'))
            except AttributeError:
                pass

    # -- mode -------------------------------------------------------------------
    def set_mode(self, value, category=None, source='ui'):
        """input / notes / present. Present keeps every key native and uses the
        input destination for voice, so speaking still types at the cursor."""
        if value not in MODES:
            return {'error': '不支持的模式'}
        if self.smoke:
            return {'error': '界面自检不切换真实录音去向。'}
        destination = 'notes' if value == 'notes' else 'input'
        with self.mode_lock:
            pending = None
            control = self.controller
            if destination == control.destination:
                pass  # input <-> present (or back from a deferred switch): nothing to change
            elif control.phase in BUSY:
                pending = value  # applied when this recording ends
            else:
                try:
                    control.set_destination(destination)
                except (ValueError, RuntimeError, TimeoutError, queue.Full):
                    pending = value
            self.pending_mode = (pending, None) if pending else None
            if not pending:
                self.app_mode = value
                self.airmouse.set_buttons(value != 'present')  # present mode: a grab is put down
                self.airmouse.guard.letters = value != 'present'  # ④'s B: black screen there
            try:
                self.prefs.update({'mode': value}, persist=False)
            except ValueError:
                pass
            payload = {'value': self.app_mode, 'pending': pending, 'source': source,
                       'armed': control.want_armed, 'tool': self.tool}
            # Feedback first (the key -> chime path); the disk write and overlays follow.
            self.emit('mode', payload)
            if source != 'pending':
                self.sounds.play('mode_' + value)
            self._save_prefs()
        if self.app_mode != 'present':
            self._pointer(False)
            self._toggle_laser(False)
            self.emit('annotate', {'action': 'clear', 'down': False})
        return payload

    def toggle_mode(self, source='ui'):
        current = self.pending_mode[0] if self.pending_mode else self.app_mode
        return self.set_mode(MODES[(MODES.index(current) + 1) % len(MODES)], source=source)

    def _apply_pending(self):
        if self.pending_mode and self.controller.phase not in BUSY:
            value, _ = self.pending_mode
            self.set_mode(value, source='pending')

    def destination(self, value, category='idea'):
        return self.set_mode(value, category)

    def note_record(self, category='idea'):
        choice = self.set_mode('notes', category)
        if choice.get('error'):
            return choice
        if self.controller.phase != 'idle':
            answer = self.action('arm')
            if answer.get('error'):
                return answer
        # The pen button opens the hardware microphone; recording starts there.
        return {'ok': True, 'awaiting_pen': True}

    # -- queries and settings --------------------------------------------------
    def usage_view(self):
        """The shown pen's ledger, with both pens' newest recordings (the voice page's times)."""
        ledger = self.ledger
        data = ledger.snapshot()
        data['recent_sessions'] = self._recent_sessions()
        data['battery'], data['battery_samples'] = ledger.battery_view()
        data['reduced_motion'] = self.prefs.get('appearance', 'reduced_motion')
        # The 续航 page shows these: usage.json and instances.json (device names) recovery or
        # write failures, which would otherwise only be in the files' own state.
        # Each text is a full sentence (ends with 。), joined like the key bindings' notices.
        data['warning'] = ' '.join(w for w in (data.get('warning'), self.instances.warning) if w)
        return data

    def snapshot(self):
        with self.lock:
            return {'version': VERSION, 'state': dict(self.state), 'result': self.result,
                    'usage': self.usage_view(), 'devices': self._devices_view(),
                    'instances': self.pens_view(),
                    'selected': self.selected, 'mode': self.mode, 'preference': self.preference,
                    'tidepool': dict(self.tidepool_state), 'last_key': self.last_key,
                    'destination': self.app_mode,
                    'pending_mode': self.pending_mode[0] if self.pending_mode else None,
                    'prefs': self.prefs.snapshot(), 'tool': self.tool,
                    'reminder': self.upstream.state.get('reminder') if self.upstream else None,
                    'app_update': self.app_updates.snapshot() if self.app_updates else None,
                    'bindings': self.keymap.snapshot(), 'live_text': self.live_text,
                    'live_source': self.live_source,
                    'armed': self.controller.want_armed,
                    'airmouse_active': self.airmouse.running and self.airmouse.remap_enabled,
                    'shortcut_guard': self.airmouse.running and self.guard.enabled,
                    'engine': self.engine_view(),  # which engine and its name; never any key
                    # prefs.json could not be read: defaults (or the saved copy) are in use.
                    'prefs_warning': self.prefs.warning,
                    # Whether DotVoice runs as administrator (兼容管理员权限窗口) and could.
                    'elevation': dict(self.uipi.own()),
                    'smoke': self.smoke}

    def notes(self, page=None):
        """The note list, newest first, always whole notes (the page searches, shows and edits
        them). What does not fit one reply follows in further ones: `next` is the `page` to ask for,
        out of the same listing. {'stale': True}: that listing is gone, start again."""
        if page is not None:
            listing, _, index = str(page).partition(':')
            with self.note_pages_lock:
                replies = self.note_pages.get(listing)
                if replies is None or not index.isdecimal() or int(index) >= len(replies):
                    return {'items': [], 'stale': True}
                reply = replies[int(index)]
                if 'next' not in reply:
                    del self.note_pages[listing]
            return reply
        data = self.notes_store.list()
        # The first reply also carries the whole library's tags and the warning. A long first note
        # then goes to the next reply on its own: until 0.14.12 the two together could be too long to
        # send, and not one note showed.
        extra = len(json.dumps({'tags': data['tags'], 'warning': data['warning']}, ensure_ascii=False,
                               separators=(',', ':')).encode('utf-8')) + 256
        pages, items, used, hidden = [], [], extra, 0
        for note in data['items']:
            size = note_size(note)
            if size > NOTE_MAX:
                hidden += 1
                continue
            if (items and used + size > NOTES_PAGE) or (not pages and used + size > NOTE_MAX):
                pages.append(items)
                items, used = [], 0
            items.append(note)
            used += size
        pages.append(items)
        if hidden:
            data['warning'] = ' '.join(filter(None, (data['warning'],
                                                     f'{hidden} 条笔记过长（接近 1 MB），无法在这里显示，原文件已保留。')))
        listing = uuid.uuid4().hex[:12]
        rest = [{'items': items} for items in pages[1:]]
        for index, reply in enumerate(rest[:-1]):
            reply['next'] = f'{listing}:{index + 1}'
        if not rest:
            return {**data, 'items': pages[0]}
        with self.note_pages_lock:
            self.note_pages[listing] = rest
            while len(self.note_pages) > 3:  # listings nobody finished (a window that reloaded)
                self.note_pages.popitem(last=False)
        return {**data, 'items': pages[0], 'next': f'{listing}:0'}

    def update_note(self, identifier, text):
        try:
            return {'note': self.notes_store.update(identifier, text)}
        except (ValueError, OSError) as error:
            return {'error': str(error) if isinstance(error, ValueError) else '笔记未能保存，原内容仍保留。'}

    def set_note_tags(self, identifier, tags):
        try:
            return {'note': self.notes_store.set_tags(identifier, tags)}
        except (ValueError, OSError) as error:
            return {'error': str(error) if isinstance(error, ValueError) else '标签未能保存。'}

    def delete_note(self, identifier):
        try:
            return self.notes_store.delete(identifier)
        except (ValueError, OSError) as error:
            return {'error': str(error) if isinstance(error, ValueError) else '删除失败，笔记仍保留。'}

    def restore_note(self, identifier):
        try:
            return {'note': self.notes_store.restore(identifier)}
        except (ValueError, OSError) as error:
            return {'error': str(error) if isinstance(error, ValueError) else '恢复失败，请重试。'}

    def prefs_set(self, patch):
        engine = isinstance(patch, dict) and 'engine' in patch
        problem = None
        if engine:
            with self.engine_lock:
                try:
                    candidate = self.prefs.validate(patch)
                except ValueError as error:
                    return {'error': str(error)}
                # The active engine's settings changed: rebuild and swap it first, so a
                # refused switch (a recording is running) leaves the settings untouched.
                answer = self._apply_engine(self.prefs.get('engine'), candidate['engine'])
                if answer is not None:
                    return answer
                data = self.prefs.update(patch, persist=False)
                try:
                    self.prefs.save()
                except OSError:
                    problem = '已应用，但设置未能保存；重启后会恢复原来的设置。'
        else:
            try:
                data = self.prefs.update(patch)
            except ValueError as error:
                return {'error': str(error)}
            except OSError:
                return {'error': '设置未能保存，请检查本机写入权限。'}
        if engine:
            self.emit('engine', self.engine_view())
        if isinstance(patch, dict):
            if 'voice' in patch:
                # Read when the next recording starts; the current one keeps its setting.
                self.controller.whisper_mode = data['voice']['whisper']
            if 'airmouse' in patch or 'pen' in patch:
                self._apply_airmouse()
            if 'sounds' in patch:
                self._apply_keep_awake()
                self.sounds.prepare()
            if 'present' in patch:
                self.emit('magnifier', {'zoom': data['present']['zoom']})  # a lens on screen follows at once
            if 'diagnostics' in patch and not data['diagnostics']['save_audio']:
                self.diagnostics.clear()  # switched off: the debug recordings go now
            if 'devices' in patch and data['devices']['coexist']:
                threading.Thread(target=self._end_exclusive, name='tidepool-restore', daemon=True).start()
        self._emit_prefs()
        return {'error': problem} if problem else data

    # -- speech engines -----------------------------------------------------------------
    def _build_backend(self, engine):
        """The backend for prefs['engine'] (ValueError: a message for the user)."""
        kind = engine['kind']
        if kind == 'openless':
            return self.openless_backend
        if self.engine_factory is not None:
            return self.engine_factory(kind, engine)
        if kind in ('volc', 'dashscope'):
            # Keys (and Doubao's hotwords) are read when a recording starts. Text an
            # administrator window refuses is kept (ElevatedTarget -> result not_typed).
            return create_backend(cloud_settings(engine, hotwords=self.hotwords), secret=self.secrets.load,
                                  inserter=self.uipi.guard_typer(type_text), foreground=_foreground_hwnd,
                                  target=_typing_target, own=_dotvoice_in_front)
        if kind == 'hotkey':
            return hotkey.HotkeyBackend(hotkey_profile(engine['hotkey']),
                                        sender=self._guard_sender(hotkey.send_keys_scan))
        raise ValueError('不支持的语音引擎')

    def _backend_or_placeholder(self, engine):
        try:
            return self._build_backend(engine)
        except (ValueError, RuntimeError, OSError) as error:
            return UnavailableBackend(ENGINE_NAMES.get(engine['kind'], '语音引擎'), str(error))

    def _apply_engine(self, old, new):
        """Rebuild and swap the backend when the active engine (or its settings) changed.
        None when done or nothing to do; {'error'} otherwise (settings stay unchanged)."""
        if engine_signature(old) == engine_signature(new):
            return None
        if self.controller.phase in BUSY:
            return {'error': ENGINE_BUSY}
        try:
            backend = self._build_backend(new)
        except (ValueError, RuntimeError, OSError) as error:
            return {'error': str(error)}
        return self._swap_backend(backend, new['kind'])

    def _swap_backend(self, backend, kind):
        """Only while idle or paused: disarm (waits until the microphone and the old engine
        are released), swap, re-arm if the voice was on."""
        control = self.controller
        epoch = self.arm_epoch  # a 暂停 / 取消 while the swap waits must not be undone by its re-arm
        # Two settings changed in a row: the first swap's re-arm may still be on its way, the voice is on.
        was_armed = bool(control.want_armed) or (self.rearm or (None,))[0] == epoch
        if was_armed:
            try:
                control.disarm_and_wait(timeout=6)
            except RuntimeError as error:
                if backend is not self.openless_backend:
                    try:
                        backend.close()
                    except Exception:
                        pass
                if not self.closed.is_set():
                    # The pause was already asked for: the voice was on, so it comes back on
                    # with the engine it had (the arm waits for that pause if it still ends).
                    # Its state events report whether that worked.
                    self._rearm(epoch)
                    return {'error': f'{error}（语音引擎没有更换，正在恢复原来的语音输入）'}
                return {'error': f'{error}（语音引擎没有更换）'}
        old, control.backend = control.backend, backend
        self.engine_kind = kind
        if old is not backend:
            try:
                old.close()  # a hotkey bridge lets go of any key it still holds
            except Exception:
                pass
        if was_armed and not self.closed.is_set():
            self._rearm(epoch)
        return None

    def _rearm(self, epoch):
        """engine_lock held: the voice back on after a swap, off this thread - as with the pen's arm
        key, an exclusive arm may wait for Tidepool to pause."""
        turn = self.rearm = (epoch, object())

        def arm():
            try:
                self._key_arm(remember=False, epoch=epoch)
            finally:
                if self.rearm is turn:
                    self.rearm = None
        threading.Thread(target=arm, name='engine-arm', daemon=True).start()

    def engine_view(self):
        """For the UI: which engine runs and what to call it. Never contains a key."""
        backend = getattr(self.controller, 'backend', None)
        kind = self.engine_kind
        view = {'kind': kind, 'label': 'OpenLess' if kind == 'openless' else backend_label(backend),
                'external': bool(getattr(backend, 'external', False))}
        profile = getattr(backend, 'profile', None) if view['external'] else None
        if profile is not None:
            view.update(app=profile.name, profile=profile.id, combo=profile.combo, style=profile.style,
                        discards=bool(getattr(backend, 'discards', False)))  # 取消本段 throws it away there too
        if isinstance(backend, UnavailableBackend):
            view['error'] = backend.message
        if kind != 'volc' and self.volc_configured():
            # Doubao's key is saved yet another engine runs: settings offers the switch in one line.
            view['suggest_volc'] = True
        return view

    def volc_configured(self, engine=None):
        """Whether 豆包语音 could run as saved: its API Key, or App ID + Access Token. A key copied
        from another PC or Windows account cannot be decrypted here and counts as none."""
        conf = (engine or self.prefs.get('engine'))['volc']
        try:
            if conf.get('auth') == 'legacy':
                return bool(conf.get('app_id') and self.secrets.masked(SECRET_VOLC_ACCESS_TOKEN))
            return bool(self.secrets.masked(SECRET_VOLC_API_KEY))
        except (OSError, ValueError):
            return False

    def hotwords(self):
        """Doubao's hotwords, most useful first: the enabled phrases of the user's OpenLess
        dictionary (read-only; DotVoice keeps no dictionary of its own). Called when a
        recording starts, so a phrase added in OpenLess counts from the next one."""
        read = getattr(getattr(self, 'openless', None), 'hotwords', None)
        if not callable(read):
            return []
        try:
            return [word for word in read() or () if isinstance(word, str)]
        except Exception:   # an unreadable dictionary never stops a recording
            return []

    def secret_status(self):
        """Which keys are saved, masked ('••••abcd'); the values themselves never leave the core."""
        items = {}
        for name in SECRET_NAMES:
            try:
                masked = self.secrets.masked(name)
            except (OSError, ValueError):
                masked = ''
            items[name] = {'set': bool(masked), 'masked': masked}
        return {'secrets': items, 'revision': getattr(self.secrets, 'revision', 0)}

    def secret_set(self, name='', value='', only_new=False):
        """only_new: saved because the field was left, not because the user asked to replace a key
        - never over one that is there ('exists')."""
        if name not in SECRET_NAMES:
            return {'error': '不支持的密钥名称'}
        if not isinstance(value, str):
            return {'error': '密钥必须是文本'}
        value = value.strip()
        if value and (len(value) > 1024 or not value.isascii() or any(c.isspace() or ord(c) < 32 for c in value)):
            return {'error': '密钥格式不正确（不能含空格、换行或中文）'}
        try:
            if only_new and not value:
                return self.secret_status()
            if self.secrets.save(name, value, only_new=bool(only_new)) is False:  # an empty value deletes
                return {**self._secrets_changed(name), 'exists': True}
        except ValueError as error:
            return {'error': str(error)}
        except OSError:
            return {'error': '密钥未能保存（Windows 数据保护不可用，或 secrets.json 被其它程序占用），请重试'}
        return self._secrets_changed(name)

    def secret_delete(self, name=''):
        if name not in SECRET_NAMES:
            return {'error': '不支持的密钥名称'}
        try:
            self.secrets.delete(name)
        except (OSError, ValueError):
            return {'error': '密钥未能删除，请重试'}
        return self._secrets_changed(name)

    def _secrets_changed(self, name):
        status = self.secret_status()
        self.emit('secrets', status)
        # suggest_volc may have changed, and the engine in use may have got (or lost) its key.
        self.emit('engine', self.engine_view())
        return status

    def engine_test(self, kind=''):
        """Settings "测试连接": one short session (0.5 s of silence) or one polish request with
        the saved settings and keys. Only when the user asks; never automatic."""
        if kind not in PROBE_KINDS:
            return {'error': '这个引擎没有连接测试'}
        if self.smoke:
            return {'error': '界面自检模式不连接网络。'}
        with self.probe_lock:
            if kind in self.probing:
                return {'error': '正在测试，请稍候'}
            self.probing.add(kind)
        started = time.monotonic()
        try:
            ok, message = self._probe(kind, self.prefs.get('engine'))
        except Exception as error:  # a probe bug is reported, never raised into the shell
            ok, message = False, f'测试没有完成（{type(error).__name__}）'
        finally:
            with self.probe_lock:
                self.probing.discard(kind)
        return {'kind': kind, 'ok': bool(ok), 'message': str(message or ''),
                'seconds': round(time.monotonic() - started, 2)}

    def _probe(self, kind, engine):
        if self.probe_factory is not None:
            return self.probe_factory(kind, engine)
        if kind == 'polish':
            from .engines.llm import Polisher
            conf = engine['polish']
            return Polisher(conf['base_url'], lambda: self.secrets.load(SECRET_LLM_API_KEY), conf['model'],
                            style=conf['style'], prompt=conf['prompt']).probe()
        # With the hotwords a recording would send, so the test also covers that request.
        settings = cloud_settings({**engine, 'kind': kind}, hotwords=self.hotwords)
        settings['polish'] = {'style': 'raw'}  # the recogniser alone
        return create_backend(settings, secret=self.secrets.load, inserter=lambda text: None).asr.probe()

    def _mic_name(self):
        """The pen's microphone as Windows lists it ('麦克风 (BaseusPresent)'), for the hint
        telling the user what to pick in another dictation app. No device is opened."""
        name = PROFILES.get(self.selected, PROFILES['baseus'])['microphone']
        if self.smoke:
            return name
        try:
            from .audio import wave_inputs
            for _, label in wave_inputs():
                if name.casefold() in label.casefold():
                    return label
        except Exception:
            pass
        return name

    def hotkey_detect(self):
        """Dictation apps the hotkey bridge can drive, detected ones first (read-only:
        running processes and uninstall entries; nothing is started or changed)."""
        try:
            found = self.hotkey_scan() or {}
        except Exception:
            found = {}
        mic = self._mic_name()
        apps = []
        for profile_id, profile in hotkey.PROFILES.items():
            info = found.get(profile_id) or {}
            installed, running = bool(info.get('installed')), bool(info.get('running'))
            supported = info.get('supported')
            apps.append({**profile.describe(mic), 'installed': installed, 'running': running,
                         'version': info.get('version'), 'supported': supported,
                         'detected': (installed or running) and supported is not False,
                         'builtin': bool(hotkey.DETECT.get(profile_id, {}).get('builtin')),
                         'cancel': hotkey.format_combo(profile.cancel_keys) if profile.cancel_keys else ''})
        apps.sort(key=lambda app: (not app['detected'], app['builtin'], not app['running']))
        return {'apps': apps, 'mic': mic, 'custom_mic_hint': hotkey.CUSTOM_MIC_HINT.replace('{mic}', mic)}

    def openless_status(self):
        """Is OpenLess installed / running / its remote input on? Read-only: its files are
        never changed, and the pairing PIN is never read out."""
        backend = self.openless_backend
        appdata = Path(os.environ.get('APPDATA', ''))
        prefs_file = Path(getattr(backend, 'preferences_file', appdata / 'OpenLess' / 'preferences.json'))
        pin_file = Path(getattr(backend, 'pin_file', appdata / 'com.openless.app' / 'remote-input-pin.txt'))
        # Its database first (OpenLess 2.0.5 moved preferences.json into openless.sqlite3).
        store = getattr(backend, 'store', None) or OpenLessStore(prefs_file.parent, preferences_file=prefs_file)
        try:
            running = 'openless.exe' in self.process_names()
        except Exception:
            running = False
        remote = port = None
        try:
            data = store.preferences()
        except ValueError:
            data = None
        if isinstance(data, dict):
            remote = data.get('remoteInputEnabled') is not False
            value = data.get('remoteInputPort', 8443)
            port = value if type(value) is int and 1 <= value <= 65535 else None
        paired = pin_file.exists()
        active = self.engine_kind == 'openless'
        return {'installed': store.exists() or paired or running, 'running': running,
                'remote_input': remote, 'paired': paired, 'port': port, 'active': active,
                'connected': active and self.controller.phase in ('idle', 'starting', 'recording', 'processing')}

    def wizard_test(self, enabled=True):
        """Setup wizard step 3: recordings in the next 90 s are tests (renewed while the wizard
        is open): nothing typed, nothing saved; the text arrives as a 'wizard_result' event."""
        mode = getattr(self.controller, 'test_mode', None)
        if mode is None:
            return {'error': '此版本不支持试说'}
        # Hidden to the tray, a wizard page that still renews cannot take dictation over.
        enabled = bool(enabled) and self.visible
        mode(enabled)
        return {'ok': True, 'enabled': enabled}

    def mic_meter(self, seconds=30):
        """Setup wizard step 1: 'level' events while nobody records, for `seconds` (0 stops)."""
        if self.smoke:
            return {'error': '界面自检模式不打开麦克风。'}
        if type(seconds) not in (int, float) or not 0 <= seconds <= 120:
            return {'error': '时长无效'}
        meter = getattr(self.controller, 'meter', None)
        if meter is None:
            return {'error': '此版本不支持麦克风测试'}
        meter(seconds if self.visible else 0)  # hidden: the microphone is never opened for it
        return {'ok': True}

    def open_diagnostics(self):
        """Settings: show the debug recordings' folder (prefs diagnostics.save_audio) in
        Explorer, so they can be looked at or handed over by hand. Nothing is uploaded."""
        if self.smoke:
            return {'error': '界面自检模式不打开文件夹。'}
        folder = self.diagnostics.folder
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError as error:
            return {'error': f'无法打开文件夹：{error}'}
        return {'ok': True, 'path': str(folder)}

    def log_ui_error(self, where='', detail=''):
        """A page caught a rendering error and recovered; keep a short local record."""
        path = self.runtime / 'ui-errors.log'
        line = '%s [%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), str(where)[:20],
                                  str(detail)[:1200].replace('\n', ' | '))
        try:
            # One writer at a time (RPC workers of every window, the ticker, key actions): two
            # overlapping rewrites used to leave half a character and break every later call.
            # errors='replace' also heals such a file and takes a lone surrogate from a page.
            with self.log_lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                old = path.read_text(encoding='utf-8', errors='replace')[-20000:] if path.exists() else ''
                temp = path.with_suffix('.tmp')
                temp.write_text(old + line, encoding='utf-8', errors='replace')
                temp.replace(path)
        except OSError:
            pass
        return {'ok': True}

    def _learn_progress(self, value):
        """Keymap thread, under its lock: emit only. A saved binding may change what the
        keyboard hook watches (a keyboard wheel key) or whether mouse input is needed (⑤):
        that is applied off this thread, like binding_set does."""
        self.emit('learn', value)
        if value.get('status') == 'done':
            self._submit(self._apply_airmouse)

    def bindings(self):
        return self.keymap.snapshot()

    def binding_learn(self, device, slot):
        try:
            return {'learning': self.keymap.learn_start(device, slot)}
        except ValueError as error:
            return {'error': str(error)}

    def binding_cancel(self):
        self.keymap.learn_cancel()
        return {'ok': True}

    def binding_skip(self):
        try:
            self.keymap.learn_skip()
        except ValueError as error:
            return {'error': str(error)}
        self._apply_airmouse()
        return self.keymap.snapshot()

    def binding_set(self, device, slot, binding):
        try:
            self.keymap.set(device, slot, binding)
        except (ValueError, OSError) as error:
            return {'error': str(error)}
        self._apply_airmouse()
        return self.keymap.snapshot()

    def binding_reset(self, device, slot=None):
        try:
            self.keymap.reset(device, slot)
        except (ValueError, OSError, KeyError) as error:
            return {'error': str(error)}
        self._apply_airmouse()
        return self.keymap.snapshot()

    def set_probe(self, enabled):
        self.probe = bool(enabled)
        # While it is on, the PV60 receiver's own keyboard / mouse / media keys are observed too
        # (RawMonitor, read-only); nothing extra is registered while it is off.
        observe = getattr(self.monitor, 'observe_pv60', None)
        if observe is not None:
            observe(self._pv60_native if self.probe else None)
        return {'probe': self.probe}

    def sound_preview(self, name):
        return {'played': self.sounds.play(name, force=True)}

    def copy_text(self, text):
        from .clipboard import copy_text
        try:
            copy_text(text)
            return {'ok': True}
        except (ValueError, OSError) as error:
            return {'error': str(error)}

    def set_visible(self, visible):
        self.visible = bool(visible)
        if self.visible:
            self.emit('usage', self.usage_view())
        else:
            # Hidden to the tray (the page stays mounted): a setup wizard left open must not
            # keep turning dictation into tests, nor keep the pen microphone open for its meter.
            for name, value in (('test_mode', False), ('meter', 0)):
                method = getattr(self.controller, name, None)
                if method is not None:
                    method(value)
        return {'ok': True}

    def hotkey(self, name):
        if name == 'toggle_mode':
            return self.toggle_mode('hotkey')
        if name == 'arm_toggle':
            return self.action('disarm' if self.controller.want_armed else 'arm')
        return {'error': '未知快捷键'}

    # -- device selection and sessions ----------------------------------------
    def select_device(self, device, mode=None):
        """The preferred device: 'auto' (the default: whichever pen is pressed records) or a model,
        which only names the pen the pages describe and its 续航 ledger - both pens stand by either
        way, so this is on no key path. `mode` is the user's own PV60 choice and is remembered;
        only 'toggle' (单击切换) works on the PV60 - its key's down and up arrive together and its
        long press is the air mouse - so an older page's 'hold' is taken as 'toggle'."""
        if self.smoke:
            return {'error': '界面自检模式不切换真实设备。'}
        if self.switch_lock.locked():
            return {'error': '正在切换语音设备，请稍后再试。'}
        with self.lock:
            try:
                if device not in PROFILES and device != 'auto':
                    raise ValueError('不支持的翻页笔')
                if mode is not None and pv60_mode(mode) is None:
                    raise ValueError('录音方式无效')
                chosen = pv60_mode(mode) or self.pv60_mode
                mode = chosen or 'toggle'
                # Save before either owner changes. A failed write keeps the selection as it was,
                # for a retry; a busy controller still keeps its timing phase.
                try:
                    self.ledger.tick()
                    self.ledger.save()
                except OSError:
                    return {'error': '当前续航记录未能保存，设备未切换，请稍后重试。'}
                self.controller.select_device(device, mode)
                self.preference, self.mode, self.pv60_mode = device, mode, chosen
                saved = {'device': device, 'mode': mode, **({'pv60_mode': chosen} if chosen else {})}
                try:
                    self._write_devices(saved)
                except OSError:
                    self.ledger.warning = '已切换设备，但无法保存选择；重启后请重新选择。'
            except (OSError, ValueError, RuntimeError) as error:
                return {'error': str(error)}
        self._apply_airmouse()
        return self.snapshot()

    def _write_devices(self, saved):
        """runtime/devices.json (OSError when it cannot be written)."""
        settings = self.runtime / 'devices.json'
        temp = settings.with_suffix('.tmp')
        settings.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(saved), encoding='utf-8')
        temp.replace(settings)

    def action(self, action):
        """RPC (UI, tray, wizard), the arm key and the hotkey: the user's own 启用 / 暂停 is
        also remembered for the next start (prefs voice.armed)."""
        answer = self._action(action)
        if action in ('arm', 'disarm') and not answer.get('error'):
            self._remember_armed(action == 'arm')
        return answer

    def _action(self, action, epoch=None):
        """epoch (an automatic arm): checked where the arm is queued, under the lock that 暂停 /
        取消 also take - one pressed in between wins."""
        if self.closed.is_set():
            return {'error': '点声正在退出'}
        if self.smoke:
            return {'error': '界面自检模式不打开麦克风。'}
        if action not in ('arm', 'disarm', 'start', 'stop', 'cancel'):
            return {'error': '未知操作。'}
        if action == 'arm':
            self._pen_active()  # cues follow: the output device is kept awake again (on battery)
        if action == 'arm' and self._coexist():
            # 随拿随用: Tidepool keeps running; OpenLess arbitrates one session at a time.
            with self.lock:
                if epoch is not None and epoch != self.arm_epoch:
                    return {'error': '启用已取消。', 'superseded': True}
                self.controller.command('arm')
            return {'ok': True}
        if action == 'arm':
            if not self.switch_lock.acquire(blocking=False):
                return {'error': '正在切换语音设备，请稍后再试。'}
            try:
                superseded = epoch is not None and epoch != self.arm_epoch
                epoch = self.arm_epoch if epoch is None else epoch
                if superseded:
                    return {'error': '启用已取消。', 'superseded': True}
                try:
                    if self.tidepool_state.get('control_supported'):
                        self.tidepool.control('pause', temporary=True)
                    elif self.tidepool_state.get('receiver_running'):
                        self.notify('notice', 'Tidepool 旧接收器尚未接入统一控制，请勿同时使用两台设备录音。')
                except (OSError, ValueError, RuntimeError) as error:
                    return {'error': f'无法暂停 Tidepool：{error}'}
                with self.lock:
                    if epoch != self.arm_epoch or self.closed.is_set():
                        return {'error': '启用已取消。', 'superseded': True}
                    self.controller.command(action)
            finally:
                self.switch_lock.release()
        else:
            with self.lock:
                if action in ('disarm', 'cancel'):
                    self.arm_epoch += 1
                self.controller.command(action)
        return {'ok': True}

    def _coexist(self):
        """prefs devices.coexist (default on): the pen and Tidepool never pause each other."""
        prefs = getattr(self, 'prefs', None)
        if prefs is None:
            return True
        try:
            return bool(prefs.get('devices', 'coexist'))
        except (KeyError, TypeError):
            return True

    def _end_exclusive(self):
        """Coexist turned on: hand back a Tidepool pause an exclusive arm made earlier - again in a
        while when its receiver still cancels the last session or cannot be reached."""
        if self.smoke:
            return
        logged = False
        for pause in HAND_BACK_RETRY:
            if self.closed.wait(pause):
                return
            if not self.switch_lock.acquire(timeout=20):
                continue
            try:
                if not self._coexist() or self.closed.is_set():
                    return  # turned off again while this waited: the exclusive pause stays as it is
                self.tidepool.restore_presenter_pause()
            except (OSError, ValueError, RuntimeError) as error:
                if not logged:
                    logged = True
                    self.log_ui_error('tidepool-restore', str(error))
            finally:
                self.switch_lock.release()
            if getattr(self.tidepool, 'presenter_pause', None) is None:
                return

    def tidepool_action(self, action):
        if self.closed.is_set():
            return {'error': '点声正在退出'}
        if self.smoke:
            return {'error': '界面自检不控制设备。'}
        if action not in ('pause', 'resume', 'cancel', 'wake', 'sleep'):
            return {'error': '不支持的 Tidepool 操作。'}
        if not self.switch_lock.acquire(blocking=False):
            return {'error': '正在切换语音设备，请稍后再试。'}
        rearm = False  # exclusive: the pen was on, and is let go for Tidepool
        epoch = self.arm_epoch  # 暂停 / 取消 pressed meanwhile: the pen stays off
        try:
            try:
                if self.closed.is_set():
                    return {'error': '点声正在退出'}
                if action == 'resume' and not self._coexist():
                    # Exclusive: Tidepool gets the slot only after the pen let it go. A resume its
                    # receiver refuses anyway is refused first: never with the pen already paused.
                    blocker = self._tidepool_resume_blocker()
                    if blocker:
                        return {'error': blocker}
                    rearm = bool(self.controller.want_armed)
                    # A queue ACK also covers an earlier arm still awaiting connect.
                    self.controller.disarm_and_wait(timeout=4)
                answer = self.tidepool.control(action)
                if action == 'resume' and not self._coexist():
                    with self.lock:
                        self.arm_epoch += 1  # Tidepool has the voice now: no automatic arm takes it back
                self.tidepool_state = self.tidepool.snapshot()
                self.notify('tidepool', dict(self.tidepool_state))
                return {'ok': True, 'status': dict(self.tidepool_state), 'response': answer}
            except (OSError, ValueError, RuntimeError) as error:
                if rearm and not self.closed.is_set():
                    enabled = self._tidepool_enabled()
                    if enabled is None:
                        time.sleep(1)  # unreadable: once more before deciding
                        enabled = self._tidepool_enabled()
                    if enabled is not True:
                        # Tidepool did not take the voice (it refused, or the pen was not let go in
                        # time) - or cannot be asked: the pen comes back on rather than neither.
                        with self.lock:
                            back = epoch == self.arm_epoch
                            if back:
                                self.controller.command('arm')
                        if back and enabled is None:
                            self.emit('notice', '读不到 Tidepool 的状态；已恢复笔的语音输入，若 Tidepool 也在收音，请在其中暂停')
                return {'error': str(error)}
        finally:
            self.switch_lock.release()

    def _tidepool_resume_blocker(self):
        """Exclusive 恢复收音 (随拿随用 off), before the pen is let go for it: why Tidepool would refuse to
        resume, from its receiver's status read now (bridge.tidepool control() checks the same
        before it asks); None: go ahead. An adapter that cannot be asked: None, as before."""
        request = getattr(self.tidepool, 'request', None)
        if not callable(request):
            return None
        status = request('GET', '/v1/status')  # unreachable: raises, as control() would
        if not status.get('fresh') or not status.get('control_supported'):
            return 'Tidepool 控制接口尚未就绪'
        if status.get('cancel_error'):
            return CANCEL_FAILED
        if status.get('cancel_pending') is True:
            return CANCEL_UNCONFIRMED
        return None

    def _tidepool_enabled(self):
        """After a failed exclusive resume: True when Tidepool has the voice after all (its
        confirmation came too late for control()) - the pen stays paused; False when it reads as
        not enabled; None when its state cannot be read (no adapter call, an error, a stale read)."""
        request = getattr(self.tidepool, 'request', None)
        if not callable(request):
            return None
        try:
            status = request('GET', '/v1/status')
        except (OSError, ValueError, RuntimeError):
            return None
        if not status.get('fresh'):
            return None
        return status.get('enabled') is True

    def _poll_tidepool(self):
        while not self.closed.is_set():
            try:
                status = self.tidepool.snapshot()
                with self.lock:
                    self.tidepool_state = status
                self.emit('tidepool', status)
            except Exception:  # an unexpected reply must not end polling for good
                pass
            self.tidepool_polled.set()
            supported = self.tidepool_state.get('control_supported')
            # The legacy probe starts PowerShell; back off hard while hidden.
            interval = 3 if self.visible and supported else 20 if (supported or self.visible) else 120
            self.closed.wait(interval)

    def clear_result(self):
        with self.lock:
            self.result = None
        return {'ok': True}

    def mark(self, kind, device=None):
        """续航 page: the pen it shows (`device`, its model) is full / low now."""
        model = device if device in self.ledgers else self.selected
        with self.lock:
            try:
                if kind == 'full':
                    self.ledgers[model].full(told_apart(self.instances.primary(model)))
                elif kind == 'low':
                    self.ledgers[model].low()
                else:
                    return {'error': '未知充电标记。'}
                return self.usage_view()
            except (OSError, ValueError) as error:
                return {'error': str(error)}

    def _ticker(self):
        """Once a second. Each step is guarded on its own: one failure (a full disk, an
        odd reply) must never stop usage, status, the key-log flush, the learn timeout
        or the forgotten drag-lock release for good."""
        due = {'usage': 0, 'status': 0, 'audio': time.monotonic() + self._keep_awake_retry(),
               'upstream': time.monotonic() + 90, 'app_update': time.monotonic() + 5,
               'diagnostics': time.monotonic() + 3600}
        logged = set()
        while not self.closed.wait(1):
            for name, step in (('upstream', self._tick_upstream), ('app_update', self._tick_app_update), ('audio', self._tick_audio),
                               ('keep_awake', self._tick_keep_awake),
                               ('keys', self._tick_keys), ('ledger', self._tick_ledger),
                               ('usage', self._tick_usage), ('status', self._tick_status),
                               ('diagnostics', self._tick_diagnostics), ('pv60', self._tick_pv60)):
                try:
                    step(due)
                except Exception as error:
                    if (name, repr(error)) not in logged and len(logged) < 50:
                        logged.add((name, repr(error)))  # each distinct failure once
                        try:
                            self.log_ui_error('core-' + name, repr(error))
                        except Exception:
                            pass  # logging can never end the ticker

    def _tick_upstream(self, due):
        if self.upstream and time.monotonic() >= due['upstream']:
            due['upstream'] = time.monotonic() + 3600
            if self.upstream.due():
                threading.Thread(target=self._check_upstream, name='upstream-check', daemon=True).start()

    def _tick_app_update(self, due):
        if self.app_updates and time.monotonic() >= due['app_update']:
            due['app_update'] = time.monotonic() + 60
            if self.app_updates.due():
                threading.Thread(target=self.check_updates, kwargs={'force': False},
                                 name='app-update-check', daemon=True).start()

    def _tick_audio(self, due):
        if time.monotonic() >= due['audio']:
            due['audio'] = time.monotonic() + 600
            self.keep_awake.refresh()  # follow a changed default output device
            due['audio'] = time.monotonic() + self._keep_awake_retry()

    def _keep_awake_retry(self):
        """Seconds to the next keep-awake refresh: a stream that is wanted but failed to open
        (no output device yet at logon, a Bluetooth speaker still connecting) is retried after
        a minute; a running one follows a changed default device every 10 minutes."""
        awake = self.keep_awake
        return 60 if awake.wanted and not awake.running else 600

    def _tick_diagnostics(self, due):
        """Hourly: debug recordings never outlive their 24 hours, even with no new recording."""
        if time.monotonic() >= due['diagnostics']:
            due['diagnostics'] = time.monotonic() + 3600
            self.diagnostics.purge()

    def _tick_pv60(self, due):
        if self.pv60_trace is not None:
            self.pv60_trace.flush()  # at most every 5 s, and only after new lines
        view = getattr(self.controller, 'pv60_view', None)
        if view is None:
            return
        status = view()
        self._pv60_battery(status)
        if status.get('pen_at') is not None and status.get('pen_at') != self.pv60_pen_at:
            self.pv60_pen_at = status.get('pen_at')  # the PV60 was picked up / used
            self._pen_active()
        # The device page: at once when the standby changes, its times at most every PV60_REFRESH.
        shown = (status.get('state'), status.get('message'), status.get('ready'), status.get('pen_what'),
                 status.get('reply'), int((status.get('pen_at') or 0) // PV60_REFRESH),
                 int((status.get('reply_at') or 0) // PV60_REFRESH))
        if shown != self.pv60_shown:
            self.pv60_shown = shown
            with self.lock:
                self.pv60_status = status
            self._emit_devices()

    def _pv60_battery(self, status):
        """A PV60 voltage event: an estimated percentage on its receiver (instances, with the time
        the pen reported it). Unknown until the first one; low-battery cues stay Baseus-only."""
        millivolts, at = status.get('battery_mv'), status.get('battery_at')
        if millivolts is None or at is None or at == self.pv60_battery_at:
            return
        self.pv60_battery_at = at
        rid = self.instances.first_present('pv60')
        if rid and self.instances.battery(rid, pv60_percent(millivolts), at=at, estimate=True):
            self._emit_instances()

    def _tick_keys(self, due):
        self.keymap.tick()
        self.airmouse.expire()
        self._expire_pointer()
        self._expire_holds()
        self._flush_key_log()
        self.sounds.flush_log()

    def _expire_holds(self):
        """⑧'s release report (69) lost on the 2.4 GHz link: the annotation pen would keep
        drawing with every pointer move, or every air-mouse click stay a Ctrl+click,
        until the next ⑧ press. Nobody holds ⑧ this long."""
        started = self.annotate_at
        if started is not None and time.monotonic() - started > HOLD_KEY_MAX:
            self.annotate_at = None
            self.emit('annotate', {'action': 'draw', 'down': False})
        self.airmouse.expire_ctrl(HOLD_KEY_MAX)

    def _expire_pointer(self):
        """⑤'s release report (73) lost on the 2.4 GHz link: the laser - and the hidden
        system cursor - would stay until the next ⑤ press. Nobody holds ⑤ this long."""
        mouse = self.airmouse
        if self.pointer_down and mouse.holding and mouse.clock() - mouse.last_activity > POINTER_HOLD_MAX:
            mouse.holding = False
            self._pointer(False)

    def _tick_ledger(self, due):
        with self.lock:
            for ledger in self._counting():
                try:
                    ledger.tick()
                except OSError:
                    ledger.warning = '续航记录写入失败，请检查程序目录的写入权限。'

    def _tick_usage(self, due):
        now = time.monotonic()
        if self.visible and now >= due['usage']:
            due['usage'] = now + 2
            self.emit('usage', self.usage_view())

    def _tick_status(self, due):
        now = time.monotonic()
        if not self.smoke and now >= due['status']:
            due['status'] = now + 1
            self._write_status(only_changed=True)

    @staticmethod
    def _status_signature(health):
        """What counts as a change of status.json: everything but what moves by itself (the write
        time, the PV60 pen's last activity and replies while it is in use, a battery re-reported
        unchanged). Those are written with the next change or the heartbeat."""
        stable = {**health, 'at': None, 'pv60': {**health['pv60'], 'pen_at': None, 'pen_what': None, 'reply': None}}
        if isinstance(health.get('battery'), dict):
            stable['battery'] = {**health['battery'], 'reported_at': None}
        return json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str)

    def _write_status(self, only_changed=False):
        """only_changed (the ticker): written when it changed, else every STATUS_HEARTBEAT."""
        # Numeric health evidence only: no transcript, PCM or PIN.
        with self.lock:
            pv60 = self.pv60_status
            sessions = self._recent_sessions()
            health = {'version': VERSION, 'at': time.time(), 'phase': self.state['phase'],
                      'device': self.selected, 'preference': self.preference,
                      'pv60': {key: pv60.get(key) for key in ('state', 'ready', 'pen_at', 'pen_what', 'reply')},
                      'engine': self.engine_kind, 'last_key': self.last_key,
                      'receiver_present': any(d['id'] == self.selected and d['present'] for d in self.device_options),
                      'receivers_present': self.instances.present_count(self.selected),
                      'battery': self.ledger.data['battery'],
                      'recent_sessions': sessions[-2:],
                      # The last recording's latency breakdown (stop -> text and its parts), if measured.
                      'latency': (sessions[-1].get('latency') if sessions else None),
                      'prefs_warning': self.prefs.warning, 'bindings_warning': self.keymap.warning}
        signature, now = self._status_signature(health), time.monotonic()
        if only_changed and signature == self.status_signature and now - self.status_at < STATUS_HEARTBEAT:
            return False
        try:
            target = self.runtime / 'status.json'
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps(health, ensure_ascii=False), encoding='utf-8')
            temp.replace(target)
        except OSError:
            return False
        self.status_signature, self.status_at = signature, now
        return True

    def methods(self):
        """The only operations exposed to the shell."""
        return {
            'snapshot': self.snapshot, 'action': self.action, 'clear_result': self.clear_result,
            'mark': self.mark, 'set_mode': self.set_mode, 'toggle_mode': self.toggle_mode,
            'note_record': self.note_record, 'notes': self.notes, 'update_note': self.update_note,
            'delete_note': self.delete_note, 'restore_note': self.restore_note,
            'set_note_tags': self.set_note_tags, 'set_tool': self.set_tool,
            'preview_tool': self.preview_tool, 'log_ui_error': self.log_ui_error,
            'open_diagnostics': self.open_diagnostics,
            'dismiss_reminder': self.dismiss_reminder, 'open_url': self.open_url,
            'check_updates': self.check_updates, 'dismiss_update': self.dismiss_update,
            'select_device': self.select_device, 'tidepool_action': self.tidepool_action,
            'prefs_set': self.prefs_set, 'bindings': self.bindings,
            'binding_learn': self.binding_learn, 'binding_cancel': self.binding_cancel,
            'binding_skip': self.binding_skip, 'binding_set': self.binding_set,
            'binding_reset': self.binding_reset, 'probe': self.set_probe,
            'sound_preview': self.sound_preview, 'set_visible': self.set_visible,
            'hotkey': self.hotkey, 'copy_text': self.copy_text,
            'rename_instance': self.rename_instance,
            # speech engines and the setup wizard
            'secret_set': self.secret_set, 'secret_delete': self.secret_delete,
            'secret_status': self.secret_status, 'engine_test': self.engine_test,
            'hotkey_detect': self.hotkey_detect, 'openless_status': self.openless_status,
            'wizard_test': self.wizard_test, 'mic_meter': self.mic_meter,
        }
