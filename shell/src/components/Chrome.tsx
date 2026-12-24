import { getCurrentWindow } from '@tauri-apps/api/window';
import { AnimatePresence, motion } from 'motion/react';
import {
  AlertTriangle, BatteryMedium, CheckCircle2, Copy, Info, Keyboard, Mic, Minus, NotebookPen, Presentation, RotateCcw,
  Settings2, Sparkles, Square, Usb, X,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { inTauri, isMock, shell } from '../lib/bridge';
import { micPhase, roster, TIDEPOOL_BATTERY_NOTE, type RosterItem } from '../lib/devices';
import { phaseLabel } from '../lib/format';
import { act, dismissReminder, MODE_INFO, retryCoreConnection, useStore } from '../lib/store';
import type { Mode } from '../lib/types';
import { Battery, LensThumb, LiquidSurface, spring, StateMark, Tip, useReducedMotion } from './ui';
import { LENS } from '../lib/liquidGlass';

export type Page = 'voice' | 'notes' | 'devices' | 'battery' | 'settings';

export const PAGES: { id: Page; label: string; icon: typeof Mic }[] = [
  { id: 'voice', label: '语音', icon: Mic },
  { id: 'notes', label: '笔记', icon: NotebookPen },
  { id: 'devices', label: '设备', icon: Usb },
  { id: 'battery', label: '续航', icon: BatteryMedium },
  { id: 'settings', label: '设置', icon: Settings2 },
];

export const MODE_ICON: Record<Mode, typeof Mic> = { input: Keyboard, notes: NotebookPen, present: Presentation };

/** Everything the user can pick up right now (or, with includeAbsent, ever paired). */
export function useRoster(includeAbsent = false): RosterItem[] {
  const instances = useStore((s) => s.instances);
  const devices = useStore((s) => s.devices);
  const selected = useStore((s) => s.selected);
  const usage = useStore((s) => s.usage);
  const tidepool = useStore((s) => s.tidepool);
  const phase = useStore((s) => s.state.phase);
  return useMemo(() => roster({ instances, devices, selected, usage, tidepool, phase }, { includeAbsent }),
    [instances, devices, selected, usage, tidepool, phase, includeAbsent]);
}

export function ModeSwitch() {
  const mode = useStore((s) => s.mode);
  const pending = useStore((s) => s.pendingMode);
  const host = useRef<HTMLDivElement>(null), reduced = useReducedMotion();
  return (
    <div ref={host} className="mode-switch" role="group" aria-label="模式">
      {(['input', 'notes', 'present'] as Mode[]).map((value) => {
        const Icon = MODE_ICON[value];
        const active = mode === value;
        return (
          <button key={value} aria-pressed={active} className={`mode-${value}`} title={MODE_INFO[value].hint}
            onClick={() => (!active || pending) && act('set_mode', { value, source: 'ui' })}>
            {active && <motion.span layoutId="mode-thumb" className="liquid legacy-thumb absolute inset-0 rounded-full" transition={spring.snappy} />}
            <Icon size={15} className="relative" />
            <span className="relative">{MODE_INFO[value].label}</span>
            {pending === value && <span className="pending-dot relative" title="本段结束后切换" />}
          </button>
        );
      })}
      <LensThumb host={host} index={(['input', 'notes', 'present'] as Mode[]).indexOf(mode)} lens={LENS.thumb} reduced={reduced} />
    </div>
  );
}

export function StatusPill() {
  const phase = useStore((s) => s.state.phase);
  const whisper = useStore((s) => !!s.state.whisper);
  const mic = useStore((s) => micPhase(s.state));
  const tail = useStore((s) => !!s.state.tail);
  const waiting = useStore((s) => s.state.waiting === 'pen');
  const online = ['idle', 'starting', 'recording', 'processing'].includes(phase);
  // A PV60 microphone still opening is not listening yet (a grey ring, never the green "ready"
  // dot); the tail is the last words coming in - also after a stop pressed before it went live.
  const label = phase === 'recording' && tail ? '正在收尾' : mic ? '开麦中' : waiting ? '等待插笔' : phaseLabel[phase] ?? phase;
  return (
    <LiquidSurface as="span" lens={LENS.pill26} className="chip status-pill no-drag" role="status" aria-live="polite" data-phase={phase} data-mic={mic ?? undefined}>
      <StateMark state={phase === 'recording' && !mic ? 'recording' : mic ? 'starting' : phase === 'error' ? 'error' : online ? 'ready' : waiting ? 'offline' : 'connected'} />
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span key={label} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: .18 }}>
          {label}
        </motion.span>
      </AnimatePresence>
      {whisper && phase === 'recording' && <span className="whisper-tag"><Sparkles size={11} />气声</span>}
    </LiquidSurface>
  );
}

export function TitleBar() {
  const [maximized, setMaximized] = useState(false);
  useEffect(() => {
    if (!inTauri) return;
    const win = getCurrentWindow();
    win.isMaximized().then(setMaximized);
    let unmounted = false;
    let stop: (() => void) | undefined;
    win.onResized(() => win.isMaximized().then(setMaximized)).then((unlisten) => {
      if (unmounted) unlisten(); else stop = unlisten;
    });
    return () => { unmounted = true; stop?.(); };
  }, []);
  const win = inTauri ? getCurrentWindow() : null;
  return (
    <header className="titlebar" data-tauri-drag-region>
      <div className="flex min-w-0 items-center gap-2.5" data-tauri-drag-region>
        <img src="logo.svg" alt="" width={22} height={22} className="brand-mark" data-tauri-drag-region />
        <span className="brand-name" data-tauri-drag-region>点声</span>
        <span className="brand-sub" data-tauri-drag-region>DotVoice</span>
        {isMock && <span className="chip no-drag preview-chip">界面预览 · 模拟数据</span>}
      </div>
      <ModeSwitch />
      <div className="flex items-center justify-end gap-2" data-tauri-drag-region>
        <StatusPill />
        <div className="no-drag ml-1 flex items-center gap-0.5">
          <button className="win-btn" aria-label="最小化" title="最小化" onClick={() => win?.minimize()}><Minus size={16} /></button>
          <button className="win-btn" aria-label={maximized ? '还原' : '最大化'} title={maximized ? '还原' : '最大化'} onClick={() => win?.toggleMaximize()}>
            {maximized ? <Copy size={13} /> : <Square size={13} />}
          </button>
          <button className="win-btn close" aria-label="关闭到托盘" title="关闭后留在托盘" onClick={() => shell.hideMain()}><X size={17} /></button>
        </div>
      </div>
    </header>
  );
}

export function Sidebar({ page, onPage }: { page: Page; onPage: (page: Page) => void }) {
  const host = useRef<HTMLElement>(null), reduced = useReducedMotion();
  return (
    <nav ref={host} className="sidebar" aria-label="主导航">
      {PAGES.map(({ id, label, icon: Icon }, index) => (
        <button key={id} className="nav-item" aria-current={page === id ? 'page' : undefined} onClick={() => onPage(id)}
          title={`${label}（Ctrl+${index + 1}）`}>
          {page === id && <motion.span layoutId="nav-thumb" className="nav-thumb legacy-thumb" transition={spring.snappy} />}
          <Icon size={17} className="relative" />
          <span className="relative">{label}</span>
          <kbd className="nav-kbd relative">Ctrl {index + 1}</kbd>
        </button>
      ))}
      <LensThumb host={host} index={PAGES.findIndex(({ id }) => id === page)} lens={LENS.nav} reduced={reduced} className="nav-lens" />
      <DeviceDock onOpen={() => onPage('devices')} />
    </nav>
  );
}

/* What is glanced at before speaking - which devices are plugged in, each battery, whether the
   engine answers - in the same place on every page. Only present devices: the devices page keeps
   the absent ones. A click opens it. */
function DeviceDock({ onOpen }: { onOpen: () => void }) {
  const items = useRoster();
  const phase = useStore((s) => s.state.phase);
  const engine = useStore((s) => s.engine);
  const online = ['idle', 'starting', 'recording', 'processing'].includes(phase);
  const openless = engine.kind === 'openless';
  const waiting = useStore((s) => s.state.waiting === 'pen');  // the engine answered: only a pen is missing
  const link = online ? (openless ? '已连接' : '就绪') : phase === 'error' ? '异常' : waiting ? '就绪' : openless ? '未连接' : '已暂停';
  return (
    <div className="dock">
      <button className="dock-head" onClick={onOpen} title="打开设备页">
        <span>设备</span>
        <span className="num">{items.length ? `${items.length} 台在线` : ''}</span>
      </button>
      <div className="flex flex-col">
        <AnimatePresence initial={false}>
          {items.map((item) => (
            <motion.button key={item.key} layout="position" className="dock-row" data-dock-row={item.key} data-state={item.state} onClick={onOpen}
              title={item.state === 'attention' ? [item.status, item.detail].filter(Boolean).join('：') : `${item.name} · ${item.status}`}
              aria-label={`${item.name}，${item.status}${item.detail ? `（${item.detail}）` : ''}，电量${item.battery == null ? (item.kind === 'tidepool' ? `未上报：${TIDEPOOL_BATTERY_NOTE}` : '未知') : `${item.estimate ? '约 ' : ''}${item.battery}%${item.estimate ? '（按电压估算）' : ''}`}`}
              initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: 'auto' }} exit={{ opacity: 0, height: 0 }} transition={spring.soft}>
              <span className="dock-row-in">
                <StateMark state={item.state} />
                <span className="min-w-0 flex-1 truncate text-left">{item.name}</span>
                {item.kind === 'tidepool' && item.battery == null
                  ? <Tip text={TIDEPOOL_BATTERY_NOTE}><span className="dock-na">未上报</span></Tip>
                  : <Battery percent={item.battery} estimate={item.estimate} stale={item.stale} compact />}
              </span>
            </motion.button>
          ))}
        </AnimatePresence>
        {items.length === 0 && <button className="dock-empty" onClick={onOpen}>插入接收器后显示</button>}
      </div>
      <div className="dock-foot" data-engine-status title={`语音引擎：${engine.label}`}>
        <i className="dot" data-on={online} data-tone={phase === 'error' ? 'bad' : undefined} />
        <span className="min-w-0 truncate">{engine.label}</span>
        <span className="ml-auto shrink-0">{link}</span>
      </div>
    </div>
  );
}

const TONE_ICON = { success: CheckCircle2, error: AlertTriangle, info: Info } as const;

export function Toasts() {
  const notices = useStore((s) => s.notices);
  const dismiss = useStore((s) => s.dismiss);
  const reduced = useReducedMotion();
  return (
    <div className="toasts" aria-live="polite">
      <AnimatePresence>
        {notices.map((n) => {
          const Icon = TONE_ICON[n.tone];
          return (
            <LiquidSurface key={n.id} lens={LENS.toast} layout initial={reduced ? { opacity: 0 } : { y: 18, scale: .94 }} animate={reduced ? { opacity: 1 } : { y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: .96, transition: { duration: .16 } }} transition={reduced ? { duration: .18 } : spring.soft}
              className="toast" data-tone={n.tone} role="status">
              <Icon size={16} className="toast-ico" />
              <span className="min-w-0 flex-1">{n.text}</span>
              {n.action && (
                <button className="btn btn-sm toast-action" onClick={() => { n.action!.run(); dismiss(n.id); }}>{n.action.icon === 'copy' ? <Copy size={13} /> : <RotateCcw size={13} />}{n.action.label}</button>
              )}
              <button className="btn btn-ghost btn-sm btn-icon" aria-label="关闭提示" onClick={() => dismiss(n.id)}><X size={14} /></button>
              {!reduced && <motion.i className="toast-timer" initial={{ scaleX: 1 }} animate={{ scaleX: 0 }} transition={{ duration: n.ttl / 1000, ease: 'linear' }} />}
            </LiquidSurface>
          );
        })}
      </AnimatePresence>
    </div>
  );
}

/* OpenLess shipped (or declined) live text for remote input: say so until dismissed. */
export function ReminderBanner() {
  const reminder = useStore((s) => s.reminder);
  return (
    <AnimatePresence initial={false}>
      {reminder && (
        <motion.div key="reminder" className="banner" role="status" initial={{ opacity: 0, y: -8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }} transition={spring.soft}>
          <span className="banner-ico" data-tone="ok"><Sparkles size={15} /></span>
          <span className="flex-1">{reminder.kind === 'released'
            ? `OpenLess ${reminder.version ?? ''} 已包含实时文字支持：升级 OpenLess 后，点声录音时会显示与最终结果同一引擎的实时文字。`
            : 'OpenLess 暂未支持远程实时文字；录音时显示声线，说完后显示定稿。'}</span>
          <button className="btn btn-sm" onClick={() => act('open_url', { url: reminder.url })}>查看</button>
          <button className="btn btn-ghost btn-sm" onClick={() => dismissReminder()}>知道了</button>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/* A dead core can restart; exhausted snapshot polling reconnects without stopping a live core. */
export function CoreBanner() {
  const down = useStore((s) => s.coreDown);
  const connectionFailed = useStore((s) => s.connectionFailed);
  const reason = down || (connectionFailed ? '点声核心连接异常，自动重试已结束。' : '');
  const [failed, setFailed] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (!reason) setFailed(''); }, [reason]);
  async function restart() {
    setBusy(true);
    setFailed('');
    try { if (down) await shell.restartCore(); else await retryCoreConnection(); }
    catch (error) { setFailed(String((error as Error)?.message ?? error) || '没能恢复点声核心连接'); }
    finally { setBusy(false); }
  }
  return (
    <AnimatePresence initial={false}>
      {reason && (
        <motion.div key="core" className="banner" role="alert" initial={{ opacity: 0, y: -8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }} transition={spring.soft}>
          <span className="banner-ico" data-tone="bad"><AlertTriangle size={15} /></span>
          <span className="min-w-0 flex-1">
            {reason}
            {!down && <span className="block text-[12.5px]">可重新连接；若持续无响应，请从系统托盘退出点声后重新打开。</span>}
            {failed && <span className="block text-[12.5px]" style={{ color: 'var(--bad-text)' }} data-restart-error>恢复没有成功：{failed}</span>}
          </span>
          <button className="btn btn-sm" disabled={busy} onClick={restart}><RotateCcw size={13} className={busy ? 'animate-spin' : ''} />{down ? '重新启动核心' : '重新连接'}</button>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
