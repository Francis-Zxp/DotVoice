export type Phase = 'disconnected' | 'idle' | 'starting' | 'recording' | 'processing' | 'error';
export type Mode = 'input' | 'notes' | 'present';
export type Tool = 'mouse' | 'laser' | 'spotlight' | 'magnifier';
export type Category = 'idea' | 'paper';
export type DeviceId = 'baseus' | 'pv60';
/** The preferred device: 'auto' (the default) records from whichever pen is pressed. Both pens
    stand by either way; a model only names the pen the pages describe. */
export type DevicePreference = DeviceId | 'auto';
/** Live words from OpenLess or the selected online recognizer. */
export type LiveSource = 'remote' | 'cloud';

export type OverlayAnchor = 'top-left' | 'top-center' | 'top-right' | 'center-left' | 'center' | 'center-right' | 'bottom-left' | 'bottom-center' | 'bottom-right';
export interface OverlayLayout { anchor: OverlayAnchor; controller: boolean; active: boolean; monitor: string | null }
export interface OverlayEnvelope<T = unknown> { seq: number; model: T }

/** A PV60-owned recording's microphone (phase 'recording' only): warming = switched on, no
    fresh audio yet; live = the first fresh buffer arrived (the start cue plays now, the timer
    starts); slow = 1.2 s without audio (the core keeps asking the pen). */
export type MicState = 'warming' | 'live' | 'slow';

/** The pen a refusal or a recording belongs to (receiver null: not known). */
export interface PenRef { model: DeviceId | null; receiver: string | null }

export interface CoreState {
  phase: Phase;
  message: string;
  armed?: boolean;
  /** 'disconnected' while the voice is on: no pen's receiver is plugged in. It connects by itself then. */
  waiting?: 'pen';
  destination?: 'input' | 'notes';
  /** The current session applies whisper (气声) boosting. */
  whisper?: boolean;
  /** Absent in an older core and for a Baseus recording (its microphone is live at once). */
  mic?: MicState;
  /** The recording's pen while starting / recording / processing, and its instances label. */
  owner?: PenRef | null;
  owner_label?: string;
  /** The stop was pressed; the last words (the tail) are still coming in. */
  tail?: boolean;
}

/** 'refusal' events: a pen press that did not start (or end) anything, worded by the core.
    quiet: someone is recording (no sound was played; the capsule adds a small pill beside
    that card). latched: a Baseus pen's light is on although nothing records. */
export interface Refusal {
  reason: string;
  title: string;
  hint: string;
  pen_label?: string;
  owner_label?: string;
  latched?: boolean;
  quiet?: boolean;
  at?: number;
}

/** 'latch' events: reminder = a refused Baseus pen's light is still on after the recording
    ended; off = that pen reported its microphone off. */
export interface LatchNotice {
  kind: 'reminder' | 'off';
  title: string;
  hint?: string;
  pen_label?: string;
}

/** Per-recording timing (usage recent_sessions[].latency); null where unknown. */
export interface SessionLatency {
  stop_to_text_ms?: number | null;
  tail_ms?: number | null;
  start_ms?: number | null;
  mic_ms?: number | null;
  partials?: number | null;
  first_partial_ms?: number | null;
  engine?: string | null;
}

/** One physical pen (one 2.4G receiver). Several of the same model can be plugged in. */
export interface PenInstance {
  id: string; // stable, e.g. "baseus:3f9a12c0"
  model: DeviceId;
  label: string; // "BS-OH085 #1" by default, renamable
  present: boolean;
  /** estimate: worked out from the pen's voltage (the PV60), not a percentage it sent. */
  battery: { percent: number; reported_at: number; estimate?: boolean } | null;
  last_used: number | null; // epoch seconds
  active: boolean; // this pen is recording now
  /** A refused Baseus press left this pen's microphone (and light) on (absent in an older core). */
  latched?: boolean;
}

export type WhisperMode = 'auto' | 'on' | 'off';

export interface Device {
  id: DeviceId;
  name: string;
  short: string;
  present: boolean;
  validation: string;
  modes: string[];
  /** The receiver's microphone name as Windows lists it (e.g. BaseusPresent). */
  microphone?: string;
  /** The PV60's standby (absent in an older core). */
  standby?: Pv60Standby;
}

/** The PV60 standby: its state, why it last failed, and what its receiver showed. ready: the
    handshake was acknowledged and the handle is healthy. pen_at: the pen's own last activity
    (a keepalive reply with its id, a key, a voltage or pick-up event); none is no error - the
    pen may be switched off or asleep. Times are epoch seconds. */
export interface Pv60Standby {
  state: 'absent' | 'off' | 'starting' | 'ready' | 'retrying';
  message?: string;
  ready?: boolean;
  pen_at?: number | null;
  pen_what?: 'reply' | 'key' | 'voltage' | 'pickup' | null;
  reply?: string | null;
  reply_at?: number | null;
  battery_mv?: number | null;
  battery_at?: number | null;
}

/* ── Speech engines (bridge.engines) ── */
export type EngineKind = 'openless' | 'volc' | 'dashscope' | 'hotkey';
export type PolishStyle = 'raw' | 'light' | 'custom';
export type HotkeyStyle = 'toggle' | 'hold';

/** prefs.engine: plain settings only; API keys live in the core's encrypted store. */
export interface EnginePrefs {
  kind: EngineKind;
  /** hotwords: the OpenLess dictionary as Doubao hotwords (absent in a core without the
      setting: counts as on). */
  volc: { auth: 'key' | 'legacy'; app_id: string; resource_id: string; endpoint: 'bigmodel_async' | 'bigmodel' | 'bigmodel_nostream'; hotwords?: boolean };
  dashscope: { model: string; region: 'cn' | 'intl' };
  polish: { style: PolishStyle; base_url: string; model: string; prompt: string };
  /** keys: '' = the app's own shortcut; style is used by the custom profile only. */
  hotkey: { profile: string; keys: string; style: HotkeyStyle };
}

/** snapshot.engine / 'engine' events: which engine runs and what to call it. */
export interface EngineInfo {
  kind: EngineKind;
  label: string;
  external: boolean;
  app?: string;
  profile?: string;
  combo?: string;
  style?: HotkeyStyle;
  /** The saved settings cannot be used yet (e.g. a custom shortcut not recorded). */
  error?: string;
  /** Doubao's key is saved but another engine runs (presence only, never the key). */
  suggest_volc?: boolean;
  /** Another app's dictation: cancelling throws it away there too (false: the app still types it). */
  discards?: boolean;
}

export type SecretName = 'volc.api_key' | 'volc.access_token' | 'dashscope.api_key' | 'llm.api_key';
/** secret_status(): whether each key is saved, masked ("••••abcd"). Never the value. */
export interface SecretStatus {
  secrets: Record<SecretName, { set: boolean; masked: string }>;
  /** Counts the changes of any key (two keys can look alike when masked). */
  revision?: number;
  /** secret_set with only_new: there was a key already, nothing was written. */
  exists?: boolean;
}

export interface HotkeyApp {
  profile: string;
  name: string;
  keys: string[];
  combo: string;
  style: HotkeyStyle;
  mic_hint: string;
  notes: string;
  custom: boolean;
  verified: boolean;
  installed: boolean;
  running: boolean;
  version: string | null;
  supported: boolean | null;
  detected: boolean;
  builtin: boolean;
  cancel: string;
}

export interface HotkeyDetect {
  apps: HotkeyApp[];
  mic: string;
  custom_mic_hint: string;
}

export interface OpenLessStatus {
  installed: boolean;
  running: boolean;
  remote_input: boolean | null;
  paired: boolean;
  port: number | null;
  active: boolean;
  connected: boolean;
}

export interface EngineTest {
  kind: string;
  ok: boolean;
  message: string;
  seconds: number;
}

/** A setup-wizard test recording: shown in the wizard only (nothing typed or saved). */
export interface WizardResult {
  text: string;
  test?: boolean;
  seconds?: number | null;
  external?: boolean;
  app?: string;
  /** Volume history of the recording (for the result's voice line). */
  envelope?: number[];
  /** Nobody spoke: the recording was cancelled. */
  empty?: boolean;
  /** The engine could not finish this test recording (network, key): why. */
  error?: string;
  at: number;
}

export interface Prefs {
  mode: Mode;
  category: Category;
  sounds: { enabled: boolean; volume: 'low' | 'medium' | 'high'; keep_awake?: boolean };
  overlay: { enabled: boolean; on_switch: boolean; linger_seconds: number; position: { x: number; y: number } | null; monitor?: string | null;
    all_monitors?: boolean; anchor?: OverlayAnchor; positions?: Record<string, { x: number; y: number }> };
  airmouse: { enabled: boolean; skip_slideshow: boolean };
  hotkeys: { toggle_mode: string; arm_toggle: string };
  appearance: { theme: 'system' | 'light' | 'dark' | 'glass' | 'glass-light'; reduced_motion: boolean; live_shortcut?: boolean;
    reduce_transparency?: boolean; glass_lite?: boolean };
  present: { tool: Tool; hide_cursor: boolean; zoom?: number };
  /** Optional so an older core without these keys still renders (defaults shown).
      armed: the user's last 启用 / 暂停, written only by the core (never sent from the UI). */
  voice?: { whisper: WhisperMode; armed?: boolean };
  devices?: { coexist: boolean };
  pen?: { guard_shortcuts: boolean };
  /** save_audio: keep the last 3 recordings (raw + as sent) locally for tuning 气声; 24 h. */
  diagnostics?: { save_audio: boolean };
  /** Absent in an older core (OpenLess only). */
  engine?: EnginePrefs;
  /** done: the first-run wizard finished or was skipped. */
  setup?: { done: boolean };
  /** run_elevated (兼容管理员权限窗口): mirrors the shell's logon task; changed only through
      shell.elevationSet (UAC + core connection). Absent in an older core.
      restore_armed: at launch, voice is enabled again if it was when DotVoice last ran
      (absent = on). */
  general?: { run_elevated: boolean; restore_armed?: boolean };
}

/** The shell's elevation_status: protected administrator core (兼容管理员权限窗口). */
export interface ElevationStatus {
  /** UI token only; administrator support is determined by agent_connected. */
  elevated: boolean;
  agent_connected?: boolean;
  agent_error?: string | null;
  /** An administrator account that can elevate (and not the UI self-check). */
  available: boolean;
  /** The logon task "DotVoice (管理员)": absent, for this DotVoice.exe, or for another copy. */
  task: 'missing' | 'ours' | 'other';
  task_path?: string | null;
  smoke?: boolean;
}

/** 'elevated' events: an administrator window dropped a click / scroll / hotkey (first per window). */
export interface ElevatedNotice {
  kind: string;
  process?: string;
  first?: boolean;
  message: string;
}

export interface Binding {
  source: 'vendor' | 'pv60' | 'keyboard';
  fire?: string[];
  ignore?: string[];
  vk?: number[];
  gesture?: 'single' | 'double';
  label: string;
  default?: boolean;
}

export interface Learning {
  device: string;
  slot: string;
  /** tap: two short presses (then hold); hold: press + release; long: one long press only. */
  step: 'tap' | 'hold' | 'long';
  captured: string[];
}

export interface Bindings {
  devices: Record<string, Record<string, Binding>>;
  /** Per device, the slots with a shipped default (absent in an older core). */
  defaults?: Record<string, string[]>;
  learning: Learning | null;
  warning: string;
}

export interface LearnProgress extends Learning {
  status: 'waiting' | 'step' | 'done' | 'error' | 'cancelled' | 'timeout';
  message: string;
}

export interface Note {
  id: string;
  created: number;
  tags: string[];
  title: string;
  source: string;
  text: string;
  duration?: number;
  updated?: number;
  /** The recognition broke off (network, server): only what was heard by then. */
  interrupted?: boolean;
}

/** notes(): whole notes, newest first. A long library comes in several replies: `next` is the `page`
    to ask for; `stale`: that listing is gone, start again. */
export interface NoteList {
  items: Note[];
  tags?: string[];
  warning?: string;
  next?: string;
  stale?: boolean;
}

export interface Cycle {
  started: number;
  ended: number;
  complete: boolean;
  sessions: number;
  endpoint?: string;
}

export interface Usage {
  active: (Cycle & { observed: number; armed: number; recording: number; audio_seconds?: number; speech_seconds?: number }) | null;
  cycles: Cycle[];
  totals: { observed: number; armed: number; recording: number; sessions: number; audio_seconds?: number; speech_seconds?: number };
  battery: { percent: number; raw?: number; reported_at: number; source: string } | null;
  battery_samples: { percent: number; at: number }[];
  recent_sessions: { audio_seconds: number; speech_seconds: number; ended: number; outcome: string; latency?: SessionLatency | null }[];
  reduced_motion: boolean;
  warning: string;
  now: number;
}

export interface Tidepool {
  installed?: boolean;
  receiver_running?: boolean | null;
  receiver_version?: string | null;
  control_supported?: boolean;
  device_online?: boolean | null;
  usb_connected?: boolean;
  link?: string;
  recording?: boolean | null;
  enabled?: boolean | null;
  battery_percent?: number | null;
  battery_charging?: boolean | null;
  battery_reported_at?: number | null;
  firmware_version?: string | null;
  message?: string;
}

export interface Result {
  text: string;
  seconds: number | null;
  envelope: number[];
  destination: Mode;
  category?: Category;
  note_id?: string;
  note_error?: string;
  note_skipped?: boolean;
  /** An input result with no words: nothing was typed. */
  empty_text?: boolean;
  /** The hotkey bridge: another app typed the words (text is empty). */
  external?: boolean;
  app?: string;
  /** The typed text did not (all) arrive: an administrator window dropped it ('elevated'), Windows
      refused some ('partial') or all ('refused') keystrokes, another window came to the front before
      ('moved') or while ('switched') it was typed, DotVoice's own window was in front ('own': never
      typed into), or the recognition broke off ('interrupted': half a sentence is not typed). It is
      kept (and, copied, on the clipboard). */
  not_typed?: 'elevated' | 'partial' | 'refused' | 'moved' | 'switched' | 'interrupted' | 'own';
  /** The recognition broke off, and why: the text is only what was heard by then. */
  interrupted?: string;
  copied?: boolean;
  not_typed_message?: string;
}

export interface ModeEvent {
  value: Mode;
  pending: Mode | null;
  source: 'ui' | 'key' | 'hotkey' | 'tray' | 'pending';
  armed: boolean;
  tool: Tool;
}

export interface LivePartial {
  session: string;
  text: string;
  final: boolean;
  source?: LiveSource;
}

export interface Reminder {
  kind: 'released' | 'closed';
  version?: string;
  url: string;
}

export interface Snapshot {
  version: string;
  state: CoreState;
  result: Result | null;
  usage: Usage;
  devices: Device[];
  /** Every pen seen (present or not); absent in an older core. */
  instances?: PenInstance[];
  /** The model the pages describe: the preferred one, else (automatic) the only pen plugged in. */
  selected: DeviceId;
  /** Absent in an older core (its selection was exclusive). */
  preference?: DevicePreference;
  /** The PV60 voice key's recording mode. */
  mode: 'hold' | 'toggle';
  tidepool: Tidepool;
  destination: Mode;
  pending_mode: Mode | null;
  prefs: Prefs;
  tool: Tool;
  reminder?: Reminder | null;
  app_update?: AppUpdate | null;
  bindings: Bindings;
  live_text: string;
  live_source?: LiveSource | null;
  armed: boolean;
  airmouse_active: boolean;
  /** Absent in an older core (always OpenLess). */
  engine?: EngineInfo;
  /** Whether the core runs as administrator and could (absent in an older core). */
  elevation?: { elevated: boolean; can_elevate: boolean };
  /** prefs.json could not be read: defaults (or the saved copy) are in use. '' = fine. */
  prefs_warning?: string;
  smoke: boolean;
}

export interface AppUpdate {
  status: 'idle' | 'checking' | 'current' | 'available' | 'error';
  current_version: string;
  latest_version: string | null;
  download_url: string | null;
  release_url: string | null;
  last_checked: number | null;
  error: string | null;
  available: boolean;
  dismissed: boolean;
  dismissed_version: string | null;
}

export interface OverlayMonitor {
  name: string | null;
  primary: boolean;
  width: number;
  height: number;
  scale_factor: number;
}

export interface ProbeEvent {
  interface: string;
  code?: string;
  label?: string;   // a known key's name ('语音键长按（飞鼠）')
  vk?: number;
  down?: boolean;
  buttons?: number;
  wheel?: number;   // PV60 mouse wheel delta
  hex?: string;
  at: number;
}
