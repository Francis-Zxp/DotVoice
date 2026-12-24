import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const bus = vi.hoisted(() => ({
  effects: [] as (() => void | (() => void))[],
  core: (_event: string, _snapshot: unknown) => {},
  call: vi.fn(), status: vi.fn(), ready: vi.fn(), dispatch: vi.fn(),
}));
vi.mock('react', async (original) => {
  const react = await original<typeof import('react')>();
  return { ...react,
    useState: (value: unknown) => react.useState(value === null ? { controller: true } : value),
    useReducer: (_reduce: unknown, value: unknown) => [value, bus.dispatch],
    useEffect: (effect: () => void | (() => void)) => { bus.effects.push(effect); },
  };
});
vi.mock('../lib/store', () => ({ pushLevel: vi.fn() }));
vi.mock('../lib/bridge', () => ({
  onCore: (receive: typeof bus.core) => { bus.core = receive; return Object.assign(() => {}, { ready: Promise.resolve() }); },
  onOverlay: async () => () => {}, call: bus.call,
  shell: { overlayLayout: async () => null, overlayPublish: vi.fn(), overlayShow: vi.fn(), ready: bus.ready, status: bus.status },
}));
import { useOverlayModel } from './useOverlayModel';

const prefs = { overlay: { enabled: true, on_switch: true, linger_seconds: 30 } };
const current = { prefs, state: { phase: 'recording' } };
const old = { prefs, state: { phase: 'idle' } };
const cleanups: (() => void)[] = [];

async function mount() {
  function Controller() { useOverlayModel(vi.fn()); return null; }
  renderToStaticMarkup(createElement(Controller));
  for (const effect of bus.effects.splice(0)) {
    const cleanup = effect();
    if (cleanup) cleanups.push(cleanup);
  }
  await vi.advanceTimersByTimeAsync(0);
}
function ready() {
  bus.core('ready', current);
  expect(bus.dispatch).toHaveBeenCalledWith(expect.objectContaining({ type: 'snapshot', snapshot: current }));
  bus.dispatch.mockClear();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', { setTimeout, clearTimeout });
  bus.ready.mockResolvedValue(undefined);
  bus.status.mockResolvedValue(undefined);
});
afterEach(() => {
  cleanups.splice(0).forEach(cleanup => cleanup());
  vi.resetAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a ready event supersedes the pending capsule snapshot', () => {
  it.each(['resolve', 'reject'])('ignores a late %s without dispatching or retrying', async (outcome) => {
    let reply!: () => void;
    bus.call.mockImplementationOnce(() => new Promise((resolve, reject) => {
      reply = () => outcome === 'resolve' ? resolve(old) : reject(new Error('timeout'));
    }));
    await mount();
    ready();
    reply();
    await vi.advanceTimersByTimeAsync(1000);
    expect(bus.dispatch).not.toHaveBeenCalled();
    expect(bus.call).toHaveBeenCalledTimes(1);
  });

  it('cancels a retry already scheduled before ready', async () => {
    bus.call.mockRejectedValue(new Error('timeout'));
    await mount();
    expect(bus.dispatch).toHaveBeenCalledWith(expect.objectContaining({ type: 'state', phase: 'error' }));
    ready();
    await vi.advanceTimersByTimeAsync(2000);
    expect(bus.call).toHaveBeenCalledTimes(1);
    expect(bus.dispatch).not.toHaveBeenCalled();
  });

  it.each(['ready', 'status'] as const)('ignores the pending shell.%s fallback', async (fallback) => {
    let reply!: (data: unknown) => void;
    bus.call.mockRejectedValue(new Error('timeout'));
    bus[fallback].mockReturnValueOnce(new Promise(resolve => { reply = resolve; }));
    await mount();
    expect(bus[fallback]).toHaveBeenCalledTimes(1);
    ready();
    reply(fallback === 'ready' ? old : { running: false, down: { message: '旧状态' } });
    await vi.advanceTimersByTimeAsync(1000);
    expect(bus.call).toHaveBeenCalledTimes(1);
    expect(bus.dispatch).not.toHaveBeenCalled();
  });
});
