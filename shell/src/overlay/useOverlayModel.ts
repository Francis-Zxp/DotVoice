/* One controller interprets core events and owns timers. Mirrors only render its
   sequenced snapshot and send explicit user actions back to that controller. */
import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { call, onCore, onOverlay, shell } from '../lib/bridge';
import { isAccurate } from '../lib/liveText';
import { pushLevel } from '../lib/store';
import type { MicState, OverlayEnvelope, OverlayLayout, PenInstance, Snapshot } from '../lib/types';
import { coreExitChip } from './copy';
import { initial, reduce, type Model } from './machine';

/** session: the card's session (Model.session), token: its timer token, as the clicked screen showed them. */
interface Action { type: 'pin' | 'dismiss'; value?: boolean; session: number; token: number }

const micState = (value: unknown): MicState | undefined => (value === 'warming' || value === 'live' || value === 'slow' ? value : undefined);
/** 'instances' events carry the list (or { instances }); the owner's name shows from two pens on. */
const presentPens = (data: any): number => (Array.isArray(data) ? data : data?.instances ?? []).filter((p: PenInstance) => p?.present).length;

/** ms until a capsule that is not in use asks again whether it still is not. */
export const ASK_AGAIN_MS = [250, 500, 1000, 2000, 4000, 8000];

/** The page's layout: as an event says it, else as asked. A capsule not in use draws nothing at all,
    so that answer is never taken for good: asked a moment too early at the start, with the event
    that followed it lost, the capsule stayed blank until the next start (0.14.14). */
export function watchLayout(take: (layout: OverlayLayout) => void): () => void {
  let cancelled = false, told = 0, timer = 0;
  let stop = () => {};
  const ask = async (tries: number) => {
    const before = told;
    const current = await shell.overlayLayout().catch(() => undefined);
    // An event that came meanwhile is newer than this answer, and what it says is certain.
    if (cancelled || before !== told) return;
    if (current) take(current);
    if (!current?.active && tries < ASK_AGAIN_MS.length) timer = window.setTimeout(() => void ask(tries + 1), ASK_AGAIN_MS[tries]);
  };
  const load = async () => {
    stop = await onOverlay<OverlayLayout>('layout', data => {
      told++;
      if (!cancelled) take(data);
    });
    if (cancelled) { stop(); return; }
    await ask(0);
  };
  void load().catch(console.error);
  return () => { cancelled = true; clearTimeout(timer); stop(); };
}

export function useOverlayModel(applyAppearance: (prefs: Snapshot['prefs']) => void) {
  const [layout, setLayout] = useState<OverlayLayout | null>(null);
  const [owned, dispatch] = useReducer(reduce, initial);
  const [mirrored, setMirrored] = useState(initial);
  const sequence = useRef(-1);
  const publishing = useRef(Promise.resolve());
  const startupEvents = useRef<[string, any][]>([]);
  const stateRevision = useRef(0);
  const snapshotGeneration = useRef(0);
  const usedStartupCache = useRef(false);
  const controller = layout?.controller;

  useEffect(() => watchLayout(setLayout), []);

  useEffect(() => {
    if (controller == null) return;
    let cancelled = false;
    let stop = () => {};
    const load = async () => {
      if (controller) {
        stop = await onOverlay<Action>('action', action => {
          if (cancelled) return;
          const expected = { session: action.session, token: action.token };
          if (action.type === 'pin' && typeof action.value === 'boolean') dispatch({ type: 'pin', value: action.value, expected });
          else if (action.type === 'dismiss') dispatch({ type: 'dismiss', expected });
        });
      } else {
        const accept = (envelope: OverlayEnvelope<Model> | null | undefined) => {
          if (!cancelled && envelope && envelope.seq > sequence.current) {
            sequence.current = envelope.seq;
            setMirrored(envelope.model);
          }
        };
        stop = await onOverlay<OverlayEnvelope<Model>>('model', accept);
        if (!cancelled) accept(await shell.overlaySnapshot<Model>());
      }
      if (cancelled) stop();
    };
    void load().catch(console.error);
    return () => { cancelled = true; stop(); };
  }, [controller]);

  useEffect(() => {
    let cancelled = false, tries = 0, retry = 0, receivedPrefs = false, coreDown = false;
    const generation = ++snapshotGeneration.current;
    const stale = () => cancelled || generation !== snapshotGeneration.current;
    const seen = { mode: false, state: false, tool: false, partial: false, pens: false };
    const applyPrefs = (prefs: Snapshot['prefs']) => {
      applyAppearance(prefs);
      if (controller) dispatch({ type: 'config', enabled: prefs.overlay.enabled, onSwitch: prefs.overlay.on_switch, linger: prefs.overlay.linger_seconds });
      if (prefs.overlay.enabled) void shell.overlayShow(); else void shell.overlayHide();
    };
    const init = (s: Snapshot) => {
      applyPrefs(s.prefs);
      if (!controller) return;
      dispatch({ type: 'snapshot', snapshot: s, seen: { mode: false, state: false, tool: false, partial: false }, at: Date.now() });
    };
    const receive = (event: string, data: any) => {
      if (cancelled) return;
      // Layout arrives asynchronously; a key pressed meanwhile still needs its feedback.
      if (controller == null) { if (event !== 'level') startupEvents.current.push([event, data]); return; }
      const at = Date.now();
      if (event === 'level') { pushLevel(data); return; }
      if (event === 'ready') {
        // A complete ready snapshot supersedes this poll, including its pending retries.
        snapshotGeneration.current++;
        clearTimeout(retry);
        stateRevision.current++; coreDown = false; receivedPrefs = true; init(data);
        Object.assign(seen, { mode: true, state: true, tool: true, partial: true, pens: true });
        return;
      }
      if (event === 'prefs') { receivedPrefs = true; applyPrefs(data); return; }
      if (!controller) return;
      if (event === 'mode') seen.mode = true;
      if (event === 'tool' || event === 'mode' && data.tool) seen.tool = true;
      if (['core_exit', 'state', 'empty', 'session_failed', 'result'].includes(event)) { stateRevision.current++; seen.state = true; }
      if (event === 'partial' && isAccurate(data.source)) seen.partial = true;
      if (event === 'instances') seen.pens = true;
      if (event === 'mode') dispatch({ type: 'mode', value: data.value, pending: data.pending, armed: data.armed, source: data.source, tool: data.tool });
      else if (event === 'tool') dispatch({ type: 'tool', tool: data.tool });
      else if (event === 'core_exit') { coreDown = true; dispatch({ type: 'state', phase: 'disconnected', at, lost: true, message: coreExitChip(data) }); }
      else if (event === 'state') dispatch({ type: 'state', phase: data.phase, armed: data.armed, message: data.message, at, destination: data.destination,
        whisper: typeof data.whisper === 'boolean' ? data.whisper : undefined, mic: micState(data.mic), tail: !!data.tail,
        ownerLabel: typeof data.owner_label === 'string' ? data.owner_label : undefined });
      else if (event === 'refusal') dispatch({ type: 'refusal', reason: String(data?.reason ?? ''), title: String(data?.title ?? ''), hint: String(data?.hint ?? ''),
        pen: data?.pen_label ? String(data.pen_label) : undefined, latched: !!data?.latched, quiet: !!data?.quiet });
      else if (event === 'latch' && (data?.kind === 'reminder' || data?.kind === 'off')) dispatch({ type: 'latch', kind: data.kind, title: String(data.title ?? ''),
        hint: data.hint ? String(data.hint) : undefined, pen: data.pen_label ? String(data.pen_label) : undefined });
      else if (event === 'instances') dispatch({ type: 'pens', count: presentPens(data) });
      else if (event === 'drag') dispatch({ type: 'drag', locked: !!data.locked, how: data.how });
      else if (event === 'empty') dispatch({ type: 'empty' });
      else if (event === 'session_failed') dispatch({ type: 'failed', message: String(data?.message ?? '') });
      else if (event === 'wizard_result' && !data?.error) dispatch({ type: 'test' });
      else if (event === 'elevated') dispatch({ type: 'elevated' });
      else if (event === 'partial') dispatch({ type: 'partial', text: String(data.text ?? ''), source: data.source });
      else if (event === 'result') dispatch({ type: 'result', destination: data.destination, text: data.text, at: at / 1000, skipped: !!data.note_skipped,
        empty: !!data.empty_text, noteError: !!data.note_error, envelope: data.envelope, external: data.external ? String(data.app || '对方软件') : undefined, notTyped: data.not_typed ? String(data.not_typed) : undefined, copied: !!data.copied, interrupted: !!data.interrupted });
    };
    const stop = onCore(receive);
    if (controller == null) return () => { cancelled = true; stop(); };
    startupEvents.current.splice(0).forEach(([event, data]) => receive(event, data));
    let saidDown = false;
    const load = async () => {
      if (tries) {
        Object.assign(seen, { mode: false, state: false, tool: false, partial: false, pens: false });
        receivedPrefs = false;
      }
      await stop.ready;  // an event sent before the listener existed would be lost
      if (stale()) return;
      let snapshot: Snapshot | undefined;
      let failed = false;
      try { snapshot = await call<Snapshot>('snapshot'); } catch {
        if (stale()) return;
        failed = true;
        if (!stateRevision.current && !usedStartupCache.current) {
          usedStartupCache.current = true;
          const cached = await shell.ready().catch(() => undefined);
          if (!stateRevision.current) snapshot = cached;
        }
      }
      if (stale()) return;
      if (!failed) stateRevision.current++;
      if (snapshot) {
        // Merge only fields for which no newer event arrived while this request was pending.
        if (!receivedPrefs) applyPrefs(snapshot.prefs);
        if (controller) dispatch({ type: 'snapshot', snapshot, seen: { ...seen }, at: Date.now() });
        if (!failed) return;
      }
      // Loaded after the core went down (its core_exit went to nobody): the shell still knows why.
      // The phase says so (never a stale one); the next ready snapshot restores it.
      const revision = stateRevision.current;
      if (controller && !saidDown && !seen.state) {
        const status = await shell.status().catch(() => undefined);
        if (stale()) return;
        if (revision === stateRevision.current && status && !status.running && status.down?.message) {
          saidDown = true;
          dispatch({ type: 'state', phase: 'disconnected', at: Date.now(), message: status.down.message });
        }
      }
      if (controller && revision === stateRevision.current && !coreDown && !saidDown) dispatch({ type: 'state', phase: 'error', at: Date.now(),
        message: tries < 59 ? '点声核心连接异常，正在重试…' : '点声核心连接异常，请稍后重试' });
      if (++tries < 60) retry = window.setTimeout(load, 1000);
    };
    void load();
    return () => { cancelled = true; stop(); clearTimeout(retry); };
  }, [controller, applyAppearance]);

  useEffect(() => {
    if (!controller) return;
    publishing.current = publishing.current.then(async () => { await shell.overlayPublish(owned); }).catch(console.error);
  }, [controller, owned]);

  useEffect(() => {
    if (!controller || !owned.timer) return;
    const token = owned.token;
    const timer = window.setTimeout(() => dispatch({ type: 'timeout', token }), owned.timer.ms);
    return () => clearTimeout(timer);
  }, [controller, owned.token, owned.timer]);

  // The pill beside a session card keeps its own clock: the card's timer and token never move for it.
  const pill = owned.satellite;
  useEffect(() => {
    if (!controller || !pill) return;
    const timer = window.setTimeout(() => dispatch({ type: 'satellite_timeout', token: pill.token }), pill.ms);
    return () => clearTimeout(timer);
  }, [controller, pill?.token, pill?.ms]);  // eslint-disable-line react-hooks/exhaustive-deps

  const model = controller ? owned : mirrored;
  const action = useCallback((type: Action['type']) => {
    const value = type === 'pin' ? !model.pinned : undefined;
    // Like a mirror's: a click on a card that has meanwhile changed (or is fading out) is dropped.
    // A PV60 microphone going live meanwhile is the same card: the click still counts.
    const expected = { session: model.session, token: model.token };
    if (controller) dispatch(type === 'pin' ? { type, value, expected } : { type, expected });
    else void shell.overlayAction({ type, value, ...expected });
  }, [controller, model.pinned, model.session, model.token]);
  return { model, layout, action };
}
