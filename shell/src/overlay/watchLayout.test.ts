import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const shell = vi.hoisted(() => ({ tell: null as null | ((layout: unknown) => void), ask: vi.fn(), stopped: 0 }));
vi.mock('../lib/bridge', () => ({
  call: vi.fn(), onCore: vi.fn(),
  onOverlay: async (_event: string, handler: (layout: unknown) => void) => { shell.tell = handler; return () => { shell.stopped++; }; },
  shell: { overlayLayout: () => shell.ask() },
}));
import { ASK_AGAIN_MS, watchLayout } from './useOverlayModel';

const off = { anchor: 'top-center', controller: true, active: false, monitor: null };
const on = { ...off, active: true, monitor: 'main' };

describe('the capsule learns that it is in use', () => {
  beforeEach(() => { vi.useFakeTimers(); vi.stubGlobal('window', { setTimeout }); shell.ask.mockReset(); shell.stopped = 0; });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('asked a moment too early and never told: it asks again (0.14.14 stayed blank)', async () => {
    shell.ask.mockResolvedValueOnce(off).mockResolvedValue(on);
    const take = vi.fn();
    watchLayout(take);
    await vi.advanceTimersByTimeAsync(0);
    expect(take).toHaveBeenLastCalledWith(off);
    await vi.advanceTimersByTimeAsync(ASK_AGAIN_MS[0]);
    expect(take).toHaveBeenLastCalledWith(on);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(shell.ask).toHaveBeenCalledTimes(2);  // and then leaves it alone
  });

  it('asks once when it is in use from the start', async () => {
    shell.ask.mockResolvedValue(on);
    watchLayout(vi.fn());
    await vi.advanceTimersByTimeAsync(60_000);
    expect(shell.ask).toHaveBeenCalledTimes(1);
  });

  it('an event wins over an answer still on its way, and ends the asking', async () => {
    let answer!: (layout: unknown) => void;
    shell.ask.mockImplementationOnce(() => new Promise((done) => { answer = done; }));
    const take = vi.fn();
    watchLayout(take);
    await vi.advanceTimersByTimeAsync(0);
    shell.tell!(on);
    answer(off);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(take.mock.calls).toEqual([[on]]);
    expect(shell.ask).toHaveBeenCalledTimes(1);
  });

  it('survives a question without an answer', async () => {
    shell.ask.mockRejectedValueOnce(new Error('ipc')).mockResolvedValue(on);
    const take = vi.fn();
    watchLayout(take);
    await vi.advanceTimersByTimeAsync(ASK_AGAIN_MS[0]);
    expect(take.mock.calls).toEqual([[on]]);
  });

  it('gives up in the end, and stops with the page', async () => {
    shell.ask.mockResolvedValue(off);
    watchLayout(vi.fn());
    await vi.advanceTimersByTimeAsync(120_000);
    expect(shell.ask).toHaveBeenCalledTimes(1 + ASK_AGAIN_MS.length);
    shell.ask.mockClear();
    const stop = watchLayout(vi.fn());
    await vi.advanceTimersByTimeAsync(0);
    stop();
    await vi.advanceTimersByTimeAsync(120_000);
    expect(shell.ask).toHaveBeenCalledTimes(1);
    expect(shell.stopped).toBe(1);
  });
});
