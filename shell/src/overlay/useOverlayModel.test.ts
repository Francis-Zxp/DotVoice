import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Model } from './machine';

const hooks = vi.hoisted(() => ({ slots: [] as any[], cursor: 0, effects: [] as (() => void)[], dirty: false }));
const bus = vi.hoisted(() => ({ core: new Set<(event: string, data: any) => void>(), mode: 'input',
  layout: null as null | (() => void), controller: true, publish: vi.fn(),
  call: null as null | (() => Promise<any>), ready: vi.fn(), status: vi.fn() }));
vi.mock('react', () => ({
  useRef: (value: unknown) => {
    const index = hooks.cursor++;
    return hooks.slots[index] ??= { current: value };
  },
  useState: (value: unknown) => stateHook(value),
  useReducer: (reduce: (model: any, event: any) => any, initial: unknown) => {
    const [model, set] = stateHook(initial);
    return [model, (event: unknown) => set((previous: unknown) => reduce(previous, event))];
  },
  useEffect: (effect: () => void | (() => void), deps: unknown[]) => {
    const index = hooks.cursor++, before = hooks.slots[index];
    if (!before || deps.some((dep, i) => !Object.is(dep, before.deps[i]))) {
      hooks.slots[index] = { deps, cleanup: before?.cleanup };
      hooks.effects.push(() => { before?.cleanup?.(); hooks.slots[index].cleanup = effect(); });
    }
  },
  useCallback: (callback: unknown) => callback,
}));
vi.mock('../lib/store', () => ({ pushLevel: vi.fn() }));
vi.mock('../lib/bridge', () => ({
  onCore: (handler: (event: string, data: any) => void) => { bus.core.add(handler); return () => bus.core.delete(handler); },
  onOverlay: async () => () => {},
  call: () => bus.call ? bus.call() : Promise.resolve({ destination: bus.mode, pending_mode: null, armed: false, tool: 'laser',
    state: { phase: 'disconnected', message: '' }, live_text: '', live_source: null,
    prefs: { overlay: { enabled: true, on_switch: true, linger_seconds: 30 }, appearance: {} } }),
  shell: {
    overlayLayout: () => new Promise((done) => { bus.layout = () => done({ controller: bus.controller, active: true }); }),
    overlaySnapshot: async () => null,
    overlayPublish: (...args: unknown[]) => bus.publish(...args),
    overlayShow: vi.fn(), overlayHide: vi.fn(),
    ready: async () => bus.ready(), status: async () => bus.status(),
  },
}));
import { useOverlayModel } from './useOverlayModel';

function stateHook(value: unknown): [any, (next: any) => void] {
  const index = hooks.cursor++;
  hooks.slots[index] ??= { value };
  return [hooks.slots[index].value, (next: unknown) => {
    const previous = hooks.slots[index].value;
    const value = typeof next === 'function' ? next(previous) : next;
    if (!Object.is(previous, value)) { hooks.slots[index].value = value; hooks.dirty = true; }
  }];
}
const appearance = () => {};
function render() {
  let model!: Model;
  do {
    hooks.dirty = false; hooks.cursor = 0;
    model = useOverlayModel(appearance).model;
    const effects = hooks.effects; hooks.effects = []; effects.forEach(effect => effect());
  } while (hooks.dirty);
  return model;
}
async function settle() {
  for (let i = 0; i < 12; i++) { await Promise.resolve(); if (hooks.dirty) render(); }
  return render();
}

afterEach(() => {
  for (const slot of hooks.slots) slot?.cleanup?.();
  hooks.slots = []; hooks.effects = []; hooks.cursor = 0; hooks.dirty = false;
  bus.core.clear(); bus.mode = 'input'; bus.controller = true; bus.layout = null; bus.publish.mockClear();
  bus.call = null; bus.ready.mockReset(); bus.status.mockReset();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const snapshot = (phase: string, mode = 'input') => ({ destination: mode, pending_mode: null, armed: true, tool: 'mouse',
  state: { phase, message: '' }, live_text: phase === 'recording' ? '当前文字' : '', live_source: 'doubao',
  prefs: { overlay: { enabled: true, on_switch: true, linger_seconds: 30 }, appearance: {} } });

describe('capsule snapshot recovery', () => {
  it('a timed-out snapshot changes nothing once a ready has come', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    let reject!: (error: Error) => void, attempts = 0;
    const first = new Promise((_, fail) => { reject = fail; });
    bus.call = () => ++attempts === 1 ? first : Promise.resolve(snapshot('recording', 'notes'));
    bus.ready.mockResolvedValue(snapshot('idle', 'present'));
    render();
    await settle();
    bus.layout!();
    await settle();
    for (const handler of bus.core) handler('ready', snapshot('recording', 'notes'));
    // 0.14.12: the request went to the core before this one. It used to turn the running recording
    // into 连接异常 until the next poll.
    reject(new Error('点声核心响应超时'));
    expect(await settle()).toMatchObject({ phase: 'recording', mode: 'notes', view: 'note', text: '当前文字', chip: null });
    expect(bus.ready).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3000);
    expect(await settle()).toMatchObject({ phase: 'recording', mode: 'notes', view: 'note', text: '当前文字' });
    expect(attempts).toBe(1);
  });

  it('uses a startup cache once but continues retrying until a current snapshot arrives', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    let attempts = 0;
    bus.call = () => ++attempts < 3 ? Promise.reject(new Error('点声核心响应超时')) : Promise.resolve(snapshot('recording', 'notes'));
    bus.ready.mockResolvedValue(snapshot('idle', 'present'));
    render();
    await settle();
    bus.layout!();
    expect(await settle()).toMatchObject({ phase: 'error', mode: 'present', chip: { kind: 'error', text: '点声核心连接异常，正在重试…' } });
    await vi.advanceTimersByTimeAsync(1000);
    expect(bus.ready).toHaveBeenCalledTimes(1);
    expect((await settle()).phase).toBe('error');
    await vi.advanceTimersByTimeAsync(1000);
    expect(await settle()).toMatchObject({ phase: 'recording', mode: 'notes', view: 'note' });
    expect(attempts).toBe(3);
  });

  it.each([
    ['ready', true], ['ready', false], ['state', true], ['state', false],
  ] as const)('keeps a newer %s while core_status is pending (running: %s)', async (event, running) => {
    vi.useFakeTimers();
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    let reply!: (value: unknown) => void;
    bus.call = () => Promise.reject(new Error('点声核心响应超时'));
    bus.status.mockImplementation(() => new Promise(done => { reply = done; }));
    render();
    await settle();
    bus.layout!();
    await settle();
    for (const handler of bus.core) handler(event, event === 'ready' ? snapshot('recording') : { phase: 'recording', message: '' });
    reply({ running, ready: false, down: running ? null : { message: '先前的退出原因' } });
    expect(await settle()).toMatchObject({ phase: 'recording', view: 'live', chip: null });
  });

  it('stops after 60 failed snapshots and no longer says it is retrying', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    let attempts = 0;
    bus.call = () => { attempts++; return Promise.reject(new Error('点声核心响应超时')); };
    render();
    await settle();
    bus.layout!();
    await settle();
    await vi.advanceTimersByTimeAsync(59000);
    expect(attempts).toBe(60);
    expect(await settle()).toMatchObject({ phase: 'error', chip: { kind: 'error', text: '点声核心连接异常，请稍后重试' } });
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toBe(60);
  });
});

describe('capsule startup events', () => {
  it('shows the first mode switch received while the controller layout is still loading', async () => {
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    render();
    await settle();
    bus.mode = 'notes';
    for (const handler of bus.core) handler('mode', { value: 'notes', pending: null, armed: false, source: 'key', tool: 'laser' });
    bus.layout!();
    const model = await settle();
    expect(model).toMatchObject({ view: 'chip', mode: 'notes', chip: { kind: 'mode', mode: 'notes' } });
    for (const mode of ['present', 'input']) {
      for (const handler of bus.core) handler('mode', { value: mode, pending: null, armed: false, source: 'key', tool: 'laser' });
      expect((await settle()).chip?.mode).toBe(mode);
    }
  });

  it('does not turn a mirror into a controller when startup events are queued', async () => {
    vi.stubGlobal('window', { setTimeout, clearTimeout });
    bus.controller = false;
    render();
    await settle();
    for (const handler of bus.core) handler('mode', { value: 'notes', pending: null, armed: false, source: 'key' });
    bus.layout!();
    expect((await settle()).view).toBe('hidden');
    expect(bus.publish).not.toHaveBeenCalled();
  });
});
