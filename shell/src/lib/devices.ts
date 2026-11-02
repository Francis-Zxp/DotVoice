/* One list of everything the user can pick up: each pen (one per receiver,
   several of the same model allowed) plus Tidepool. Pure, so it is tested. */
import { ago } from './format';
import type { CoreState, Device, DeviceId, DevicePreference, PenInstance, Phase, Pv60Standby, Tidepool, Usage } from './types';

/* One state per device, one look each (styles.css: StateMark / .state-chip):
   recording = brand indigo sound bars (never red); ready = green dot; connected (voice paused,
   or not standing by) and offline = grey; starting = a grey ring (the PV60 handshake);
   attention = amber with an icon and words (a PV60 retrying, a Baseus light left on);
   error = red, only for "should work but does not". */
export type RosterState = 'recording' | 'ready' | 'connected' | 'offline' | 'starting' | 'attention' | 'error';

export interface RosterItem {
  key: string;
  kind: 'pen' | 'tidepool';
  model: DeviceId | 'tidepool';
  name: string;
  modelName: string;
  present: boolean;
  battery: number | null;
  batteryAt: number | null;
  /** The percentage is worked out from the voltage (the PV60). */
  estimate: boolean;
  /** The reading is older than half an hour, or the pen is away: shown dimmed. */
  stale: boolean;
  state: RosterState;
  status: string;
  /** Why (a PV60 handshake failure), for a tooltip. */
  detail?: string;
  lastUsed: number | null;
  instanceId?: string;
}

export interface RosterInput {
  instances: PenInstance[];
  devices: Device[];
  selected: DeviceId;
  usage: Usage | null;
  tidepool: Tidepool;
  phase: Phase;
  /** Epoch seconds (default: now), for the battery readings' age. */
  now?: number;
}

export const MODEL_NAME: Record<DeviceId | 'tidepool', string> = {
  baseus: 'BS-OH085', pv60: 'PV60', tidepool: 'Tidepool OS',
};

const STATUS: Record<RosterState, string> = {
  recording: '正在录音', ready: '待命', connected: '已连接', offline: '未连接', starting: '正在连接', attention: '需要留意', error: '连接异常',
};

/** A battery reading this old (seconds) is shown dimmed, like the 续航 ring. */
export const BATTERY_STALE_S = 1800;

export const TIDEPOOL_BATTERY_NOTE = 'Tidepool 固件 4.0.6 起才把电量发给电脑；电量变化时随心跳捎带，不额外耗电';

/* The PV60 sends no percentage: its voltage (when awake, every 10-30 s) is turned into an estimate.
   Nothing is ever asked of the pen for it. */
export const PV60_BATTERY_NOTE = 'PV60 不直接报告电量：笔醒着时每 10–30 秒上报一次电压，点声据此估算（3.1–4.2 V 线性换算），在“每支笔的电量”里标为估算并注明上报时间；笔休眠时不更新。不会向笔发送查询，也可以用下方按钮记录充满和低电量。';

/** Who records. Automatic (the default): every pen stands by and the one pressed records. */
export function talkHint(preference: DevicePreference, empty = false): string {
  const both = 'BS-OH085 按 ⑥、PV60 按语音键，都能直接说话；正在说话的笔会标出“正在录音”。';
  if (preference === 'pv60') return '首选型号是 PV60（只影响提示与续航统计）：' + both;
  return empty
    ? '同时插入多个接收器时，每支笔分别显示电量、分别命名；' + both
    : '按哪支笔就用哪支笔：' + both;
}

/** A pen without a battery reading: the Baseus pen sends one with its next key report, the PV60
    a voltage while it is awake. */
export function batteryWait(model: DeviceId, short = false): string {
  if (model === 'pv60') return short ? '等待电压上报' : '笔醒着时上报电压后估算';
  return short ? '等待上报' : '按任意键刷新';
}

export function penBatteryHint(models: DeviceId[]): string {
  return models.includes('pv60') ? 'BS-OH085 随按键报告送达；PV60 按上报的电压估算' : '随按键报告送达，不额外耗电';
}

/* The PV60 standby on the device page. A pen that does not answer is no error: it may be off or asleep. */
export const PV60_WAKE_HINT = '若按键无反应，请打开笔的电源或按键唤醒';
const PV60_CHIP: Record<Pv60Standby['state'], string> = {
  absent: '未检测到', off: '启用语音后待命', starting: '正在连接接收器', ready: '待命', retrying: '连接失败 · 自动重试',
};
const PEN_ACTIVITY: Record<string, string> = { reply: '应答', key: '按键', voltage: '电压上报', pickup: '拿起或放下' };

export interface Pv60Status {
  chip: string;
  on: boolean;
  receiver: string;
  /** The pen's last activity as `[seconds, what]`, null before any. */
  pen: [number, string] | null;
  hint: string | null;
  problem: string | null;
}

/** `now` in epoch seconds; the gentle hint shows while the pen has been quiet for two minutes. */
export function pv60Status(device: Device, now: number): Pv60Status {
  const standby = device.standby;
  const state = standby?.state ?? (device.present ? 'off' : 'absent');
  const penAt = standby?.pen_at ?? null;
  return {
    chip: PV60_CHIP[state] ?? PV60_CHIP.absent,
    on: state === 'ready',
    receiver: standby?.ready ? '已就绪' : state === 'starting' ? '正在握手' : state === 'retrying' ? '未就绪' : '—',
    pen: penAt ? [penAt, PEN_ACTIVITY[standby?.pen_what ?? ''] ?? '活动'] : null,
    hint: state === 'ready' && (!penAt || now - penAt > 120) ? PV60_WAKE_HINT : null,
    problem: state === 'retrying' && standby?.message ? standby.message : null,
  };
}

const armedPhases: Phase[] = ['idle', 'starting', 'recording', 'processing'];

/* A PV60 pen stands by only once its receiver answered the handshake: while the handshake runs
   or keeps failing, it never reads "待命" (its voice key would do nothing). The core stands by
   the first PV60 receiver present; another one is plugged in but not standing by. An older
   core sends no standby: the pen reads as before. */
function pv60State(pen: PenInstance, primary: boolean, standby: Pv60Standby | undefined): [RosterState, string, string?] {
  if (!primary) return ['connected', STATUS.connected];
  if (!standby || standby.state === 'ready') return ['ready', STATUS.ready];
  if (standby.state === 'starting') return ['starting', PV60_CHIP.starting];
  if (standby.state === 'retrying') return ['attention', PV60_CHIP.retrying, standby.message || undefined];
  return ['connected', pen.present ? STATUS.connected : STATUS.offline];
}

/** `includeAbsent`: also list pens that were seen before but are not plugged in now
 *  (and Tidepool when its receiver is installed but the device is away). */
export function roster(input: RosterInput, { includeAbsent = false } = {}): RosterItem[] {
  const { instances, devices, selected, usage, tidepool, phase } = input;
  const now = input.now ?? Date.now() / 1000;
  const armed = armedPhases.includes(phase);
  const stale = (present: boolean, at: number | null) => !present || (at != null && now - at > BATTERY_STALE_S);
  const items: RosterItem[] = [];
  if (instances.length) {
    const primaryPv60 = instances.find((p) => p.model === 'pv60' && p.present)?.id;
    const standby = devices.find((d) => d.id === 'pv60')?.standby;
    for (const pen of instances) {
      if (!pen.present && !includeAbsent) continue;
      const [state, status, detail]: [RosterState, string, string?] = pen.active ? ['recording', STATUS.recording]
        : !pen.present ? ['offline', STATUS.offline]
        // A refused press left the Baseus pen's microphone (and light) on.
        : pen.latched ? ['attention', '笔灯还亮着 · 按一下 ⑥ 熄灭']
        : !armed ? ['connected', STATUS.connected]
        : pen.model === 'pv60' ? pv60State(pen, pen.id === primaryPv60, standby) : ['ready', STATUS.ready];
      const at = pen.battery?.reported_at ?? null;
      items.push({
        key: pen.id, kind: 'pen', model: pen.model, name: pen.label?.trim() || MODEL_NAME[pen.model],
        modelName: MODEL_NAME[pen.model], present: pen.present,
        battery: pen.battery?.percent ?? null, batteryAt: at, estimate: !!pen.battery?.estimate, stale: stale(pen.present, at),
        state, status, ...(detail ? { detail } : {}), lastUsed: pen.last_used ?? null, instanceId: pen.id,
      });
    }
  } else {
    // An older core only reports models; the ledger battery belongs to the selected Baseus.
    for (const device of devices) {
      if (!device.present && !includeAbsent) continue;
      const battery = device.id === 'baseus' && selected === 'baseus' ? usage?.battery ?? null : null;
      const state: RosterState = !device.present ? 'offline'
        : device.id === selected && phase === 'recording' ? 'recording' : armed && device.id === selected ? 'ready' : 'connected';
      items.push({
        key: device.id, kind: 'pen', model: device.id, name: device.name, modelName: device.name, present: device.present,
        battery: battery?.percent ?? null, batteryAt: battery?.reported_at ?? null, estimate: false,
        stale: stale(device.present, battery?.reported_at ?? null),
        state, status: STATUS[state], lastUsed: null,
      });
    }
  }
  const online = !!(tidepool.device_online || tidepool.usb_connected);
  if (online || (includeAbsent && tidepool.installed)) {
    // Receiving paused (恢复收音 / 暂停收音): online, but it does not stand by.
    const paused = online && tidepool.enabled === false;
    const state: RosterState = tidepool.recording ? 'recording' : !online ? 'offline' : paused ? 'connected' : 'ready';
    const link = tidepool.usb_connected ? 'USB 已连接' : tidepool.device_online ? '无线在线' : '未连接';
    const at = tidepool.battery_reported_at ?? null;
    items.push({
      key: 'tidepool', kind: 'tidepool', model: 'tidepool', name: 'Tidepool', modelName: MODEL_NAME.tidepool, present: online,
      battery: tidepool.battery_percent ?? null, batteryAt: at, estimate: false, stale: stale(online, at), state,
      status: tidepool.recording ? '正在录音' : paused ? `${link} · 接收已暂停` : link,
      lastUsed: null,
    });
  }
  return items;
}

/** A pen's battery as both pages word it: '约 94%' for an estimate, and when it was reported. */
export function penBattery(pen: Pick<PenInstance, 'model' | 'battery'>, now = Date.now() / 1000): { percent: number | null; estimate: boolean; text: string; when: string } {
  const b = pen.battery;
  const estimate = !!b?.estimate;
  return {
    percent: b?.percent ?? null, estimate,
    text: b ? `${estimate ? '约 ' : ''}${b.percent}%` : '—',
    when: b ? `${estimate ? '按电压估算 · ' : ''}${ago(b.reported_at, now)}上报` : batteryWait(pen.model),
  };
}

/** The pen the pages describe: the model plugged in ('both' with both receivers), whatever an
    older preference says (every pen plugged in stands by); the preferred model before any is. */
export function presentPen(present: DeviceId[], selected: DeviceId): DeviceId | 'both' {
  const baseus = present.includes('baseus'), pv60 = present.includes('pv60');
  return baseus && pv60 ? 'both' : pv60 ? 'pv60' : baseus ? 'baseus' : selected;
}

/** The one model whose keys a page names (its switch key, its picture): the model plugged in;
    with both (or none) plugged in, the preferred one. */
export function describedModel(present: DeviceId[], selected: DeviceId): DeviceId {
  const pen = presentPen(present, selected);
  return pen === 'both' ? selected : pen;
}

/** The record key to name: both models plugged in name both keys; else the model plugged in. */
export function recordKey(present: DeviceId[], selected: DeviceId): string {
  const pen = presentPen(present, selected);
  return pen === 'both' ? '⑥ 或语音键' : pen === 'pv60' ? '语音键' : '⑥';
}

/** A PV60 recording's microphone as the pages word it (core 0.12 state.mic): 'warming' / 'slow'
    while it is still opening (not listening yet, no timer); 'unheard' once the stop was pressed
    before it went live (the tail with nothing heard: no "press again" hint any more); null while
    listening (live, a Baseus pen, an older core) or not recording. */
export function micPhase(state: Pick<CoreState, 'phase' | 'mic' | 'tail'>): 'warming' | 'slow' | 'unheard' | null {
  if (state.phase !== 'recording' || (state.mic !== 'warming' && state.mic !== 'slow')) return null;
  return state.tail ? 'unheard' : state.mic;
}

/** The pen that records: the state's owner (0.12 core), else the pen marked active, else the
    model the pages describe (a recording started from the main window). */
export function recordingModel(state: Pick<CoreState, 'owner'>, instances: PenInstance[], selected: DeviceId): DeviceId {
  return state.owner?.model ?? instances.find((p) => p.active)?.model ?? selected;
}

/** How the recording in progress ends, for the pen that records (the PV60 is always 单击切换;
    a Baseus ⑦ quick note ends with ⑦). */
export function stopHint(model: DeviceId, quickNote = false): string {
  if (model === 'pv60') return '再按一次语音键结束';
  return quickNote ? '再按一下 ⑦ 结束并保存' : '松开或再按一下 ⑥ 结束';
}

/** The air mouse needs a Baseus receiver: read from the live device list, not a startup flag. */
export function baseusPresent(devices: Pick<Device, 'id' | 'present'>[]): boolean {
  return devices.some((d) => d.id === 'baseus' && d.present);
}

/** '上一段：结束操作到出字 1.0 s' for the newest recording; '' when it has no such time (cancelled,
    failed, nothing heard: an older recording's time is never passed off as the last one's). */
export function latencyLine(sessions: Usage['recent_sessions'] | undefined): string {
  if (!sessions?.length) return '';
  const last = sessions.reduce((a, b) => (b.ended >= a.ended ? b : a));
  const ms = last.latency?.stop_to_text_ms;
  return typeof ms === 'number' ? `上一段：结束操作到出字 ${(ms / 1000).toFixed(1)} s` : '';
}

export type BatteryTone = 'none' | 'low' | 'mid' | 'ok';
export function batteryTone(percent: number | null | undefined): BatteryTone {
  if (percent == null) return 'none';
  return percent <= 20 ? 'low' : percent <= 40 ? 'mid' : 'ok';
}

/** Labels are short, single-line and never empty after trimming. */
export function cleanLabel(value: string, max = 16) {
  return Array.from(value.replace(/\s+/g, ' ').trim()).slice(0, max).join('');
}
