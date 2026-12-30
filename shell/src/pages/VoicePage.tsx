import { AnimatePresence, motion } from 'motion/react';
import {
  ArrowDown, ArrowUpRight, Check, Copy, Loader2, Mic, MicOff, NotebookPen, Pause, RotateCcw, ShieldAlert, Sparkles, Square, Unplug, X,
} from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { MODE_ICON } from '../components/Chrome';
import { Empty, Glass, LiquidSurface, spring, StateMark, Tip, useHour, useMedia, useReducedMotion } from '../components/ui';
import { LENS } from '../lib/liquidGlass';
import { VoiceScore, type ScoreStage } from '../components/VoiceScore';
import { shell } from '../lib/bridge';
import { describedModel, latencyLine, micPhase, recordingModel, recordKey, stopHint } from '../lib/devices';
import { handedTo } from '../lib/engine';
import { clock, dayLabel, timer } from '../lib/format';
import { visibleLiveText } from '../lib/liveText';
import { act, levels, MODE_INFO, TOOL_INFO, useStore } from '../lib/store';
import type { Mode, Phase, Result } from '../lib/types';
import { LiveWave } from '../overlay/LiveWave';

function greeting() {
  const h = new Date().getHours();
  return h < 5 ? '夜深了' : h < 11 ? '早上好' : h < 13 ? '中午好' : h < 18 ? '下午好' : '晚上好';
}

/* Time since `since` (ms, from the store, so leaving the page and coming back keeps counting
   and the first frame never uses an old start); 0 while not running. */
function useElapsed(running: boolean, since: number | null) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => tick((n) => n + 1), 250);
    return () => clearInterval(t);
  }, [running]);
  return running && since != null ? Math.max(0, Date.now() - since) : 0;
}

/* Why a dictation did not (all) reach its window, in a few words. */
const NOT_TYPED: Partial<Record<NonNullable<Result['not_typed']>, string>> = {
  elevated: '没能输入到管理员窗口', moved: '没有输入 · 窗口已切走', switched: '只输入了一部分', partial: '只输入了一部分',
  interrupted: '识别中断，没有输入', own: '没有输入 · 点声窗口在最前面',
};

/* A PV60 microphone still opening (core 0.12 state.mic, lib/devices micPhase): not listening yet,
   and said so; a stop pressed before it went live is the tail with nothing heard. */
type MicPhase = ReturnType<typeof micPhase>;

/** `onNotes`: show the notes page, with one note when it was clicked. */
export function VoicePage({ onNotes }: { onNotes?: (id?: string) => void }) {
  useHour();
  const state = useStore((s) => s.state);
  const mode = useStore((s) => s.mode);
  const result = useStore((s) => s.result);
  const liveText = useStore((s) => s.liveText);
  const liveSource = useStore((s) => s.liveSource);
  const bindings = useStore((s) => s.bindings);
  const selected = useStore((s) => s.selected);
  const devices = useStore((s) => s.devices);
  const engine = useStore((s) => s.engine);
  const coreDown = useStore((s) => s.coreDown);
  const restarting = useStore((s) => s.coreRestarting);
  const narrow = useMedia('(max-width: 1000px)');
  const short = useMedia('(max-height: 700px)');
  const phase = state.phase;
  const reduced = useReducedMotion();
  const mic = micPhase(state);
  const listening = phase === 'recording' && !mic;
  const thinking = phase === 'processing' || phase === 'starting' || !!mic;
  const present = devices.filter((d) => d.present).map((d) => d.id);
  // The pen plugged in is the one described (an older preference never names another pen's keys).
  const described = describedModel(present, selected);
  const toggleKey = bindings?.devices?.[described]?.toggle_mode?.label;
  // A ⑦ quick note is a note even in input / present mode.
  const look: Mode = (listening || thinking) && state.destination === 'notes' ? 'notes' : mode;
  // Until the recognizer streams words, keep the sound visualization visible.
  const live = visibleLiveText(liveText, liveSource);
  const waveOnly = (listening || thinking) && !live;

  let stage: ScoreStage = 'idle';
  // The Hanvon PV60 has a voice key and no ⑦ (a switch key shows only once one is bound); with
  // both receivers plugged in both keys are named.
  const pv60 = described === 'pv60';
  const recordKeyText = recordKey(present, selected);
  // Bindings loaded: only a bound switch key is named (a cleared ⑦ says nothing).
  const switchKey = bindings ? (toggleKey ?? '') : (pv60 ? '' : '长按 ⑦');
  let text = `${greeting()}。\n${switchKey ? `${switchKey} 切换模式，${narrow ? '\n' : ''}` : ''}按 ${recordKeyText} 开始说话。`;
  if (listening) { stage = 'listening'; text = live; }
  else if (thinking) { stage = live ? 'thinking' : 'idle'; text = live || '声音已收到，正在识别…'; }
  else if (result && phase === 'idle') {
    stage = 'answer';
    text = result.external ? `${handedTo(result.app)}。\n文字由它直接输入到光标处。`
      : result.text?.trim() ? result.text.trim() : '本次没有识别到文字。';
  }
  else if (state.waiting === 'pen') text = `还没有插入翻页笔。\n插上接收器，${narrow ? '\n' : ''}就能按笔上的 ${recordKeyText} 说话。`;
  else if (phase === 'disconnected') text = `${greeting()}。\n启用语音后，${narrow ? '\n' : ''}按笔上的 ${recordKeyText} 开始说话。`;
  // The core's own reason (OpenLess not reachable, a key missing): the core keeps retrying by
  // itself while voice stays on. An exited core is said by the banner and restarted from here.
  else if (phase === 'error') {
    text = coreDown ? (restarting ? '点声核心正在自动重启。\n稍等几秒就能继续说话。' : '点声核心已退出。\n点下方按钮重新启动核心。')
      : `语音引擎没有接通。\n${engine.error || state.message || '保持启用时会自动重连。'}`;
  }

  const transcript = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const previousPhase = useRef(phase);
  const [showLatest, setShowLatest] = useState(false);
  const [waveWidth, setWaveWidth] = useState(420);
  useLayoutEffect(() => {
    const el = content.current;
    if (!el) return;
    const measure = () => setWaveWidth(Math.round(Math.max(180, Math.min(560, el.clientWidth))));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const goLatest = () => {
    following.current = true;
    setShowLatest(false);
    if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  };
  useLayoutEffect(() => {
    if (phase !== previousPhase.current && (phase === 'starting' || phase === 'recording')) goLatest();
    previousPhase.current = phase;
    if (following.current) goLatest();
  }, [text, phase]);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(() => {
      // Wrapping, window resize and the result card can change the viewport
      // without adding characters. Preserve the reader's explicit scroll-up.
      if (following.current && transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight;
    });
    if (transcript.current) observer.observe(transcript.current);
    if (content.current) observer.observe(content.current);
    return () => observer.disconnect();
  }, []);

  return (
    <div className="grid h-full min-h-0 gap-4" style={{ gridTemplateColumns: `minmax(0,1fr) ${narrow ? 244 : 296}px` }}>
      <section className={`stage glass mode-${look}`} data-listening={listening} aria-label="语音">
        <span className="stage-glow" aria-hidden="true" />
        <span className="stage-flood" aria-hidden="true" />
        <header className={`flex items-center justify-between gap-3 ${narrow ? 'px-6 pt-5' : 'px-8 pt-7'}`}>
          <StatusLine result={result} />
          <ModePill mode={look} onColor={listening} />
        </header>
        <div className="relative flex min-h-0 flex-1 flex-col">
          <div ref={transcript} className={`voice-transcript scroll min-h-0 flex-1 pb-4 pt-6 ${narrow ? 'px-6' : 'px-8'}`}
            role="region" aria-label="语音转写正文" tabIndex={0}
            onScroll={(event) => {
              const el = event.currentTarget;
              following.current = el.scrollHeight - el.clientHeight - el.scrollTop < 48;
              setShowLatest(!following.current);
            }}>
            <div ref={content}>
              {waveOnly ? (
                <WaveOnly phase={phase} mic={mic} tail={!!state.tail} width={waveWidth} size={narrow ? 25 : 30} reduced={reduced} tone={look} />
              ) : (
                <VoiceScore text={text} stage={stage} envelope={stage === 'answer' ? result?.envelope : null}
                  size={narrow ? 25 : 30} onColor={listening} reduced={reduced} dim={stage === 'idle' ? 1 : 0} />
              )}
            </div>
          </div>
          <AnimatePresence>
            {showLatest && (
              <LiquidSurface as="button" lens={LENS.pill30} key="latest" className="btn btn-sm transcript-latest" onClick={goLatest}
                initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 8 }} transition={spring.snappy}>
                <ArrowDown size={14} />回到最新
              </LiquidSurface>
            )}
          </AnimatePresence>
        </div>
        <AnimatePresence>
          {stage === 'answer' && result && <ResultCard key="result" result={result} />}
        </AnimatePresence>
        <Controls listening={listening} mic={mic} narrow={narrow} reduced={reduced} recordKey={recordKeyText} />
      </section>
      <aside className="flex min-h-0 flex-col gap-4">
        <ModeCard compact={short} />
        <RecentNotes onOpen={onNotes} />
      </aside>
    </div>
  );
}

function StatusLine({ result }: { result: Result | null }) {
  const state = useStore((s) => s.state);
  const phase = state.phase;
  const whisper = !!state.whisper;
  const engine = useStore((s) => s.engine);
  const coreDown = useStore((s) => s.coreDown);
  const micAt = useStore((s) => s.micAt);
  const phaseAt = useStore((s) => s.phaseAt);
  const mic = micPhase(state);
  // Who is talking, once two or more pens are online (the capsule shows the same name).
  const pens = useStore((s) => s.instances.filter((p) => p.present).length);
  const owner = pens >= 2 && phase === 'recording' && state.owner_label ? state.owner_label : '';
  const handed = result?.external ? handedTo(result.app)
    : result?.not_typed ? NOT_TYPED[result.not_typed] ?? '文字没能输入'
    : engine.kind === 'openless' ? '已交给 OpenLess 输入' : `已输入 · ${engine.label}`;
  // Same words as the result card: no check mark for a result that saved or typed nothing.
  const outcome = result?.destination === 'notes'
    ? (result.note_skipped ? <><MicOff size={14} />未保存 · 没有识别到内容</>
      : result.note_error ? <><i className="dot" data-tone="bad" />笔记未能保存</>
      : result.interrupted ? <><Unplug size={14} />识别中断 · 只保存了一部分</> : <><Check size={14} />已保存为笔记</>)
    : result?.empty_text ? <><MicOff size={14} />没有识别出文字</>
    : <>{result?.not_typed ? <ShieldAlert size={14} /> : <Check size={14} />}{handed}</>;
  const listening = phase === 'recording' && !mic;
  // The recording time counts from the moment the microphone is live (a PV60 warms up first).
  const elapsed = useElapsed(listening && !state.tail, micAt);
  const thinkElapsed = useElapsed(phase === 'processing', phaseAt);
  const reason = phase === 'error' ? (coreDown || engine.error || state.message || '') : '';
  const waiting = state.waiting === 'pen';
  const key = waiting ? 'waiting' : mic ? mic : listening ? (state.tail ? 'tail' : 'listen') : phase === 'idle' && result ? 'result' : phase;
  // The stop pressed while the microphone was still opening: the tail, no "press again" any more.
  const content = mic === 'unheard' ? <><Loader2 size={14} className="animate-spin" />正在收尾…</>
    : mic ? <><Loader2 size={14} className="animate-spin" />{mic === 'slow' ? '麦克风还在打开' : '开麦中…'}</>
    : listening ? <><StateMark state="recording" onColor />{state.tail ? '正在收尾…' : <>正在听<span className="num opacity-80">{timer(elapsed)}</span></>}</>
    : phase === 'processing' ? <><Loader2 size={14} className="animate-spin" />正在想<span className="num opacity-60">{(thinkElapsed / 1000).toFixed(1)} 秒</span></>
    : phase === 'starting' ? <><Loader2 size={14} className="animate-spin" />正在接入</>
    : result && phase === 'idle' ? outcome
    : waiting ? <><StateMark state="offline" />等待插入翻页笔</>
    : phase === 'disconnected' ? <><StateMark state="connected" />已暂停</>
    : phase === 'error' ? <span className="flex items-center gap-2" title={reason} data-error-reason={reason || undefined}><StateMark state="error" />连接异常</span>
    : <><StateMark state="ready" />等你说话</>;
  return (
    <span className="flex min-w-0 items-center gap-2 text-[13px] font-semibold">
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span key={key} className="flex items-center gap-2" initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: .2 }}>
          {content}
        </motion.span>
      </AnimatePresence>
      {owner && <span className="chip" data-owner style={listening ? { background: 'rgba(255,255,255,.2)', color: '#fff' } : undefined}>{owner}</span>}
      {whisper && (listening || phase === 'processing') && (
        <Tip text="轻声 / 气声增强已开启：提高收音增益、放宽静音判定">
          <span className="chip" style={listening ? { background: 'rgba(255,255,255,.2)', color: '#fff' } : undefined}><Sparkles size={12} />气声增强</span>
        </Tip>
      )}
    </span>
  );
}

/* The voice line remains visible until live words or the final result arrive. A PV60 microphone
   still opening shows no listening line yet (and says so honestly when it is slow); the tail is
   the last words still coming in after the stop - or, stopped before the microphone went live,
   nothing heard (never the "press again" hint the user has just followed). */
function WaveOnly({ phase, mic, tail, width, size, reduced, tone }: {
  phase: Phase; mic: MicPhase; tail: boolean; width: number; size: number; reduced: boolean; tone: Mode;
}) {
  const listening = phase === 'recording' && !mic;
  const title = mic === 'unheard' ? '正在收尾…' : mic === 'slow' ? '麦克风还在打开' : mic ? '开麦中…' : listening ? (tail ? '正在收尾…' : '正在听')
    : phase === 'processing' ? '正在识别…' : '正在接入…';
  const hint = mic === 'unheard' ? '还没收到笔的声音，马上结束'
    : mic === 'slow' ? '还没收到笔的声音。没反应就再按一次语音键结束，然后重新开始'
    : mic ? '响提示音后再开口' : listening ? (tail ? '最后几个字正在收进来，马上识别' : '说完显示文字')
    : phase === 'processing' ? '声音已收到，马上显示文字' : '开头的声音已暂存';
  return (
    <div className="pt-1" data-wave-only data-mic={phase === 'recording' ? mic ?? 'live' : undefined}>
      <LiveWave width={width} height={Math.round(size * 2.6)} state={listening ? 'listening' : phase === 'processing' ? 'thinking' : 'idle'}
        onColor={listening} tone={`${tone}-${listening}`} reduced={reduced} />
      <div className="mt-3" style={{ fontFamily: 'var(--font-display)', fontSize: size, fontWeight: 450, lineHeight: 1.3 }}>{title}</div>
      <div className="mt-2 text-[13px] leading-relaxed" style={{ opacity: .74 }}>{hint}</div>
    </div>
  );
}

function ModePill({ mode, onColor }: { mode: Mode; onColor: boolean }) {
  const Icon = MODE_ICON[mode];
  const tool = useStore((s) => s.tool);
  const pending = useStore((s) => s.pendingMode);
  return (
    <span className="chip shrink-0" style={onColor ? { background: 'rgba(255,255,255,.2)', color: '#fff' } : { color: 'var(--mode-text)', background: 'color-mix(in srgb, var(--mode) 10%, transparent)' }}>
      <Icon size={13} />{MODE_INFO[mode].long}{mode === 'present' ? ` · ${TOOL_INFO[tool]}` : ''}
      {pending && <span className="opacity-70">→ {MODE_INFO[pending].label}</span>}
    </span>
  );
}

function Controls({ listening, mic, narrow, reduced, recordKey }: {
  listening: boolean; mic: MicPhase; narrow: boolean; reduced: boolean; recordKey: string;
}) {
  const state = useStore((s) => s.state);
  const phase = state.phase;
  const instances = useStore((s) => s.instances);
  const selected = useStore((s) => s.selected);
  const mode = useStore((s) => s.mode);
  const coreDown = useStore((s) => s.coreDown);
  const restarting = useStore((s) => s.coreRestarting);
  const usage = useStore((s) => s.usage);
  const notify = useStore((s) => s.notify);
  const engine = useStore((s) => s.engine);
  const waiting = useStore((s) => s.state.waiting === 'pen');
  const keeps = engine.external && engine.discards === false;
  const busy = ['starting', 'recording', 'processing'].includes(phase);
  const ring = useRef<HTMLSpanElement>(null);
  // An exited core cannot be armed: the orb restarts it (or waits while the shell restarts it).
  const down = phase === 'error' && !!coreDown;
  const config = down
    ? (restarting ? { icon: Loader2, label: '正在重启核心…', action: '', tone: 'calm' } : { icon: RotateCcw, label: '重新启动核心', action: 'restart', tone: 'brand' })
    : {
      // On already, only without a pen: the one thing left to do here is to switch it off.
      disconnected: waiting ? { icon: Pause, label: '暂停语音', action: 'disarm', tone: 'calm' } : { icon: Mic, label: '启用语音', action: 'arm', tone: 'brand' },
      idle: { icon: Pause, label: '暂停语音', action: 'disarm', tone: 'calm' },
      starting: { icon: Loader2, label: '正在接入', action: '', tone: 'calm' },
      // A microphone still opening (or stopped before it went live) is not listening: no coloured stage to sit on.
      recording: mic ? { icon: Square, label: '结束', action: 'stop', tone: 'calm' } : { icon: Square, label: '说完了', action: 'stop', tone: 'onColor' },
      processing: { icon: Loader2, label: '正在识别', action: '', tone: 'calm' },
      // The core reconnects by itself every few seconds; this tries at once.
      error: { icon: RotateCcw, label: '立即重试', action: 'arm', tone: 'brand' },
    }[phase];
  const Icon = config.icon;
  async function press() {
    if (config.action === 'restart') {
      try { await shell.restartCore(); } catch (error) { notify(String((error as Error)?.message ?? error) || '点声核心没能启动', 'error'); }
    } else if (config.action) act('action', { action: config.action });
  }
  // How this recording ends follows the pen that records (a PV60 press while BS-OH085 is the model
  // the pages describe still says 语音键); a Baseus ⑦ quick note ends with ⑦.
  const recorder = recordingModel(state, instances, selected);
  const stop = stopHint(recorder, recorder === 'baseus' && state.destination === 'notes' && mode !== 'notes');
  const latency = phase === 'idle' || phase === 'disconnected' ? latencyLine(usage?.recent_sessions) : '';
  // The ring breathes with the measured volume while listening (no React renders); still
  // under reduced motion.
  useEffect(() => {
    if (!listening || reduced) { if (ring.current) ring.current.style.transform = ''; return; }
    return levels.subscribe((level) => {
      if (ring.current) ring.current.style.transform = `scale(${1 + Math.min(.32, Math.sqrt(Math.max(0, level)) * .9)})`;
    });
  }, [listening, reduced]);
  return (
    <footer className={`grid items-end pb-6 pt-2 ${narrow ? 'px-6' : 'px-8'}`} style={{ gridTemplateColumns: '1fr auto 1fr' }}>
      <div>
        <AnimatePresence>
          {busy && (
            <motion.button key="cancel" className="btn btn-ghost btn-sm" style={listening ? { color: 'rgba(255,255,255,.88)' } : undefined}
              initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -6 }} transition={spring.snappy}
              // Another app that cannot throw a dictation away only stops: what it heard is still typed.
              title={keeps ? `${engine.label}没有取消功能：结束后它仍会输入已经听到的话` : undefined}
              onClick={() => act('action', { action: 'cancel' })}><X size={14} />{keeps ? '结束本段' : '取消本段'}</motion.button>
          )}
        </AnimatePresence>
      </div>
      <div className="orb-wrap flex flex-col items-center gap-2" data-listening={listening} data-tone={config.tone === 'brand' ? 'invite' : undefined}>
        <div className="relative">
          <span ref={ring} className="orb-ring" aria-hidden="true" />
          <button disabled={!config.action} onClick={press}
            aria-label={config.label} className="orb-btn" data-tone={config.tone === 'brand' ? undefined : config.tone}>
            <AnimatePresence mode="popLayout" initial={false}>
              <motion.span key={down ? 'down' : phase} className="relative z-[1] grid place-items-center"
                initial={{ opacity: 0, scale: .6, rotate: -20 }} animate={{ opacity: 1, scale: 1, rotate: 0 }} exit={{ opacity: 0, scale: .6 }} transition={spring.snappy}>
                <Icon size={phase === 'recording' ? 20 : 24} className={config.icon === Loader2 ? 'animate-spin' : ''} fill={phase === 'recording' ? 'currentColor' : 'none'} />
              </motion.span>
            </AnimatePresence>
          </button>
        </div>
        <span className="text-[12px] font-semibold" style={{ opacity: listening ? .88 : .62 }}>{config.label}</span>
      </div>
      <div className="text-right text-[12px]" style={{ opacity: listening ? .82 : .55 }}>
        {listening ? (state.tail ? '最后几个字正在收进来' : `停顿也没关系，${stop}`)
          : mic === 'unheard' ? '还没收到笔的声音'
          : mic === 'slow' ? '没反应就再按一次语音键结束，然后重来'
          : mic ? '麦克风打开后会响提示音'
          : phase === 'idle' ? <>按笔上的 <b className="font-semibold">{recordKey}</b> 说话</> : ''}
        {latency && <div className="num mt-1 whitespace-nowrap" data-latency title="从按下结束键（或松开）到文字出现，含尾音等待">{latency}</div>}
      </div>
    </footer>
  );
}

// The result is passed in (not read from the store) so the exit animation
// still has it after a new recording clears the store.
function ResultCard({ result }: { result: Result }) {
  const notify = useStore((s) => s.notify);
  async function copy() {
    if (await act('copy_text', { text: result.text })) notify('已复制', 'success');
  }
  const notes = result.destination === 'notes';
  const external = !!result.external;
  const refused = !notes && !!result.not_typed;  // it did not (all) arrive (administrator window, lock screen, another window …)
  const elevated = refused && result.not_typed === 'elevated';
  const partly = result.not_typed === 'partial' || result.not_typed === 'switched';
  const cut = notes && !!result.interrupted;  // the recognition broke off: only what was heard by then
  const empty = !notes && !external && !!result.empty_text;  // nothing recognised, nothing typed
  const unsaved = notes && (!!result.note_skipped || !!result.note_error);
  const timing = result.seconds != null && !external && !refused && !empty && !unsaved && !cut ? `结束后 ${result.seconds.toFixed(2)} 秒完成` : '';
  const detail = notes ? (unsaved ? '' : cut ? result.interrupted! : '可在笔记页编辑、打标签') : external ? '它会把文字直接输入到光标处；点声看不到文字'
    : refused ? (partly ? (result.copied ? '全文已复制：先删掉已输入的部分，再粘贴' : '请复制全文，先删掉已输入的部分')
      : result.copied ? '已复制到剪贴板，按 Ctrl+V 粘贴' : '请复制后粘贴') + (elevated ? ' · 设置 → 通用 → 兼容管理员权限窗口' : '')
    : empty ? '没有输入任何内容' : '点声不会自动发送或回车';
  return (
    <motion.div initial={{ opacity: 0, y: 18, scale: .97 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 10, scale: .98 }} transition={spring.soft}
      className={`mode-${notes ? 'notes' : 'input'} floating mx-6 mb-2 flex items-center gap-3 rounded-[18px] py-3 pl-4 pr-3`}>
      <span className="mode-gradient grid h-9 w-9 shrink-0 place-items-center rounded-full text-white" style={{ boxShadow: '0 6px 14px -6px var(--mode)' }}>
        {cut ? <Unplug size={16} /> : notes ? <NotebookPen size={16} /> : refused ? <ShieldAlert size={16} /> : empty ? <MicOff size={16} /> : <Check size={17} />}
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[13.5px] font-semibold">{notes ? (result.note_skipped ? '没有识别到内容，未保存' : result.note_error || (cut ? '识别中断，只保存了已识别的部分' : '已保存到笔记')) : external ? handedTo(result.app) : refused ? NOT_TYPED[result.not_typed!] ?? '文字没能输入' : empty ? '没有识别出文字' : '已输入到光标处'}</div>
        <div className="faint truncate text-[12px]">{[timing, detail].filter(Boolean).join(' · ')}</div>
      </div>
      {/* Nothing to copy from an empty result (copying '' would clear the clipboard). */}
      {!external && !!result.text?.trim() && <button className="btn btn-ghost btn-sm" onClick={copy}><Copy size={14} />复制</button>}
      <button className="btn btn-ghost btn-sm btn-icon" aria-label="清除显示" title="清除显示" onClick={async () => {
        const shown = useStore.getState().result;
        if (await act('clear_result')) useStore.setState((s) => (s.result === shown ? { result: null } : {}));
      }}><X size={15} /></button>
    </motion.div>
  );
}

/* The current mode as one card in its own colour (the title bar already switches): a large name,
   one line of what it does, the keys that switch it, and three dots to pick another. */
function ModeCard({ compact }: { compact: boolean }) {
  const mode = useStore((s) => s.mode);
  const pending = useStore((s) => s.pendingMode);
  const tool = useStore((s) => s.tool);
  const bindings = useStore((s) => s.bindings);
  // The keys actually bound on the model plugged in (PV60 has no ⑦; a cleared key is not offered).
  const model = useStore((s) => describedModel(s.devices.filter((d) => d.present).map((d) => d.id), s.selected));
  const keys = bindings?.devices?.[model];
  const legend: [string, string][] = bindings
    ? ([['循环切换', keys?.toggle_mode?.label], ['闪念笔记', keys?.quick_note?.label]] as [string, string | undefined][])
        .filter((row): row is [string, string] => !!row[1])
    : model === 'pv60' ? [] : [['循环切换', '长按 ⑦'], ['闪念笔记', '短按 ⑦']];
  const Icon = MODE_ICON[mode];
  return (
    <section className={`mode-card mode-${mode} shrink-0`} aria-label="当前模式" data-mode-card={mode}>
      <div className="mode-card-top">
        <span className="mode-card-ico"><Icon size={16} /></span>
        <div className="flex items-center" role="group" aria-label="切换模式">
          {(['input', 'notes', 'present'] as Mode[]).map((value) => (
            /* With a switch deferred to the end of the recording, the current mode cancels it (core set_mode). */
            <button key={value} className="mode-dot" aria-pressed={mode === value} aria-label={MODE_INFO[value].long} title={MODE_INFO[value].long}
              onClick={() => (mode !== value || pending) && act('set_mode', { value, source: 'ui' })} />
          ))}
        </div>
      </div>
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.div key={mode + tool} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={spring.soft}>
          <div className="mode-card-name">{MODE_INFO[mode].long}{mode === 'present' ? <span className="mode-card-tool"> · {TOOL_INFO[tool]}</span> : null}</div>
          {!compact && <div className="mode-card-hint">{MODE_INFO[mode].hint}</div>}
        </motion.div>
      </AnimatePresence>
      {pending && <div className="mode-card-pending">本段结束后切到{MODE_INFO[pending].label}</div>}
      {/* What the pen's keys do here, the way a menu lists shortcuts: the action, then its key. */}
      {!compact && legend.length > 0 && (
        <dl className="mode-card-keys">
          {legend.map(([action, key]) => <div key={action}><dt>{action}</dt><dd>{key}</dd></div>)}
        </dl>
      )}
    </section>
  );
}

function RecentNotes({ onOpen }: { onOpen?: (id?: string) => void }) {
  useHour();
  const notes = useStore((s) => s.notes);
  const loaded = useStore((s) => s.notesLoaded);
  // The column below the mode card is the notes': as many as fit, the last ones fading out.
  const latest = [...notes].sort((a, b) => b.created - a.created).slice(0, 8);
  return (
    <Glass className="flex min-h-[104px] flex-1 basis-0 flex-col overflow-hidden px-2 py-2">
      <div className="flex items-center justify-between px-2.5 pb-1 pt-1">
        <span className="eyebrow">最近笔记</span>
        <button className="btn btn-ghost btn-sm -mr-1 h-7 px-2.5" onClick={() => onOpen?.()}>全部<ArrowUpRight size={13} /></button>
      </div>
      {loaded && latest.length === 0 && <Empty className="py-5" icon={<NotebookPen size={20} />} title="还没有笔记">切到笔记模式说一段话，会出现在这里。</Empty>}
      <div className="fade-bottom relative z-[1] min-h-0 flex-1 overflow-hidden">
        {latest.map((n, i) => (
          <motion.button key={n.id} onClick={() => onOpen?.(n.id)} data-recent-note={n.id} className="tile block w-full px-2.5 py-2"
            initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ ...spring.soft, delay: i * .04 }}>
            <span className="faint flex items-center gap-2 text-[11px]"><span className="num">{dayLabel(n.created)} {clock(n.created)}</span>
              {n.tags.slice(0, 1).map((t) => <span key={t}>#{t}</span>)}</span>
            <span className="line-clamp-1 block text-[13px] font-semibold">{n.title}</span>
          </motion.button>
        ))}
      </div>
    </Glass>
  );
}
