import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/* A controllable stand-in for lib/bridge, the only path to the core. */
const bus = vi.hoisted(() => ({
  handler: null as null | ((event: string, data: any) => void),
  call: (() => {}) as (...args: any[]) => Promise<any>,
  ready: (() => Promise.resolve(null)) as () => Promise<any>,
  status: (() => Promise.resolve(null)) as () => Promise<any>,
  subscriptions: 0,
}));
vi.mock('./bridge', () => ({
  call: (...args: any[]) => bus.call(...args),
  onCore: (handler: any) => {
    bus.subscriptions++;
    bus.handler = handler;
    return () => {};
  },
  shell: { ready: () => bus.ready(), status: () => bus.status() },
  inTauri: true,
  isMock: false,
  CoreError: class extends Error {},
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

const snap = (phase: string, extra: Record<string, unknown> = {}) => ({
  version: '0.11.6', state: { phase, message: '' }, result: null, usage: null, devices: [], instances: [], selected: 'baseus',
  mode: 'hold', tidepool: {}, destination: 'input', pending_mode: null, prefs: { appearance: {} }, tool: 'mouse',
  bindings: null, live_text: '', armed: true, airmouse_active: false, smoke: false, ...extra,
});
const NOTES = { items: [], tags: [], warning: '' };

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  bus.handler = null;
  bus.subscriptions = 0;
  bus.ready = () => Promise.resolve(null);
  bus.status = () => Promise.resolve(null);
  vi.stubGlobal('window', { setTimeout: (f: () => void, ms: number) => setTimeout(f, ms) });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('connectCore', () => {
  it('does not replace a restarted core ready event with an older in-flight snapshot', async () => {
    const { connectCore, useStore } = await import('./store');
    const snapshot = deferred<any>();
    bus.call = (method: string) => method === 'snapshot' ? snapshot.promise : Promise.resolve(NOTES);
    const done = connectCore();
    bus.handler!('ready', snap('recording', { version: 'new-core', destination: 'notes', selected: 'pv60', mode: 'toggle',
      live_text: '重新连接后的文字', live_source: 'cloud', prefs: { appearance: { theme: 'light' } } }));
    snapshot.resolve(snap('disconnected', { version: 'old-core' }));
    await done;
    expect(useStore.getState()).toMatchObject({ version: 'new-core', state: { phase: 'recording' }, mode: 'notes',
      selected: 'pv60', deviceMode: 'toggle', liveText: '重新连接后的文字', prefs: { appearance: { theme: 'light' } } });
  });

  it('keeps the device recording mode received while a snapshot is pending', async () => {
    const { connectCore, useStore } = await import('./store');
    const snapshot = deferred<any>();
    bus.call = (method: string) => method === 'snapshot' ? snapshot.promise : Promise.resolve(NOTES);
    const done = connectCore();
    bus.handler!('devices', { devices: [], selected: 'pv60', mode: 'toggle' });
    snapshot.resolve(snap('idle'));
    await done;
    expect(useStore.getState()).toMatchObject({ selected: 'pv60', deviceMode: 'toggle' });
  });

  it('does not restart the microphone timer from a stale snapshot after the core exited', async () => {
    const { connectCore, useStore } = await import('./store');
    const snapshot = deferred<any>();
    bus.call = (method: string) => method === 'snapshot' ? snapshot.promise : Promise.resolve(NOTES);
    const done = connectCore();
    bus.handler!('core_exit', { code: 1, restarting: true });
    snapshot.resolve(snap('recording'));
    await done;
    expect(useStore.getState()).toMatchObject({ state: { phase: 'error' }, micAt: null });
  });

  it('keeps events that overtook the snapshot reply', async () => {
    const { connectCore, useStore } = await import('./store');
    const snapshot = deferred<any>();
    bus.call = (method: string) => (method === 'snapshot' ? snapshot.promise : Promise.resolve(NOTES));
    const done = connectCore();
    bus.handler!('state', { phase: 'recording', message: '' });
    bus.handler!('mode', { value: 'notes', pending: null, tool: 'laser' });
    snapshot.resolve(snap('idle', { tidepool: { battery: 80 } }));
    await done;
    const s = useStore.getState();
    expect(s.ready).toBe(true);
    expect(s.state.phase).toBe('recording');
    expect(s.mode).toBe('notes');
    expect(s.tool).toBe('laser');
    // Fields no event touched still come from the snapshot.
    expect(s.tidepool).toEqual({ battery: 80 });
  });

  it('does not apply a startup cache after a current state arrived while it was loading', async () => {
    const { connectCore, useStore } = await import('./store');
    const ready = deferred<any>();
    bus.call = (method: string) => (method === 'snapshot' ? Promise.reject(new Error('点声核心未运行')) : Promise.resolve(NOTES));
    bus.ready = () => ready.promise;
    const done = connectCore();
    await Promise.resolve();
    bus.handler!('state', { phase: 'processing', message: '' });
    ready.resolve(snap('idle', { destination: 'notes', live_text: '启动时的旧文字' }));
    await done;
    expect(useStore.getState()).toMatchObject({ mode: 'input', liveText: '', state: { phase: 'error', message: '点声核心连接异常，正在重试…' } });
  });

  it('a snapshot that fails after a ready changes nothing: no cached state, no error, no retry', async () => {
    const { connectCore, useStore } = await import('./store');
    const snapshot = deferred<any>();
    let attempts = 0;
    bus.call = (method: string) => method === 'snapshot'
      ? ++attempts === 1 ? snapshot.promise : Promise.resolve(snap('recording', { destination: 'notes', live_text: '当前文字' }))
      : Promise.resolve(NOTES);
    bus.ready = vi.fn(() => Promise.resolve(snap('idle', { destination: 'present', live_text: '旧文字' })));
    const done = connectCore();
    bus.handler!('ready', snap('recording', { destination: 'notes', live_text: '当前文字' }));
    snapshot.reject(new Error('点声核心响应超时'));
    await done;
    // 0.14.12: the request went to the core before that one. A running recording read 连接异常 until
    // the next poll.
    expect(bus.ready).not.toHaveBeenCalled();
    expect(useStore.getState()).toMatchObject({ coreDown: null, mode: 'notes', liveText: '当前文字', state: { phase: 'recording', message: '' } });
    await vi.advanceTimersByTimeAsync(3000);
    expect(attempts).toBe(1);
    expect(useStore.getState()).toMatchObject({ mode: 'notes', liveText: '当前文字', state: { phase: 'recording' } });
  });

  it('a retry already due is dropped when a ready comes first', async () => {
    const { connectCore, useStore } = await import('./store');
    let attempts = 0;
    bus.call = (method: string) => method === 'snapshot' ? (attempts++, Promise.reject(new Error('点声核心未运行'))) : Promise.resolve(NOTES);
    await connectCore();
    expect(useStore.getState().state.phase).toBe('error');
    bus.handler!('ready', snap('recording'));
    await vi.advanceTimersByTimeAsync(3000);
    expect(attempts).toBe(1);
    expect(useStore.getState()).toMatchObject({ coreStarts: 1, state: { phase: 'recording' } });
  });

  it('uses the startup cache once for the first screen but keeps retrying for a current snapshot', async () => {
    const { connectCore, useStore } = await import('./store');
    let attempts = 0;
    bus.call = (method: string) => method === 'snapshot'
      ? ++attempts < 3 ? Promise.reject(new Error('点声核心响应超时')) : Promise.resolve(snap('recording', { destination: 'notes' }))
      : Promise.resolve(NOTES);
    bus.ready = vi.fn(() => Promise.resolve(snap('idle', { version: '启动缓存', destination: 'present' })));
    await connectCore();
    expect(useStore.getState()).toMatchObject({ ready: true, version: '启动缓存', mode: 'present', state: { phase: 'error' } });
    await vi.advanceTimersByTimeAsync(1000);
    expect(bus.ready).toHaveBeenCalledTimes(1);
    expect(useStore.getState().state.phase).toBe('error');
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toBe(3);
    expect(useStore.getState()).toMatchObject({ mode: 'notes', state: { phase: 'recording' } });
  });

  it.each([
    ['ready', true], ['ready', false], ['state', true], ['state', false],
  ] as const)('keeps a newer %s while core_status is pending (running: %s)', async (event, running) => {
    const { connectCore, useStore } = await import('./store');
    const status = deferred<any>();
    bus.call = (method: string) => method === 'snapshot' ? Promise.reject(new Error('点声核心响应超时')) : Promise.resolve(NOTES);
    bus.status = () => status.promise;
    const done = connectCore();
    for (let i = 0; i < 8; i++) await Promise.resolve();
    bus.handler!(event, event === 'ready' ? snap('recording') : { phase: 'recording', message: '' });
    status.resolve({ running, ready: false, down: running ? null : { message: '先前的退出原因' } });
    await done;
    expect(useStore.getState()).toMatchObject({ coreDown: null, state: { phase: 'recording', message: '' } });
  });

  it('stops after 60 failed snapshots and no longer says it is retrying', async () => {
    const { connectCore, useStore } = await import('./store');
    let attempts = 0;
    bus.call = (method: string) => {
      if (method !== 'snapshot') return Promise.resolve(NOTES);
      attempts++;
      return Promise.reject(new Error('点声核心响应超时'));
    };
    await connectCore();
    await vi.advanceTimersByTimeAsync(59000);
    expect(attempts).toBe(60);
    expect(useStore.getState().state).toMatchObject({ phase: 'error', message: '点声核心连接异常，请稍后重试' });
    expect(useStore.getState().connectionFailed).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toBe(60);
  });

  it('can reconnect after retries ran out, without another listener or restarting the live core', async () => {
    const { connectCore, retryCoreConnection, useStore } = await import('./store');
    const calls: string[] = [];
    let up = false;
    const recovered = deferred<any>();
    bus.status = () => Promise.resolve({ running: true, ready: false, down: null });
    bus.call = (method: string) => {
      calls.push(method);
      return method === 'snapshot' ? (up ? recovered.promise : Promise.reject(new Error('响应超时'))) : Promise.resolve(NOTES);
    };
    await connectCore();
    await vi.advanceTimersByTimeAsync(59000);
    expect(useStore.getState()).toMatchObject({ ready: false, coreDown: null, connectionFailed: true });
    up = true;
    const retry = retryCoreConnection();
    await retryCoreConnection(); // a second click cannot create another polling loop
    expect(useStore.getState().connectionFailed).toBe(false);
    recovered.resolve(snap('recording', { destination: 'notes', live_text: '还在录音', live_source: 'cloud' }));
    await retry;
    expect(useStore.getState()).toMatchObject({ ready: true, connectionFailed: false, state: { phase: 'recording' }, liveText: '还在录音' });
    expect(bus.subscriptions).toBe(1);
    expect(calls.filter((method) => method === 'snapshot')).toHaveLength(61);
    expect(calls.every((method) => method === 'snapshot' || method === 'notes')).toBe(true);
  });

  it('a current ready event clears an exhausted connection and makes a manual retry unnecessary', async () => {
    const { connectCore, retryCoreConnection, useStore } = await import('./store');
    let snapshots = 0;
    bus.call = (method: string) => {
      if (method !== 'snapshot') return Promise.resolve(NOTES);
      snapshots++;
      return Promise.reject(new Error('响应超时'));
    };
    await connectCore();
    await vi.advanceTimersByTimeAsync(59000);
    bus.handler!('ready', snap('idle'));
    await retryCoreConnection();
    expect(useStore.getState()).toMatchObject({ ready: true, connectionFailed: false });
    expect(snapshots).toBe(60);
  });

  it('loads the notes once the core answers, when the page came up before it', async () => {
    // Real PC 2026-11-01: the page asked for the notes once, before the core ran, and 最近笔记
    // said 还没有笔记 with two notes on disk.
    const { connectCore, useStore } = await import('./store');
    const note = { id: 'a', created: 1, text: '记一条', title: '记一条', source: '', tags: [] };
    let up = false;
    bus.call = (method: string) => !up ? Promise.reject(new Error('点声核心未运行'))
      : Promise.resolve(method === 'snapshot' ? snap('idle') : { ...NOTES, items: [note] });
    await connectCore();
    expect(useStore.getState().notes).toEqual([]);
    // Not "还没有笔记" yet (0.14.9 flashed it for 0.3 s): nobody has answered.
    expect(useStore.getState().notesLoaded).toBe(false);
    up = true;
    await vi.advanceTimersByTimeAsync(1000);
    expect(useStore.getState().notes).toEqual([note]);
    expect(useStore.getState().notesLoaded).toBe(true);
    expect(useStore.getState().notices.filter((n) => n.text.includes('未运行'))).toEqual([]);
  });

  it('a core that only comes up after the snapshots gave up still brings the notes', async () => {
    const { connectCore, useStore } = await import('./store');
    const note = { id: 'a', created: 1, text: '记一条', title: '记一条', source: '', tags: [] };
    let up = false;
    bus.call = () => up ? Promise.resolve({ ...NOTES, items: [note] }) : Promise.reject(new Error('点声核心未运行'));
    await connectCore();
    await vi.advanceTimersByTimeAsync(60000);
    up = true;
    bus.handler!('ready', snap('idle'));
    await vi.advanceTimersByTimeAsync(0);
    expect(useStore.getState().notes).toEqual([note]);
  });

  it('later events are applied normally once the snapshot is in', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    expect(useStore.getState().state.phase).toBe('idle');
    bus.handler!('state', { phase: 'recording', message: '' });
    expect(useStore.getState().state.phase).toBe('recording');
  });
});

describe('core exit', () => {
  it('core_exit and fatal leave no stale phase in the main window', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('state', { phase: 'recording', message: '' });
    useStore.setState({ instances: [{ id: 'a', active: true } as never], tidepool: { recording: true } as never });
    bus.handler!('core_exit', { code: 1, restarting: false });
    expect(useStore.getState()).toMatchObject({ coreDown: '点声核心已退出', state: { phase: 'error', message: '点声核心已退出' } });
    expect(useStore.getState()).toMatchObject({ instances: [{ id: 'a', active: false }], tidepool: { recording: false } });
    bus.handler!('ready', snap('idle'));
    expect(useStore.getState()).toMatchObject({ coreDown: null, state: { phase: 'idle' } });
    bus.handler!('fatal', '另一个点声核心正在运行');
    expect(useStore.getState()).toMatchObject({ coreDown: '另一个点声核心正在运行', state: { phase: 'error' } });
  });
});

describe('core down before the page loaded (WP4 core_status)', () => {
  it('a page that loads after the core went down shows why, from the shell', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => (method === 'snapshot' ? Promise.reject(new Error('点声核心未运行')) : Promise.resolve(NOTES));
    bus.ready = () => Promise.resolve(null);
    bus.status = () => Promise.resolve({ running: false, ready: false, down: { code: 3, restarting: false, message: '另一个点声核心正在运行' } });
    await connectCore();
    expect(useStore.getState()).toMatchObject({ coreDown: '另一个点声核心正在运行', coreRestarting: false, state: { phase: 'error', message: '另一个点声核心正在运行' } });
  });

  it('a running core (or no reason) leaves the page as it was', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => (method === 'snapshot' ? Promise.reject(new Error('点声核心响应超时')) : Promise.resolve(NOTES));
    bus.status = () => Promise.resolve({ running: true, ready: false, down: null });
    await connectCore();
    expect(useStore.getState().coreDown).toBeNull();
  });

  it("a core_exit carries the shell's reason, preferred over the generic words", async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('core_exit', { code: 3, restarting: false, message: '另一个点声核心正在运行' });
    expect(useStore.getState()).toMatchObject({ coreDown: '另一个点声核心正在运行', state: { phase: 'error' } });
    // An older shell without a message: the generic words.
    bus.handler!('core_exit', { code: 1, restarting: true });
    expect(useStore.getState().coreDown).toBe('点声核心意外退出，正在自动重启…');
  });
});

describe('dismissReminder', () => {
  it('keeps the banner when the core could not drop the reminder', async () => {
    const { dismissReminder, useStore } = await import('./store');
    const reminder = { kind: 'released' as const, version: '1.4', url: 'https://example.invalid' };
    useStore.setState({ reminder });
    bus.call = () => Promise.reject(new Error('点声核心响应超时'));
    await dismissReminder();
    expect(useStore.getState().reminder).toBe(reminder);
    expect(useStore.getState().notices.map((n) => n.text)).toEqual(['点声核心响应超时']);
    bus.call = () => Promise.resolve({ ok: true });
    await dismissReminder();
    expect(useStore.getState().reminder).toBeNull();
  });

  it('does not clear a newer reminder that arrived meanwhile', async () => {
    const { dismissReminder, useStore } = await import('./store');
    const reply = deferred<any>();
    useStore.setState({ reminder: { kind: 'closed' as const, url: 'https://example.invalid' } });
    bus.call = () => reply.promise;
    const done = dismissReminder();
    const newer = { kind: 'released' as const, version: '1.5', url: 'https://example.invalid' };
    useStore.setState({ reminder: newer });
    reply.resolve({ ok: true });
    await done;
    expect(useStore.getState().reminder).toBe(newer);
  });
});

describe('refreshNotes', () => {
  it('never shows "undefined" when the call fails without a message', async () => {
    const { useStore } = await import('./store');
    bus.call = () => Promise.reject('点声核心未运行');
    await useStore.getState().refreshNotes();
    expect(useStore.getState().notices.map((n) => n.text)).toEqual(['笔记列表未能刷新，请重试。']);
    expect(useStore.getState().notesLoaded).toBe(false);
  });

  const note = (id: string) => ({ id, created: 1, tags: [], title: id, source: id, text: id });

  it('puts a long library together out of its replies, and shows it once it is complete', async () => {
    const { useStore } = await import('./store');
    const second = deferred<any>();
    const asked: unknown[] = [];
    bus.call = (_method: string, params?: any) => {
      asked.push(params?.page ?? null);
      return !params ? Promise.resolve({ items: [note('a')], tags: ['组会'], warning: '提醒', next: 'x:0' })
        : params.page === 'x:0' ? second.promise : Promise.resolve({ items: [note('c')] });
    };
    useStore.setState({ notes: [note('old'), note('older')] as any, notesLoaded: true });
    const done = useStore.getState().refreshNotes();
    for (let i = 0; i < 5; i++) await Promise.resolve();
    expect(useStore.getState().notes).toHaveLength(2);  // never shrinks to the first reply for a moment
    second.resolve({ items: [note('b')], next: 'x:1' });
    await done;
    expect(asked).toEqual([null, 'x:0', 'x:1']);
    expect(useStore.getState()).toMatchObject({ tags: ['组会'], notesWarning: '提醒' });
    expect(useStore.getState().notes.map((n) => n.id)).toEqual(['a', 'b', 'c']);
  });

  it('starts again when the listing is gone, and gives up with the list as it was', async () => {
    const { useStore } = await import('./store');
    let listings = 0;
    bus.call = (_method: string, params?: any) => Promise.resolve(!params ? { items: [note('a' + ++listings)], next: `${listings}:0` }
      : params.page === '1:0' ? { items: [], stale: true } : { items: [note('b')] });
    await useStore.getState().refreshNotes();
    expect(useStore.getState().notes.map((n) => n.id)).toEqual(['a2', 'b']);
    bus.call = (_method: string, params?: any) => params ? Promise.reject(new Error('点声核心响应超时')) : Promise.resolve({ items: [note('z')], next: 'q:0' });
    await useStore.getState().refreshNotes();
    expect(useStore.getState().notes.map((n) => n.id)).toEqual(['a2', 'b']);
    expect(useStore.getState().notices.map((n) => n.text)).toContain('点声核心响应超时');
  });

  it('an empty answer counts as loaded: then the page may say 还没有笔记', async () => {
    const { useStore } = await import('./store');
    bus.call = () => Promise.resolve(NOTES);
    await useStore.getState().refreshNotes();
    expect(useStore.getState()).toMatchObject({ notes: [], notesLoaded: true });
  });
});

describe('saved keys', () => {
  it('a new key counts as a change even when it looks like the old one', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    const masked = { 'dashscope.api_key': { set: true, masked: '••••abcd' } };
    bus.handler!('secrets', { secrets: masked, revision: 3 });
    expect(useStore.getState()).toMatchObject({ secrets: masked, secretsRev: 3 });
    bus.handler!('secrets', { secrets: masked, revision: 4 });
    expect(useStore.getState().secretsRev).toBe(4);
    bus.handler!('secrets', {});  // nothing in it: nothing changes
    expect(useStore.getState()).toMatchObject({ secrets: masked, secretsRev: 4 });
  });
});

describe('notices', () => {
  it('a failed copy from the "文字没能输入" notice says so instead of failing silently', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('result', { text: '我要评论', destination: 'input', not_typed: 'refused', copied: false });
    const kept = useStore.getState().notices.at(-1)!;
    expect(kept.action?.label).toBe('复制');
    bus.call = () => Promise.reject(new Error('剪贴板被其他程序占用'));
    kept.action!.run();
    for (let i = 0; i < 5; i++) await Promise.resolve();  // the rejected call settles (no notice timers run)
    expect(useStore.getState().notices.map((n) => n.text)).toContain('剪贴板被其他程序占用');
  });

  it('a low battery names the pen when several are plugged in', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('battery_alert', { percent: 18, instance: 'baseus:7b21e4d9', label: 'BS-OH085 #2' });
    bus.handler!('battery_alert', { percent: 12 });
    expect(useStore.getState().notices.map((n) => n.text)).toEqual(['BS-OH085 #2 电量 18%，建议充电', 'BS-OH085 电量 12%，建议充电']);
  });
});

describe('devices', () => {
  it('a device event carries the recording mode (the PV60 defaults to 单击切换)', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('disconnected') : NOTES);
    await connectCore();
    expect(useStore.getState().deviceMode).toBe('hold');
    bus.handler!('devices', { devices: [], selected: 'pv60', mode: 'toggle' });
    expect(useStore.getState()).toMatchObject({ selected: 'pv60', deviceMode: 'toggle' });
    bus.handler!('devices', { devices: [], selected: 'pv60' });  // an older core: the mode stays
    expect(useStore.getState().deviceMode).toBe('toggle');
  });
});

describe('phase timing', () => {
  it('records when a phase began, and a repeated phase (whisper boosting began) keeps it', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('state', { phase: 'recording', message: '' });
    const started = useStore.getState().phaseAt;
    vi.advanceTimersByTime(3000);
    bus.handler!('state', { phase: 'recording', message: '', whisper: true });
    expect(useStore.getState().phaseAt).toBe(started);
    bus.handler!('state', { phase: 'processing', message: '' });
    expect(useStore.getState().phaseAt).toBe(started + 3000);
    // A snapshot in the same phase (the core restarted its UI link) keeps the start too.
    vi.advanceTimersByTime(500);
    useStore.getState().apply(snap('processing') as any);
    expect(useStore.getState().phaseAt).toBe(started + 3000);
  });

  it('a PV60 recording counts from the moment its microphone is live, not from the warm-up', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('state', { phase: 'recording', message: '', mic: 'warming' });
    expect(useStore.getState().micAt).toBeNull();
    vi.advanceTimersByTime(700);
    bus.handler!('state', { phase: 'recording', message: '', mic: 'slow' });
    expect(useStore.getState().micAt).toBeNull();
    vi.advanceTimersByTime(300);
    bus.handler!('state', { phase: 'recording', message: '', mic: 'live' });
    const live = useStore.getState().micAt;
    expect(live).toBe(useStore.getState().phaseAt + 1000);
    vi.advanceTimersByTime(2000);
    bus.handler!('state', { phase: 'recording', message: '正在收尾…', mic: 'live', tail: true });
    expect(useStore.getState().micAt).toBe(live);
    bus.handler!('state', { phase: 'processing', message: '' });
    expect(useStore.getState().micAt).toBeNull();
    // A Baseus recording (no mic state) is live at once.
    bus.handler!('state', { phase: 'recording', message: '' });
    expect(useStore.getState().micAt).toBe(useStore.getState().phaseAt);
  });

  it('remembers whether the shell restarts an exited core by itself', async () => {
    const { connectCore, useStore } = await import('./store');
    bus.call = (method: string) => Promise.resolve(method === 'snapshot' ? snap('idle') : NOTES);
    await connectCore();
    bus.handler!('core_exit', { code: 1, restarting: true });
    expect(useStore.getState()).toMatchObject({ coreRestarting: true, coreDown: '点声核心意外退出，正在自动重启…' });
    bus.handler!('core_exit', { code: 1, restarting: false });
    expect(useStore.getState().coreRestarting).toBe(false);
    bus.handler!('ready', snap('idle'));
    expect(useStore.getState()).toMatchObject({ coreRestarting: false, coreDown: null });
  });
});
