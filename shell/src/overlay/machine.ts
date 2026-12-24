/* Capsule behaviour as a pure reducer. Timers are requested through
   `timer` + `token`; the component schedules them and echoes the token back.
   The satellite pill beside a session card has its own timer and token, so a refused
   press never touches the card of the pen that is recording. */
import { asSource, liveTextShown, nextLive } from '../lib/liveText';
import type { LiveSource, MicState, Mode, Phase, Snapshot, Tool } from '../lib/types';

export type View = 'hidden' | 'chip' | 'live' | 'note';
/* elevated: an administrator window dropped a click / scroll (said once per window);
   kept: the typed text did not arrive and is kept (chip text '<copied|>:<reason>': 'copied' =
   on the clipboard; reason 'elevated' = an administrator window, 'partial' / 'refused' = Windows
   refused the keystrokes, 'moved' / 'switched' = another window came to the front before / while it
   was typed, 'interrupted' = the recognition broke off).
   saved: chip text 'interrupted' = only what was heard before the recognition broke off.
   test: a setup-wizard test recording ended - nothing was typed, the wizard shows the text.
   failed: a built-in engine could not finish this one recording (chip text = why); the pen
   stays ready, so this is no connection error.
   unsaved: the note could not be written to disk; the text is only in the main window.
   empty: chip text 'skipped' = an empty note, 'unrecognized' = an input result with no words.
   wait: a press that started nothing (the core's title / hint; repeats count up as ×N).
   latch: a refused Baseus pen's light is still on; latch_off: that pen switched its mic off. */
export type ChipKind = 'mode' | 'tool' | 'saved' | 'error' | 'drag' | 'drop' | 'empty' | 'elevated' | 'kept' | 'test' | 'failed' | 'unsaved'
  | 'wait' | 'latch' | 'latch_off';

/** title: the core's own title (wait / latch chips); key: pen + reason, what repeats merge on. */
export interface Chip { kind: ChipKind; mode: Mode; pending: boolean; text: string; title?: string; key?: string; count?: number }

/** The small pill beside a session card (refused press, a pen's mic switched off, a Baseus light
    still on beside a pinned note). */
export interface Satellite {
  kind: 'wait' | 'off' | 'latch';
  reason: string;
  title: string;
  hint: string;
  key: string;
  count: number;
  latched: boolean;
  ms: number;
  token: number;
}

export interface Model {
  view: View;
  mode: Mode;
  pending: Mode | null;
  tool: Tool;
  armed: boolean;
  phase: Phase;
  chip: Chip | null;
  sessionMode: Mode;
  /* The session's identity: bumped by every new session, carried by a click on its card (pin,
     收起). Never startedAt: that moves mid-session when a PV60 microphone goes live. */
  session: number;
  startedAt: number | null;   // the microphone went live (a PV60 warms up first): the timer counts from here
  stoppedAt: number | null;   // the stop was pressed / the recording ended: the timer freezes here
  text: string;          // live text, then the final text (what is shown: see shownText)
  source: LiveSource | null; // who wrote the live text
  final: boolean;        // text is the final result
  savedAt: number | null;
  interrupted?: boolean;      // the recognition broke off: the note is only what was heard by then
  envelope?: number[];        // bounded result waveform, shared with newly attached screens
  external?: string;         // the hotkey bridge handed the session to this app (it typed the text)
  done: boolean;
  pinned: boolean;
  dismissed: boolean;   // the user closed this session; disabling the capsule is only temporary
  whisper: boolean;      // the session applies whisper (气声) boosting
  mic: MicState | null;  // a PV60 recording's microphone (null: live from the start, or not recording)
  tail: boolean;         // the stop was pressed; the last words are still coming in
  unheard: boolean;      // the recording ended before its PV60 microphone went live: nothing was heard
  ownerLabel: string;    // the recording pen's name (shown while two or more pens are online)
  pens: number;          // pens online
  enabled: boolean;
  onSwitch: boolean;
  linger: number;
  blockedLater?: boolean;    // an 'elevated' notice came mid-session: shown once the session card goes
  modeLater?: Mode | null;   // a switch deferred to the end of the session: shown after its outcome
  /* A Baseus light still on (said once by the core): shown when the screen is free, also after a
     session that began meanwhile (beside a pinned note: as its pill). pen: whose light. */
  latchLater?: { title: string; hint: string; pen?: string } | null;
  /* The wait chip still on screen when the next press began: refused again the same way (OpenLess
     busy: starting → refusal → idle on every press), that press counts on from it (×N). */
  lastWait?: { key: string; count: number } | null;
  satellite: Satellite | null;
  satSeq: number;
  timer: { ms: number; then: 'hide' | 'collapse' } | null;
  token: number;
}

export type Event =
  | { type: 'config'; enabled: boolean; onSwitch: boolean; linger: number }
  | { type: 'init'; mode: Mode; pending: Mode | null; armed: boolean; phase: Phase; tool: Tool }
  | { type: 'snapshot'; snapshot: Pick<Snapshot, 'destination' | 'pending_mode' | 'armed' | 'state' | 'tool' | 'live_text' | 'live_source'> & Partial<Pick<Snapshot, 'instances'>>;
      seen: { mode: boolean; state: boolean; tool: boolean; partial: boolean; pens?: boolean }; at: number }
  | { type: 'mode'; value: Mode; pending: Mode | null; armed: boolean; source: string; tool?: Tool }
  | { type: 'tool'; tool: Tool }
  /* lost: the core exited unexpectedly (core_exit), not a cancel: an unfinished card says so. */
  | { type: 'state'; phase: Phase; armed?: boolean; message?: string; at: number; destination?: 'input' | 'notes'; whisper?: boolean; lost?: boolean;
      mic?: MicState; tail?: boolean; ownerLabel?: string }
  | { type: 'drag'; locked: boolean; how?: 'grab' | 'lock' }
  | { type: 'empty' }
  | { type: 'test' }
  | { type: 'failed'; message: string }
  | { type: 'elevated' }
  | { type: 'partial'; text: string; source?: string }
  | { type: 'result'; destination: Mode; text: string; at: number; skipped?: boolean; empty?: boolean; noteError?: boolean; envelope?: number[]; external?: string; notTyped?: string; copied?: boolean; interrupted?: boolean }
  /* A press that started nothing; quiet: someone is recording (the core played no sound). */
  | { type: 'refusal'; reason: string; title: string; hint: string; pen?: string; latched?: boolean; quiet?: boolean }
  | { type: 'latch'; kind: 'reminder' | 'off'; title: string; hint?: string; pen?: string }
  | { type: 'pens'; count: number }
  | { type: 'timeout'; token: number }
  | { type: 'satellite_timeout'; token: number }
  | { type: 'pin'; value?: boolean; expected?: { session: number; token: number } }
  | { type: 'dismiss'; expected?: { session: number; token: number } };

export const initial: Model = {
  view: 'hidden', mode: 'input', pending: null, tool: 'mouse', armed: false, phase: 'disconnected', chip: null,
  sessionMode: 'input', session: 0, startedAt: null, stoppedAt: null, text: '', source: null, final: false, savedAt: null, done: false, pinned: false, dismissed: false,
  whisper: false, mic: null, tail: false, unheard: false, ownerLabel: '', pens: 0, enabled: true, onSwitch: true, linger: 5,
  satellite: null, satSeq: 0, timer: null, token: 0,
};

/* How long the refusal feedback stays (plan §3): the wait chip, longer while a Baseus light is
   on; the pill beside a recording card; the latch notices. */
export const WAIT_MS = 2400, WAIT_LATCHED_MS = 2800, SATELLITE_MS = 2200, LATCH_OFF_MS = 1800, LATCH_REMINDER_MS = 4000;
/** The result waveform keeps at most this many levels (one per bucket of the recording). */
export const ENVELOPE_POINTS = 600;

/* The words the capsule may show now: the final result, or live words from a source
   the user trusts (lib/liveText). '' while live = the waveform-only listening state. */
export function shownText(model: Model): string {
  if (model.final) return model.text;
  return model.text && liveTextShown(model.source) ? model.text : '';
}

const BUSY: Phase[] = ['starting', 'recording', 'processing'];
const OUTCOME: ChipKind[] = ['saved', 'kept', 'failed', 'empty', 'unsaved', 'error', 'test'];

/* The session's look follows where its text goes: a ⑦ quick note is a note even in
   input or present mode; an input session in notes mode cannot happen. */
function sessionLook(destination: 'input' | 'notes' | undefined, mode: Mode): Mode {
  if (destination === 'notes') return 'notes';
  if (destination === 'input') return mode === 'notes' ? 'input' : mode;
  return mode;
}

/* A session card in use: still running, or pinned. Switches become badges on it and a
   refused press a pill beside it; neither touches its timers or token. */
function inUse(model: Model) {
  return (model.view === 'note' || model.view === 'live') && (!model.done || model.pinned);
}

function arm(model: Model, ms: number, then: 'hide' | 'collapse'): Model {
  return { ...model, timer: { ms, then }, token: model.token + 1 };
}

function still(model: Model): Model {
  return { ...model, timer: null, token: model.token + 1 };
}

// Pinning belongs to the card on screen: a hidden card is no longer pinned. Its pill goes with it.
function hide(model: Model): Model {
  return { ...still(model), view: 'hidden', chip: null, blockedLater: false, modeLater: null, latchLater: null, lastWait: null, pinned: false, satellite: null };
}

// Any other chip or pill in between ends a run of the same refused press (×N).
function chip(model: Model, kind: ChipKind, mode: Mode, pending = false, text = '', ms = 1700, extra: Pick<Chip, 'title' | 'key' | 'count'> = {}): Model {
  return arm({ ...model, view: 'chip', chip: { kind, mode, pending, text, ...extra }, satellite: null, lastWait: null }, ms, 'hide');
}

function satellite(model: Model, s: Omit<Satellite, 'ms' | 'token'>, ms: number): Model {
  const token = model.satSeq + 1;
  return { ...model, satellite: { ...s, ms, token }, satSeq: token, lastWait: null };
}

/* The card goes and the screen is free: a Baseus light still on is said now (once), else the
   capsule hides. */
function free(model: Model): Model {
  const later = model.latchLater;
  if (!later) return hide(model);
  return chip({ ...model, pinned: false, latchLater: null, modeLater: null }, 'latch', model.mode, false, later.hint, LATCH_REMINDER_MS, { title: later.title });
}

/* A pinned note may stay on screen for good: once its session is over, a Baseus light still on
   is said beside it as a pill instead of waiting for the note to go. */
function pinnedLatch(model: Model): Model {
  const later = model.latchLater;
  if (!later || model.view !== 'note' || !model.pinned || !model.done || isBusy(model.phase)) return model;
  return satellite({ ...model, latchLater: null }, { kind: 'latch', reason: 'latch', title: later.title, hint: later.hint, key: `${later.pen ?? ''}|latch`,
    count: 1, latched: true }, LATCH_REMINDER_MS);
}

/** At most `points` levels, each the mean of its stretch of the recording (pauses stay
    pauses): a long note's later lines show its own end, not the first minute. */
export function bucketEnvelope(values: number[] | undefined, points = ENVELOPE_POINTS): number[] | undefined {
  if (!values) return undefined;
  if (values.length <= points) return values.slice();
  return Array.from({ length: points }, (_, k) => {
    const a = Math.floor((k * values.length) / points), b = Math.max(a + 1, Math.floor(((k + 1) * values.length) / points));
    let sum = 0;
    for (let j = a; j < b; j++) sum += values[j];
    return sum / (b - a);
  });
}

export function reduce(model: Model, event: Event): Model {
  // The guard belongs in the reducer: a newer core event may already be queued in
  // the same React batch even though the last rendered mirror still has an old token.
  if ('expected' in event && event.expected && (model.view !== 'note'
    || event.expected.session !== model.session || event.expected.token !== model.token)) return model;
  switch (event.type) {
    case 'config': {
      const next = { ...model, enabled: event.enabled, onSwitch: event.onSwitch, linger: event.linger };
      if (!event.enabled) return hide(next);
      return !model.enabled && isBusy(model.phase) && !model.done && !model.dismissed
        ? still({ ...next, view: model.sessionMode === 'notes' ? 'note' : 'live' }) : next;
    }
    case 'init':
      return { ...model, mode: event.mode, pending: event.pending, armed: event.armed, phase: event.phase, tool: event.tool };
    case 'snapshot': {
      const { snapshot: s, seen, at } = event;
      let next = { ...model, mode: seen.mode ? model.mode : s.destination, pending: seen.mode ? model.pending : s.pending_mode,
        armed: seen.state || seen.mode ? model.armed : s.armed, tool: seen.tool ? model.tool : s.tool ?? 'laser',
        pens: seen.pens || !s.instances ? model.pens : s.instances.filter((p) => p.present).length };
      if (seen.state) return next;
      // A late-loaded controller can already have a partial, without having received
      // the initial recording event. Restore the session without dropping that text.
      if (s.state.phase === 'processing' && !isBusy(next.phase)) next = reduce(next, { type: 'state', phase: 'starting', destination: s.state.destination, at });
      next = reduce(next, { type: 'state', ...s.state, ownerLabel: s.state.owner_label, at });
      return isBusy(s.state.phase) ? { ...next, text: seen.partial ? model.text : s.live_text ?? '',
        source: seen.partial ? model.source : asSource(s.live_source) } : next;
    }
    case 'mode': {
      const next = { ...model, mode: event.value, pending: event.pending, armed: event.armed, tool: event.tool ?? model.tool, modeLater: null };
      if (!model.enabled || !model.onSwitch) return next;
      // During a session the switch is a badge; a finished, unpinned card yields to the chip.
      if (inUse(model)) return next;
      const target = event.pending ?? event.value;
      // The switch deferred to the end of the session is applied right after it: the session's
      // own outcome (the typed text, a kept / failed / … chip) stays and the switch follows it.
      if (event.source === 'pending' && !event.pending && model.done && model.timer
        && (model.view === 'live' || model.view === 'note' || (model.view === 'chip' && OUTCOME.includes(model.chip!.kind)))) {
        return { ...next, modeLater: target };
      }
      return chip(next, 'mode', target, !!event.pending, '', target === 'notes' && !event.pending ? 3200 : 1800);
    }
    case 'tool': {
      const next = { ...model, tool: event.tool };
      // '切换时显示' off: no tool chip either (the tool still changes).
      if (!model.enabled || !model.onSwitch || model.view === 'note' || model.view === 'live') return next;
      return chip(next, 'tool', 'present', false, '', 1500);
    }
    case 'state': {
      const phase = event.phase;
      const onCard = model.view === 'note' || model.view === 'live';
      let next: Model = { ...model, phase, armed: event.armed ?? model.armed };
      if (phase === 'starting' || phase === 'recording') {
        // A new session follows a quiet phase (or a finished one); a repeat mid-session (whisper
        // boosting began, the microphone came alive, the tail) is the same session, also when its
        // card was dismissed.
        const fresh = !isBusy(model.phase) || model.done;
        const sessionMode = fresh ? sessionLook(event.destination, model.mode) : model.sessionMode;
        // A pinned note carries over to the next note only; an input or present session unpins it.
        // A Baseus light still on stays due: it is said after this session's outcome.
        if (fresh) {
          const wait = model.view === 'chip' && model.chip?.kind === 'wait' && model.timer ? { key: model.chip.key ?? '', count: model.chip.count ?? 1 } : null;
          next = { ...next, session: model.session + 1, text: '', source: null, final: false, done: false, savedAt: null, sessionMode, startedAt: null, stoppedAt: null,
            whisper: false, envelope: undefined, external: undefined, interrupted: false, mic: null, tail: false, unheard: false, ownerLabel: '', modeLater: null,
            lastWait: phase === 'starting' ? wait : null, pinned: sessionMode === 'notes' && model.pinned, dismissed: false };
        }
        // Whisper is a property of the session: a later event may confirm it; an omitted flag keeps it.
        next = { ...next, whisper: event.whisper ?? next.whisper, mic: phase === 'recording' ? event.mic ?? null : null,
          tail: phase === 'recording' && !!event.tail, ownerLabel: event.ownerLabel ?? next.ownerLabel };
        // The press started a recording: no refused press to count on. The latched pen records now
        // (its light is this recording's): no reminder for it.
        if (phase === 'recording') next = { ...next, lastWait: null };
        if (next.latchLater?.pen && next.latchLater.pen === next.ownerLabel) next = { ...next, latchLater: null };
        // The timer counts from the moment the microphone is live (a PV60 warms up first, and it
        // may be slow) and freezes once the stop is pressed (the tail still comes in).
        if (phase === 'recording' && next.mic !== 'warming' && next.mic !== 'slow' && next.startedAt == null) next = { ...next, startedAt: event.at };
        if (next.tail && next.startedAt != null && next.stoppedAt == null) next = { ...next, stoppedAt: event.at };
        if (!model.enabled) return hide(next);
        // Dismissed: stays out of the way. A chip shown over the dismissed card keeps its own timer.
        if (!fresh && !onCard) return model.view === 'chip' ? next : still(next);
        const shown: Model = { ...next, view: sessionMode === 'notes' ? 'note' : 'live', chip: null };
        return !fresh && !model.timer ? shown : still(shown);
      }
      // Leaving the recording: the microphone state is over and the timer freezes. A PV60
      // microphone that never went live heard nothing (never "声音已收到").
      next = { ...next, mic: null, tail: false,
        unheard: model.unheard || (model.phase === 'recording' && (model.mic === 'warming' || model.mic === 'slow')),
        stoppedAt: model.stoppedAt ?? (model.phase === 'recording' && model.startedAt != null ? event.at : null) };
      if (!model.enabled) return next;
      if (phase === 'processing') {
        next = { ...next, whisper: event.whisper ?? model.whisper };
        // Only a card's own timer is stopped: a chip over a dismissed card fades on its timer.
        return model.timer && model.view !== 'chip' ? still(next) : next;
      }
      if (phase === 'error') {
        // Partial words are not a saved note. Only a confirmed result may retain the saved card.
        if (model.view === 'note' && model.final && model.savedAt != null) {
          return model.pinned ? still(next) : arm(next, model.linger * 1000, 'collapse');
        }
        return chip({ ...next, done: true, pinned: false }, 'error', model.mode, false, event.message || '连接异常', 2800);
      }
      // idle / disconnected
      if (model.pinned && model.view === 'note') return pinnedLatch(next);
      // The core died mid-session: never a silent end (a cancel still hides at once).
      if (event.lost && onCard && !model.done) {
        return chip({ ...next, done: true, pinned: false }, 'failed', model.mode, false, event.message || '点声核心意外退出，本段未完成', 3400);
      }
      if (onCard && !model.done) {
        // Refused at the start (OpenLess busy with another app, a routing error, a cancel before
        // the microphone opened): say why instead of folding a card that reads '正在听'. The same
        // press refused again before its chip went counts up (×N).
        if (phase === 'idle' && model.phase === 'starting') {
          const busy = model.satellite?.reason === 'engine_busy' ? model.satellite : null;
          const key = busy?.key ?? 'start';
          const count = busy ? busy.count : model.lastWait?.key === key ? model.lastWait.count + 1 : 1;
          return chip({ ...next, done: true, pinned: false }, 'wait', model.mode, false, busy?.hint ?? (event.message || '这次按键没有开始录音'),
            busy?.latched ? WAIT_LATCHED_MS : WAIT_MS, { title: busy?.title ?? '没有开始录音', key, count });
        }
        return phase === 'disconnected' ? free(next) : arm(next, 1200, 'hide');
      }
      if (phase === 'disconnected' && model.view === 'chip' && model.chip?.kind === 'error') return free(next);
      return next;
    }
    case 'drag': {
      // The double-tap drag lock holds the left button: say so until it is released.
      if (!model.enabled || model.view === 'note' || model.view === 'live') return model;
      return event.locked ? chip(model, 'drag', model.mode, false, event.how ?? 'grab', 15000) : chip(model, 'drop', model.mode, false, '', 1100);
    }
    case 'empty': {
      // Nobody spoke: the recording was cancelled, nothing typed or saved.
      if (!model.enabled) return { ...model, done: true };
      return chip({ ...model, done: true, pinned: false }, 'empty', model.mode, false, '', 1900);
    }
    case 'test': {
      // Never a silent end like a dictation that went missing: it was a test, nothing typed.
      if (!model.enabled) return { ...model, done: true };
      return chip({ ...model, done: true, pinned: false }, 'test', model.mode, false, '', 2600);
    }
    case 'failed': {
      if (!model.enabled) return { ...model, done: true };
      return chip({ ...model, done: true, pinned: false }, 'failed', model.mode, false, event.message || '识别没有完成', 3400);
    }
    case 'elevated': {
      // The window in front runs as administrator and dropped a click / scroll. The core says
      // it once per window; a session card on screen is never interrupted for it (shown after).
      if (!model.enabled) return model;
      if ((model.view === 'note' || model.view === 'live') && !model.done) return { ...model, blockedLater: true };
      if (model.view === 'note' && model.pinned) return { ...model, blockedLater: true };
      return chip({ ...model, blockedLater: false }, 'elevated', model.mode, false, '', 5200);
    }
    case 'refusal': {
      if (!model.enabled) return model;
      const key = `${event.pen ?? ''}|${event.reason}`;
      const title = event.title || '请稍候', hint = event.hint ?? '';
      // A press that began while its last refusal's chip was still up counts on from it.
      const before = model.lastWait?.key === key ? model.lastWait.count : 0;
      // Someone's card is on screen: a pill beside it; that card's text, timer and token stay.
      if (inUse(model)) {
        const again = model.satellite?.kind === 'wait' && model.satellite.key === key;
        return satellite(model, { kind: 'wait', reason: event.reason, title, hint, key, count: again ? model.satellite!.count + 1 : before + 1,
          latched: !!event.latched }, SATELLITE_MS);
      }
      const again = model.view === 'chip' && model.chip?.kind === 'wait' && model.chip.key === key;
      return chip(model, 'wait', model.mode, false, hint, event.latched ? WAIT_LATCHED_MS : WAIT_MS,
        { title, key, count: again ? (model.chip!.count ?? 1) + 1 : before + 1 });
    }
    case 'latch': {
      if (!model.enabled) return model;
      if (event.kind === 'off') {
        // The pen reported its microphone off: no reminder is due any more.
        const title = event.title || 'BS-OH085 笔麦已关闭';
        const next = { ...model, latchLater: null };
        if (inUse(model)) return satellite(next, { kind: 'off', reason: 'latch_off', title, hint: '', key: `${event.pen ?? ''}|off`, count: 1, latched: false }, SATELLITE_MS);
        return chip(next, 'latch_off', model.mode, false, event.hint ?? '', LATCH_OFF_MS, { title });
      }
      const reminder = { title: event.title || 'BS-OH085 笔灯还亮着', hint: event.hint ?? '', pen: event.pen };
      // Said once the recording's own outcome (result card, outcome chip) has gone, or beside a
      // pinned note whose session is over.
      if (inUse(model) || (model.view !== 'hidden' && model.timer)) return pinnedLatch({ ...model, latchLater: reminder });
      return chip(model, 'latch', model.mode, false, reminder.hint, LATCH_REMINDER_MS, { title: reminder.title });
    }
    case 'pens':
      return model.pens === event.count ? model : { ...model, pens: event.count };
    case 'partial': {
      // Ignore retired preview sources; only the selected recognizer can update the text.
      if (model.final) return model;
      const current = { text: model.text, source: model.source };
      const live = nextLive(current, event.text, event.source);
      return live === current ? model : { ...model, ...live };
    }
    case 'result': {
      if (!model.enabled) return { ...model, done: true };
      if (event.skipped) return chip({ ...model, done: true, pinned: false }, 'empty', 'notes', false, 'skipped', 1900);
      // Nothing recognised, so nothing typed: never "已输入到光标处". (An external app's empty text means handed over.)
      if (event.empty && !event.external && event.destination !== 'notes') {
        return chip({ ...model, done: true, pinned: false }, 'empty', model.mode, false, 'unrecognized', 1900);
      }
      // The note could not be written: never "已保存". The text is kept in the main window.
      if (event.noteError && event.destination === 'notes') {
        return chip({ ...model, done: true, pinned: false, text: event.text, final: true, savedAt: null }, 'unsaved', 'notes', false, '', 4200);
      }
      const next = { ...model, done: true, text: event.text, final: true, savedAt: event.at, envelope: bucketEnvelope(event.envelope), external: event.external,
        interrupted: !!event.interrupted };
      if (event.notTyped && event.destination !== 'notes') {
        // Never "已输入到光标处": the text did not arrive. It is kept (clipboard, main window).
        // Chip text '<copied|>:<reason>' (reason: the result's not_typed, e.g. 'elevated').
        return chip({ ...next, blockedLater: false }, 'kept', model.mode, false, (event.copied ? 'copied' : '') + ':' + event.notTyped, 6000);
      }
      if (event.destination === 'notes') {
        if (model.view !== 'note') return savedChip(next, 1600);
        return model.pinned ? still(next) : arm(next, model.linger * 1000, 'collapse');
      }
      return model.view === 'hidden' ? next : arm({ ...next, view: 'live' }, 1600, 'hide');
    }
    case 'timeout': {
      if (event.token !== model.token || !model.timer) return model;
      if (model.pinned && model.view === 'note') return still(model);
      if (model.timer.then === 'collapse') return savedChip(model, 1300);
      // What waited for the outcome to go: an administrator window, the deferred switch, a Baseus light.
      if (model.blockedLater) return chip({ ...model, blockedLater: false }, 'elevated', model.mode, false, '', 5200);
      if (model.modeLater) return chip({ ...model, modeLater: null }, 'mode', model.modeLater, false, '', model.modeLater === 'notes' ? 3200 : 1800);
      return free(model);
    }
    case 'satellite_timeout':
      return model.satellite?.token === event.token ? { ...model, satellite: null } : model;
    case 'pin': {
      // Only the note card has a pin (a stale button of a card fading out has none).
      if (model.view !== 'note') return model;
      const pinned = event.value ?? !model.pinned;
      if (pinned === model.pinned) return model;
      const next = { ...model, pinned };
      // Unpinned: a saved note collapses, a session still running stays, an interrupted one goes.
      // Pinned (it may stay for good): a Baseus light still on is said beside it now.
      return pinned ? pinnedLatch(still(next)) : model.done ? arm(next, model.linger * 1000, 'collapse') : isBusy(model.phase) ? next : arm(next, 1200, 'hide');
    }
    case 'dismiss':
      // An administrator-window notice held back for the card is said now (once per window), and
      // so is a Baseus light still on.
      if (model.done && model.blockedLater) return chip({ ...model, pinned: false, dismissed: true, blockedLater: false }, 'elevated', model.mode, false, '', 5200);
      return free({ ...model, pinned: false, dismissed: true });
  }
}

/** The note is saved; one whose recognition broke off says so, and stays long enough to be read. */
function savedChip(model: Model, ms: number) {
  return chip(model, 'saved', 'notes', false, model.interrupted ? 'interrupted' : '', model.interrupted ? 4200 : ms);
}

export function isBusy(phase: Phase) {
  return BUSY.includes(phase);
}
