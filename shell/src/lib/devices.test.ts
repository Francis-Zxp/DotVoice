import { describe, expect, it } from 'vitest';
import {
  baseusPresent, batteryTone, batteryWait, cleanLabel, describedModel, latencyLine, micPhase, penBattery, penBatteryHint, presentPen, PV60_WAKE_HINT, pv60Status,
  recordingModel, recordKey, roster, stopHint, talkHint, type RosterInput,
} from './devices';
import type { Device, PenInstance } from './types';

const pen = (over: Partial<PenInstance>): PenInstance => ({
  id: 'baseus:1', model: 'baseus', label: 'BS-OH085 #1', present: true,
  battery: { percent: 76, reported_at: 100 }, last_used: 50, active: false, ...over,
});

const base: RosterInput = {
  instances: [], selected: 'baseus', usage: null, tidepool: {}, phase: 'idle',
  devices: [
    { id: 'baseus', name: 'BS-OH085', short: 'BS-OH085', present: true, validation: '', modes: [] },
    { id: 'pv60', name: 'PV60', short: 'PV60', present: false, validation: '', modes: [] },
  ],
};

describe('roster', () => {
  it('lists every present pen with its own battery, plus Tidepool when online', () => {
    const items = roster({
      ...base,
      instances: [pen({}), pen({ id: 'baseus:2', label: 'BS-OH085 #2', battery: { percent: 18, reported_at: 90 } }),
        pen({ id: 'baseus:3', label: 'BS-OH085 #3', present: false })],
      tidepool: { device_online: true, battery_percent: null },
    });
    expect(items.map((i) => i.name)).toEqual(['BS-OH085 #1', 'BS-OH085 #2', 'Tidepool']);
    expect(items.map((i) => i.battery)).toEqual([76, 18, null]);
    expect(items[2].status).toBe('无线在线');
  });

  it('includes absent pens and an installed-but-away Tidepool on request', () => {
    const items = roster({ ...base, instances: [pen({ present: false })], tidepool: { installed: true, device_online: false } }, { includeAbsent: true });
    expect(items.map((i) => [i.name, i.state])).toEqual([['BS-OH085 #1', 'offline'], ['Tidepool', 'offline']]);
  });

  it('marks the pen that is recording, and ready / connected by the armed state', () => {
    const instances = [pen({ active: true }), pen({ id: 'baseus:2', label: 'BS-OH085 #2' })];
    expect(roster({ ...base, instances, phase: 'recording' }).map((i) => i.status)).toEqual(['正在录音', '待命']);
    expect(roster({ ...base, instances: [pen({})], phase: 'disconnected' })[0].status).toBe('已连接');
  });

  it('falls back to the model list of an older core, battery only for the selected Baseus', () => {
    const usage = { battery: { percent: 64, reported_at: 10, source: 'baseus_hid' } } as RosterInput['usage'];
    const items = roster({ ...base, usage });
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ name: 'BS-OH085', battery: 64, state: 'ready' });
  });

  it('uses the model name when a label is blank', () => {
    expect(roster({ ...base, instances: [pen({ label: '  ' })] })[0].name).toBe('BS-OH085');
  });

  it('a Baseus light left on by a refused press needs attention, with words; recording wins', () => {
    expect(roster({ ...base, instances: [pen({ latched: true })] })[0]).toMatchObject({ state: 'attention', status: '笔灯还亮着 · 按一下 ⑥ 熄灭' });
    expect(roster({ ...base, instances: [pen({ latched: true, active: true })], phase: 'recording' })[0].state).toBe('recording');
  });

  it('Tidepool with receiving paused is online but not standing by', () => {
    const item = roster({ ...base, tidepool: { device_online: true, enabled: false } }).at(-1)!;
    expect(item).toMatchObject({ state: 'connected', status: '无线在线 · 接收已暂停' });
    expect(roster({ ...base, tidepool: { usb_connected: true, enabled: true } }).at(-1)).toMatchObject({ state: 'ready', status: 'USB 已连接' });
  });

  it('marks estimates, and readings older than half an hour (or of an absent pen) as stale (B24)', () => {
    const now = 100_000;
    const items = roster({ ...base, now, instances: [
      pen({ battery: { percent: 76, reported_at: now - 60 } }),
      pen({ id: 'pv60:1', model: 'pv60', battery: { percent: 94, reported_at: now - 4000, estimate: true } }),
      pen({ id: 'baseus:3', present: false, battery: { percent: 50, reported_at: now - 10 } }),
    ] }, { includeAbsent: true });
    expect(items.map((i) => [i.estimate, i.stale])).toEqual([[false, false], [true, true], [false, true]]);
  });
});

describe('battery wording', () => {
  it('an estimate reads 约 and says it was worked out from the voltage, on every page (B24)', () => {
    const now = 10_000;
    expect(penBattery({ model: 'pv60', battery: { percent: 94, reported_at: now - 300, estimate: true } }, now))
      .toEqual({ percent: 94, estimate: true, text: '约 94%', when: '按电压估算 · 5 分钟前上报' });
    expect(penBattery({ model: 'baseus', battery: { percent: 76, reported_at: now - 10 } }, now)).toMatchObject({ text: '76%', when: '刚刚上报' });
    expect(penBattery({ model: 'pv60', battery: null }, now)).toMatchObject({ percent: null, text: '—', when: '笔醒着时上报电压后估算' });
  });
});

describe('which key, which pen (B25)', () => {
  it('names both record keys when both models are plugged in, else the model plugged in', () => {
    expect(recordKey(['baseus', 'pv60'], 'baseus')).toBe('⑥ 或语音键');
    expect(recordKey(['baseus'], 'baseus')).toBe('⑥');
    expect(recordKey(['pv60'], 'pv60')).toBe('语音键');
    // An older saved preference never names a key the only pen plugged in does not have.
    expect(recordKey(['pv60'], 'baseus')).toBe('语音键');
    expect(recordKey(['baseus', 'baseus'], 'pv60')).toBe('⑥');
    // Nothing plugged in yet: the preferred model.
    expect(recordKey([], 'pv60')).toBe('语音键');
    expect([presentPen(['pv60', 'baseus'], 'pv60'), presentPen(['pv60'], 'baseus'), presentPen([], 'baseus')]).toEqual(['both', 'pv60', 'baseus']);
    // The one model whose other keys (⑦, the picture) are named: never one that is not plugged in.
    expect([describedModel(['pv60'], 'baseus'), describedModel(['baseus'], 'pv60'), describedModel(['baseus', 'pv60'], 'pv60'), describedModel([], 'pv60')])
      .toEqual(['pv60', 'baseus', 'pv60', 'pv60']);
  });

  it('a PV60 microphone still opening, and a stop pressed before it went live (the tail, nothing heard)', () => {
    expect(micPhase({ phase: 'recording', mic: 'warming' })).toBe('warming');
    expect(micPhase({ phase: 'recording', mic: 'slow' })).toBe('slow');
    expect(micPhase({ phase: 'recording', mic: 'warming', tail: true })).toBe('unheard');
    expect(micPhase({ phase: 'recording', mic: 'slow', tail: true })).toBe('unheard');
    // Listening: live (also in its tail), a Baseus pen or an older core (no mic state).
    expect(micPhase({ phase: 'recording', mic: 'live', tail: true })).toBeNull();
    expect(micPhase({ phase: 'recording' })).toBeNull();
    expect(micPhase({ phase: 'processing', mic: 'slow' })).toBeNull();
  });

  it('the stop hint follows the pen that records, not the model the pages describe', () => {
    const instances = [pen({}), pen({ id: 'pv60:1', model: 'pv60', active: true })];
    expect(recordingModel({}, instances, 'baseus')).toBe('pv60');
    expect(recordingModel({ owner: { model: 'baseus', receiver: 'r1' } }, instances, 'pv60')).toBe('baseus');
    expect(recordingModel({}, [pen({})], 'baseus')).toBe('baseus');
    expect(stopHint('pv60')).toBe('再按一次语音键结束');
    expect(stopHint('baseus')).toBe('松开或再按一下 ⑥ 结束');
    expect(stopHint('baseus', true)).toContain('⑦');
  });
});

describe('small derived notes', () => {
  it('the air mouse note follows the live device list (B34)', () => {
    expect(baseusPresent(base.devices)).toBe(true);
    expect(baseusPresent(base.devices.map((d) => ({ ...d, present: false })))).toBe(false);
  });

  it('the voice page names the newest recording\'s end-to-text time, in seconds, and only its own', () => {
    expect(latencyLine(undefined)).toBe('');
    expect(latencyLine([{ audio_seconds: 3, speech_seconds: 2, ended: 5, outcome: 'completed' }])).toBe('');
    const measured = [
      { audio_seconds: 3, speech_seconds: 2, ended: 9, outcome: 'completed', latency: { stop_to_text_ms: 1040 } },
      { audio_seconds: 3, speech_seconds: 2, ended: 5, outcome: 'completed', latency: { stop_to_text_ms: 2300 } },
    ];
    expect(latencyLine(measured)).toBe('上一段：结束操作到出字 1.0 s');
    // The newest one was cancelled / failed / heard nothing (no time): an older recording's time
    // is not "上一段" (was: the time of ended 9).
    for (const outcome of ['interrupted', 'failed', 'empty']) {
      expect(latencyLine([...measured, { audio_seconds: 3, speech_seconds: 2, ended: 12, outcome, latency: { stop_to_text_ms: null } }])).toBe('');
    }
    expect(latencyLine([...measured, { audio_seconds: 1, speech_seconds: 0, ended: 12, outcome: 'empty' }])).toBe('');
  });
});

describe('helpers', () => {
  it('grades battery levels', () => {
    expect([null, 12, 20, 33, 80].map(batteryTone)).toEqual(['none', 'low', 'low', 'mid', 'ok']);
  });
  it('cleans labels to one short line', () => {
    expect(cleanLabel('  会议室\n 笔  ')).toBe('会议室 笔');
    expect(cleanLabel('一二三四五六七八九十一二三四五六七八')).toHaveLength(16);
  });
});

describe('PV60 wording', () => {
  it('both pens record whatever is preferred: ⑥ on the Baseus pen, the voice key on the PV60', () => {
    for (const preference of ['auto', 'baseus', 'pv60'] as const) {
      for (const empty of [false, true]) {
        const text = talkHint(preference, empty);
        expect(text).toContain('BS-OH085 按 ⑥');
        expect(text).toContain('PV60 按语音键');
        expect(text).not.toContain('此时不录音');
      }
    }
    expect(talkHint('auto')).toMatch(/^按哪支笔就用哪支笔/);
    expect(talkHint('pv60')).toContain('只影响提示与续航统计');
  });

  it('never promises a battery refresh by key press for the PV60: its voltage gives an estimate', () => {
    expect([batteryWait('baseus'), batteryWait('baseus', true)]).toEqual(['按任意键刷新', '等待上报']);
    expect([batteryWait('pv60'), batteryWait('pv60', true)]).toEqual(['笔醒着时上报电压后估算', '等待电压上报']);
    expect(penBatteryHint(['baseus', 'baseus'])).toBe('随按键报告送达，不额外耗电');
    expect(penBatteryHint(['baseus', 'pv60'])).toContain('PV60 按上报的电压估算');
  });
});

describe('PV60 standby', () => {
  const pv60 = (over: Partial<Device>): Device => ({ id: 'pv60', name: 'PV60', short: 'PV60', present: true, validation: '', modes: [], ...over });

  it('tells the receiver and the pen apart and never calls a quiet pen an error', () => {
    const now = 10_000;
    const ready = pv60Status(pv60({ standby: { state: 'ready', ready: true, pen_at: null } }), now);
    expect(ready).toMatchObject({ chip: '待命', on: true, receiver: '已就绪', pen: null, hint: PV60_WAKE_HINT, problem: null });
    const lively = pv60Status(pv60({ standby: { state: 'ready', ready: true, pen_at: now - 30, pen_what: 'key' } }), now);
    expect(lively).toMatchObject({ pen: [now - 30, '按键'], hint: null });
    expect(pv60Status(pv60({ standby: { state: 'ready', ready: true, pen_at: now - 600, pen_what: 'reply' } }), now).hint).toBe(PV60_WAKE_HINT);
  });

  it('a PV60 pen never reads 待命 while its receiver handshake runs or keeps failing (B22)', () => {
    const pv = (over: Partial<PenInstance> = {}) => pen({ id: 'pv60:1', model: 'pv60', label: 'PV60', ...over });
    const withStandby = (standby?: Device['standby']) => ({ ...base, devices: [base.devices[0], pv60({ standby })], instances: [pen({}), pv()] });
    const pvItem = (input: RosterInput) => roster(input).find((i) => i.model === 'pv60')!;
    expect(pvItem(withStandby({ state: 'ready', ready: true }))).toMatchObject({ state: 'ready', status: '待命' });
    expect(pvItem(withStandby({ state: 'starting' }))).toMatchObject({ state: 'starting', status: '正在连接接收器' });
    expect(pvItem(withStandby({ state: 'retrying', message: 'PV60 接收器读取失败' })))
      .toMatchObject({ state: 'attention', status: '连接失败 · 自动重试', detail: 'PV60 接收器读取失败' });
    // An older core (no standby) reads as before; voice paused is 已连接 whatever the standby says.
    expect(pvItem(withStandby(undefined)).state).toBe('ready');
    expect(pvItem({ ...withStandby({ state: 'retrying' }), phase: 'disconnected' }).state).toBe('connected');
    // Only the first PV60 receiver stands by; a second one is plugged in, not ready.
    const two = { ...withStandby({ state: 'ready', ready: true }), instances: [pv(), pv({ id: 'pv60:2', label: 'PV60 #2' })] };
    expect(roster(two).map((i) => i.state)).toEqual(['ready', 'connected']);
    // The Baseus pen beside it is unaffected.
    expect(roster(withStandby({ state: 'retrying' }))[0].state).toBe('ready');
  });

  it('says when it is not standing by, and why it failed', () => {
    expect(pv60Status(pv60({ present: false }), 0)).toMatchObject({ chip: '未检测到', on: false, hint: null });
    expect(pv60Status(pv60({}), 0).chip).toBe('启用语音后待命');
    expect(pv60Status(pv60({ standby: { state: 'starting' } }), 0)).toMatchObject({ chip: '正在连接接收器', receiver: '正在握手' });
    expect(pv60Status(pv60({ standby: { state: 'retrying', message: 'PV60 接收器无法打开（可能被其他程序占用）' } }), 0))
      .toMatchObject({ chip: '连接失败 · 自动重试', problem: 'PV60 接收器无法打开（可能被其他程序占用）', hint: null });
  });
});
