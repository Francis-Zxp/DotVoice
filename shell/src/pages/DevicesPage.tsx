import { AnimatePresence, motion } from 'motion/react';
import { Check, Info, Keyboard, Moon, Pause, Pencil, Play, Radio, Sun, TriangleAlert, Usb, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { BaseusArt, Pv60Art, ReceiverArt, TidepoolArt } from '../components/DeviceArt';
import { useRoster } from '../components/Chrome';
import { Battery, Glass, InfoTip, PageHeader, PenGlyph, SectionTitle, SettingRow, spring, StateMark, Tip } from '../components/ui';
import { batteryTone, cleanLabel, MODEL_NAME, penBattery, pv60Status, talkHint, TIDEPOOL_BATTERY_NOTE, type RosterItem } from '../lib/devices';
import { ago, when } from '../lib/format';
import { act, useStore } from '../lib/store';
import type { Device, DeviceId, DevicePreference, PenInstance, Phase, Snapshot } from '../lib/types';
import { openSettingsGroup } from './SettingsPage';

const ART: Record<DeviceId, typeof BaseusArt> = { baseus: BaseusArt, pv60: Pv60Art };
const ABOUT: Record<DeviceId, string> = {
  baseus: '原生 USB 麦克风 · 长按 / 短按都能录音 · 翻译键可改作模式切换',
  pv60: '原生 Ai Pointer 麦克风 · 专用 HID 握手 · 按一下语音键开麦，再按一下结束',
};
const ARMED: Phase[] = ['idle', 'starting', 'recording', 'processing'];

export function DevicesPage({ onSettings }: { onSettings: () => void }) {
  const instances = useStore((s) => s.instances);
  const preference = useStore((s) => s.preference);
  const tp = useStore((s) => s.tidepool);
  const pens = useRoster(true).filter((i) => i.kind === 'pen');
  const present = pens.filter((p) => p.present).length;
  const tidepool = !!(tp.device_online || tp.usb_connected);
  const meta = [present ? `${present} 支笔在线` : '', tidepool ? 'Tidepool 在线' : ''].filter(Boolean).join(' · ');
  return (
    <div className="pb-10">
      <PageHeader title="设备" meta={meta || undefined}>
        <button className="btn btn-sm" onClick={() => { openSettingsGroup('pen'); onSettings(); }}><Keyboard size={14} />按键设置</button>
      </PageHeader>

      <SectionTitle title="笔" hint={instances.length ? '每个接收器一支笔 · 点名称可改名' : undefined} />
      {instances.length ? (
        <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(290px, 1fr))' }}>
          <AnimatePresence initial={false}>
            {instances.map((pen, i) => <PenCard key={pen.id} pen={pen} item={pens.find((p) => p.instanceId === pen.id)} index={i} />)}
          </AnimatePresence>
        </div>
      ) : (
        <Glass className="flex items-center gap-5 px-6 py-5">
          <div className="relative z-[1] w-[150px] shrink-0 opacity-80">
            <ReceiverArt className="h-[92px] w-full" />
          </div>
          <div className="relative z-[1] min-w-0 flex-1">
            <span className="empty-ico" style={{ width: 36, height: 36, borderRadius: 12 }}><Usb size={17} /></span>
            <p className="card-title mt-3">插入接收器后，每支笔会单独出现在这里</p>
            <p className="setting-desc max-w-[440px]">{talkHint(preference, true)}</p>
          </div>
        </Glass>
      )}

      <div className="mt-9"><SectionTitle title="录音方式" hint="两种型号同时待命，按键协议按型号区分" /></div>
      <ModelCards />

      <div className="mt-9"><SectionTitle title="Tidepool" hint="自带接收器的圆形语音终端" /></div>
      <TidepoolCard />
    </div>
  );
}

/* One look per state (lib/devices): recording indigo bars, ready green, attention amber with its
   icon, paused / connecting / unplugged grey, red only for an error. */
function StateChip({ item }: { item?: RosterItem }) {
  if (!item) return null;
  return (
    <span className="chip state-chip min-w-0 max-w-full" data-state={item.state} title={item.detail}>
      <StateMark state={item.state} />
      <span className="truncate">{item.status}</span>
    </span>
  );
}

function PenCard({ pen, item, index }: { pen: PenInstance; item?: RosterItem; index: number }) {
  const rename = useStore((s) => s.renameInstance);
  const notify = useStore((s) => s.notify);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(pen.label);
  const saving = useRef(false);
  const input = useRef<HTMLInputElement>(null);
  const Pen = ART[pen.model] ?? BaseusArt;
  // Same words as the 续航 page: '约 94%' and '按电压估算 · …上报' for the PV60's estimate.
  const reading = penBattery(pen);
  const battery = reading.percent;
  useEffect(() => { if (!editing) setDraft(pen.label); }, [pen.label, editing]);
  useEffect(() => { if (editing) input.current?.select(); }, [editing]);

  async function save() {
    if (saving.current) return;
    const label = cleanLabel(draft);
    if (label === pen.label) { setEditing(false); return; }
    // Empty restores the default name (core: rename '' → BS-OH085 #n); a failure keeps the input.
    saving.current = true;
    const ok = await rename(pen.id, label);
    saving.current = false;
    if (ok) {
      setEditing(false);
      notify(label ? `已改名为“${label}”` : '已恢复默认名称', 'success');
    }
  }

  const receiver = `接收器 ${pen.id.split(':')[1]?.slice(0, 6).toUpperCase() ?? ''}`;
  return (
    <motion.article layout data-instance={pen.id} className={`glass lift pen-card ${pen.present ? '' : 'is-away'}`}
      initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: .96 }} transition={{ ...spring.soft, delay: index * .05 }}>
      <div className="pen-stage">
        <span className="pen-stage-chip"><StateChip item={item} /></span>
        <div className="pen-art"><Pen className="h-full w-full" /></div>
      </div>
      <div className="pen-name">
          {editing ? (
            <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); save(); }}>
              <input ref={input} className="field h-8 min-w-0 flex-1 text-[14px] font-semibold" value={draft} maxLength={16} aria-label="笔的名称" placeholder="留空恢复默认名称"
                onChange={(e) => setDraft(e.target.value)} onBlur={save}
                onKeyDown={(e) => { if (e.key === 'Escape') { setDraft(pen.label); setEditing(false); } }} />
              <button type="submit" className="btn btn-sm btn-icon btn-primary" aria-label="保存名称" onMouseDown={(e) => e.preventDefault()}><Check size={14} /></button>
              <button type="button" className="btn btn-sm btn-icon btn-ghost" aria-label="取消改名" onMouseDown={(e) => e.preventDefault()}
                onClick={() => { setDraft(pen.label); setEditing(false); }}><X size={14} /></button>
            </form>
          ) : (
            <button className="rename" onClick={() => setEditing(true)} title={`点击改名 · ${receiver}`} aria-label={`重命名 ${pen.label}`}>
              <span className="truncate">{pen.label}</span><Pencil size={12} />
            </button>
          )}
          {/* A default name already is the model: only a name of the user's own needs it below. */}
          {!pen.label.startsWith(MODEL_NAME[pen.model]) && <div className="pen-model" title={receiver}>{MODEL_NAME[pen.model]}</div>}
      </div>
      <dl className="pen-stats">
        <div className="min-w-0">
          <dt className="stat-label">电量</dt>
          <dd className="pen-figure pen-battery num" style={{ color: batteryTone(battery) === 'low' ? 'var(--bad-text)' : undefined }}>{reading.text}</dd>
          <div className="stat-sub" data-battery-estimate={reading.estimate || undefined}>{reading.when}</div>
        </div>
        <div className="min-w-0">
          <dt className="stat-label">上次使用</dt>
          <dd className="pen-figure">{pen.active ? '现在' : pen.last_used ? ago(pen.last_used) : '还没用过'}</dd>
          <div className="stat-sub num">{pen.last_used && !pen.active ? when(pen.last_used) : pen.present ? '已连接' : '接收器未插入'}</div>
        </div>
      </dl>
      {/* The battery as a strip along the card's foot: its level and colour read from across the page. */}
      <div className="pen-bar" data-tone={batteryTone(battery)} aria-hidden="true"><i style={{ width: `${battery ?? 0}%` }} /></div>
    </motion.article>
  );
}

function ModelCards() {
  const devices = useStore((s) => s.devices);
  const preference = useStore((s) => s.preference);
  const phase = useStore((s) => s.state.phase);
  const notify = useStore((s) => s.notify);
  const paused = phase === 'disconnected';
  const auto = preference === 'auto';

  // Both pens stand by whatever is preferred: the only choice left is going back to automatic
  // from an older version's single model. The PV60 always records with 单击切换: its voice key
  // sends press and release together, so 按住说话 cannot work (the core moves an old choice over).
  async function choose(device: DevicePreference) {
    const snapshot = await act<Snapshot>('select_device', { device });
    if (snapshot) {
      useStore.getState().apply(snapshot);
      notify('已改为自动：按哪支笔就用哪支笔。', 'success');
    }
  }

  return (
    <Glass className="px-6 py-1">
      <div data-device-auto={auto}>
        <SettingRow icon={<Radio size={16} />} title="自动：按哪支笔就用哪支笔"
          description={auto ? '两种接收器可以同时插着，各自待命'
            : `还保留着旧版的首选型号「${MODEL_NAME[preference as DeviceId]}」：只影响页面提示与续航统计，两支笔照样待命${paused ? '' : ' · 改为自动前请先在语音页暂停'}`}
          detail="按下哪支笔的录音键，就用那支笔的麦克风，不用来这里切换。改为自动不会影响已保存的笔记和续航记录。">
          {auto
            ? <span className="chip" style={{ color: 'var(--brand-text)', background: 'var(--brand-soft)' }}><Check size={13} />已开启</span>
            : <button className="btn btn-sm btn-primary" disabled={!paused} onClick={() => choose('auto')}>改为自动</button>}
        </SettingRow>
      </div>
      {devices.map((device) => (
        <div key={device.id} className="model-row" data-model={device.id}>
          <span className="setting-ico"><PenGlyph size={16} /></span>
          <div className="min-w-0 flex-1">
            <div className="setting-title">
              <span className="min-w-0 truncate">{device.name}</span>
              {device.validation && <InfoTip label={device.name} text={device.validation} />}
            </div>
            <div className="setting-desc">{ABOUT[device.id]}</div>
            {device.id === 'pv60' && (
              <>
                {/* 单击切换 only: the voice key's press and release arrive together, and a long press is
                    the firmware air mouse, so 按住说话 is not offered. */}
                <p className="mt-2 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px]" data-pv60-mode>
                  <span className="chip" style={{ height: 22 }}>单击切换</span><span className="faint">按一下语音键开始，再按一下结束</span>
                </p>
                {device.present && <Pv60Standby device={device} />}
              </>
            )}
          </div>
          <div className="flex min-w-0 max-w-[45%] shrink-0 flex-wrap items-center justify-end gap-1.5 self-start pt-0.5">
            <span className="chip" style={{ height: 22 }}><StateMark state={device.present ? 'ready' : 'offline'} />{device.present ? '接收器已连接' : '未检测到'}</span>
            {device.present && <StandbyChip device={device} phase={phase} />}
          </div>
        </div>
      ))}
    </Glass>
  );
}

/* Epoch seconds, refreshed every `every` seconds: the PV60 wake hint and "x 分钟前" move on while
   nothing else re-renders the page (a pen that went quiet sends no more updates). */
function useNow(every = 15) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now() / 1000), every * 1000);
    return () => clearInterval(t);
  }, [every]);
  return now;
}

/* Whether a model stands by now: the Baseus pen whenever the voice is on, the PV60 once its
   receiver has answered the handshake (a grey turning ring while it runs, amber with an icon
   while it keeps failing). Long words never run past the card: they truncate, the title says all. */
function StandbyChip({ device, phase }: { device: Device; phase: Phase }) {
  const armed = ARMED.includes(phase);
  const now = useNow();
  const status = device.id === 'pv60' ? pv60Status(device, now) : null;
  const text = status ? status.chip : armed ? '待命' : '启用语音后待命';
  const standby = device.standby?.state;
  const state = status ? (status.on ? 'ready' : standby === 'starting' ? 'starting' : standby === 'retrying' ? 'attention' : 'connected')
    : armed ? 'ready' : 'connected';
  return (
    <span className="chip state-chip min-w-0 max-w-full" style={{ height: 22 }} data-standby={device.id} data-state={state} title={text}>
      <StateMark state={state} /><span className="truncate">{text}</span>
    </span>
  );
}

/* The receiver and the pen are told apart: a pen that has not been heard from may just be off or
   asleep, which is no error - only a gentle hint. */
function Pv60Standby({ device }: { device: Device }) {
  const status = pv60Status(device, useNow());
  return (
    <div className="mt-2 grid gap-0.5 text-[11.5px]" data-pv60-standby>
      <span className="faint">接收器：{status.receiver}</span>
      <span className="faint">笔：{status.pen ? `${ago(status.pen[0])}有活动（${status.pen[1]}）` : '还没有收到它的活动'}</span>
      {/* Retrying by itself: amber with its icon (needs attention), not the error red. */}
      {status.problem && <span className="flex items-start gap-1" style={{ color: 'var(--warn-text)' }} data-pv60-problem>
        <TriangleAlert size={12} className="mt-[2px] shrink-0" />{status.problem}</span>}
      {status.hint && <span className="muted" data-pv60-wake-hint>{status.hint}</span>}
    </div>
  );
}

/* All devices stand by together (随拿随用, devices.coexist): Tidepool's own receiver is paused or
   resumed here, nothing is handed over. Only with 随拿随用 off does 恢复收音 also pause the pens. */
function TidepoolCard() {
  const tp = useStore((s) => s.tidepool);
  const coexist = useStore((s) => s.prefs?.devices?.coexist ?? true);
  const notify = useStore((s) => s.notify);
  async function run(action: string, message: string) {
    const answer = await act<{ status: any }>('tidepool_action', { action });
    if (answer?.status) {
      useStore.setState({ tidepool: answer.status });
      notify(message, 'success');
    }
  }
  const online = !!(tp.device_online || tp.usb_connected);
  const paused = tp.enabled === false;
  const metrics: [string, React.ReactNode][] = [
    ['设备链路', tp.usb_connected ? 'USB 已连接' : tp.device_online === true ? (tp.link && tp.link !== 'unknown' ? `${tp.link}在线` : '无线在线') : tp.device_online === false ? '未连接' : '尚未核实'],
    ['语音', tp.recording ? '录音中' : paused ? '已暂停' : tp.enabled === true ? '等待操作' : '尚未核实'],
    ['电量', tp.battery_percent == null
      ? <Tip text={TIDEPOOL_BATTERY_NOTE}><span className="inline-flex cursor-help items-center gap-1" tabIndex={0} data-battery-na aria-label={`未上报：${TIDEPOOL_BATTERY_NOTE}`}>未上报<Info size={13} className="faint" /></span></Tip>
      : <span className="inline-flex items-center gap-2"><Battery percent={tp.battery_percent} /><span className="faint text-[12px]">{tp.battery_charging ? '充电中' : tp.battery_reported_at ? ago(tp.battery_reported_at) : ''}</span></span>],
    ['接收器', tp.receiver_running ? `运行中${tp.receiver_version ? ' · v' + tp.receiver_version : ''}` : tp.receiver_running === false ? '未运行' : '尚未核实'],
    ['固件', tp.firmware_version ? `v${tp.firmware_version}` : online ? '未上报（需固件 4.0.8）' : '—'],
  ];
  const disabled = !tp.control_supported;
  return (
    <Glass className="px-6 py-5" as="article">
      <div className="relative z-[1] flex flex-wrap items-center gap-4">
        <TidepoolArt className="h-[88px] w-[88px] shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h3 className="card-title m-0">Tidepool OS</h3>
            <InfoTip label="Tidepool" text="沿用自己的接收器把语音交给 OpenLess；模式可用全局快捷键切换。开启“随拿随用”后与 BS-OH085、PV60 同时待命，拿起哪个用哪个。" />
            <span className="chip" style={{ height: 22 }}><i className="dot" data-on={online} />{tp.control_supported ? '统一控制已接入' : tp.installed ? '等待启用统一控制' : '未发现接收器'}</span>
          </div>
          <p className="setting-desc">{tp.message || '正在读取本机状态，不会启动录音。'}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button className={`btn btn-sm ${paused ? 'btn-primary' : ''}`} disabled={disabled}
            title={coexist ? undefined : '随拿随用已关闭：恢复 Tidepool 收音时会暂停翻页笔'}
            onClick={() => run('resume', coexist ? 'Tidepool 已恢复收音。' : 'Tidepool 已恢复收音，翻页笔已暂停。')}><Play size={13} />恢复收音</button>
          <button className={`btn btn-sm ${paused ? 'btn-ghost' : ''}`} disabled={disabled} onClick={() => run('pause', 'Tidepool 已暂停收音。')}><Pause size={13} />暂停收音</button>
        </div>
      </div>
      <dl className="tp-metrics">
        {metrics.map(([label, value]) => (
          <div key={label} className="min-w-0"><dt className="stat-label">{label}</dt><dd className="m-0 mt-1 truncate text-[13.5px] font-semibold">{value}</dd></div>
        ))}
      </dl>
      <div className="relative z-[1] mt-4 flex flex-wrap items-center gap-1">
        <button className="btn btn-ghost btn-sm" disabled={disabled || !tp.recording} onClick={() => run('cancel', '已取消本段。')}><X size={13} />取消本段</button>
        <span className="flex-1" />
        <button className="btn btn-ghost btn-sm" disabled={disabled || !tp.usb_connected} title={tp.usb_connected ? undefined : '需要 USB 连接'} onClick={() => run('wake', '唤醒指令已交给 USB 接收器，请核对屏幕。')}><Sun size={13} />唤醒屏幕</button>
        <button className="btn btn-ghost btn-sm" disabled={disabled || !tp.usb_connected} title={tp.usb_connected ? undefined : '需要 USB 连接'} onClick={() => run('sleep', '休眠指令已交给 USB 接收器，请核对屏幕。')}><Moon size={13} />屏幕休眠</button>
      </div>
    </Glass>
  );
}
