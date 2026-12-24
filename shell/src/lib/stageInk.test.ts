import { afterEach, describe, expect, it, vi } from 'vitest';
import { StageInk } from './stageInk';

const bus = vi.hoisted(() => ({
  core: (_event: string, _data: unknown) => {},
  cursor: (_event: { payload: { x: number; y: number; screen?: string } }) => {},
  invoke: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('./bridge', () => ({
  inTauri: true,
  call: vi.fn(),
  onCore: (callback: typeof bus.core) => { bus.core = callback; },
}));
vi.mock('@tauri-apps/api/core', () => ({ invoke: bus.invoke }));
vi.mock('@tauri-apps/api/event', () => ({
  listen: (event: string, callback: typeof bus.cursor) => { if (event === 'stage://cursor') bus.cursor = callback; },
}));

function canvas() {
  const marks: number[] = [];
  const noop = () => {};
  const context = {
    clearRect: () => { marks.length = 0; },
    arc: (x: number) => marks.push(x),
    moveTo: (x: number) => marks.push(x),
    lineTo: (x: number) => marks.push(x),
    drawImage: (source: { width: number; height: number; marks: number[] }) => {
      if (!source.width || !source.height) throw new Error('drawImage on an empty canvas');
      marks.push(...source.marks);
    },
    createRadialGradient: () => ({ addColorStop: noop }),
    fill: noop, fillRect: noop, beginPath: noop, quadraticCurveTo: noop, stroke: noop,
    save: noop, restore: noop, setTransform: noop,
  };
  return { width: 0, height: 0, style: {}, marks, getContext: () => context };
}

async function stage(width = 1920, height = 1080) {
  vi.resetModules();
  vi.clearAllMocks();
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  let frame: FrameRequestCallback | undefined, now = 0;
  const layers: ReturnType<typeof canvas>[] = [];
  vi.stubGlobal('window', { devicePixelRatio: 1, setTimeout });
  vi.stubGlobal('document', {
    createElement: () => { const layer = canvas(); layers.push(layer); return layer; },
    getElementById: () => ({ append() {} }),
  });
  vi.stubGlobal('addEventListener', vi.fn());
  vi.stubGlobal('innerWidth', width);
  vi.stubGlobal('innerHeight', height);
  vi.stubGlobal('performance', { now: () => now });
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frame = cb; return 1; });
  await import('../stage-main');
  return {
    marks: layers[0].marks,
    cursor: (x: number, screen?: string) => bus.cursor({ payload: { x, y: 20, screen } }),
    draw: (down: boolean) => bus.core('annotate', { action: 'draw', down }),
    tick: () => {
      now += 16;
      vi.advanceTimersByTime(16);
      const pending = frame; frame = undefined; pending?.(now);
    },
  };
}

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('stage ink history', () => {
  it('stores separate strokes in drawing order, including a split while the pen is held', () => {
    const ink = new StageInk();
    ink.selectScreen('0,0');
    ink.start({ x: 5, y: 5 }, 0);
    ink.end();
    ink.start({ x: 1919, y: 60 }, 1);
    ink.selectScreen('1920,0');
    ink.add({ x: 0, y: 60 }, 2);
    ink.end();
    expect(ink.visible()).toEqual([[{ x: 0, y: 60, w: 4.6 }]]);
    ink.selectScreen('0,0');
    expect(ink.visible()).toEqual([[{ x: 5, y: 5, w: 4.6 }], [{ x: 1919, y: 60, w: 4.6 }]]);
    // One press drew both halves: one undo takes both back (0.14.12 took only the half on the other
    // monitor, and the half here needed a second undo).
    expect(ink.undo()).toBe(true);
    expect(ink.visible()).toEqual([[{ x: 5, y: 5, w: 4.6 }]]);
    ink.selectScreen('1920,0');
    expect(ink.visible()).toEqual([]);
    expect(ink.undo()).toBe(false);   // the earlier press was on the other monitor: nothing to repaint here
    expect(ink.hasInk).toBe(false);
  });

  it('clears every monitor at once', () => {
    const ink = new StageInk();
    ink.selectScreen('0,0');
    ink.start({ x: 1919, y: 60 }, 1);
    ink.selectScreen('1920,0');
    ink.add({ x: 0, y: 60 }, 2);
    ink.end();
    expect(ink.clear()).toBe(true);
    ink.selectScreen('0,0');
    expect(ink.visible()).toEqual([]);
    expect(ink.hasInk).toBe(false);
  });

  it('keeps unlabelled preview samples together and accepts a press before the first sample', () => {
    const ink = new StageInk();
    ink.start(null, 0);
    ink.selectScreen(undefined);
    ink.add({ x: 3, y: 4 }, 1);
    ink.selectScreen(undefined);
    ink.add({ x: 5, y: 4 }, 8);
    ink.end();
    expect(ink.visible().map(s => s.map(p => p.x))).toEqual([[3, 5]]);
    expect(ink.undo()).toBe(true);
    expect(ink.hasInk).toBe(false);
  });
});

describe('stage rendering', () => {
  it.each(['0,0', '1920,0'])('discards every segment of a short press released on %s before undoing the last stroke', async (screen) => {
    const s = await stage();
    s.cursor(12, '0,0'); s.draw(true); s.draw(false);
    s.cursor(54, '1920,0'); s.draw(true); s.draw(false);

    s.cursor(100, '0,0'); s.draw(true);
    s.cursor(150, '1920,0'); s.cursor(111, '0,0'); s.tick();
    expect(s.marks).toContain(100);
    s.cursor(120, screen);
    bus.core('annotate', { action: 'undo', down: false }); s.tick();
    expect(s.marks).toEqual(screen === '0,0' ? [12] : [54]);
    for (let i = 0; i < 20; i++) s.tick();
    s.cursor(60, '1920,0'); s.tick();
    expect(s.marks).toEqual([]);
    s.cursor(15, '0,0'); s.tick();
    expect(s.marks).toEqual([12]);
  });

  it('breaks a held stroke at the monitor edge and restores each half on its monitor', async () => {
    const s = await stage();
    s.cursor(1910, '0,0'); s.draw(true); s.cursor(1919, '0,0');
    s.cursor(0, '1920,0'); s.cursor(8, '1920,0'); s.draw(false); s.tick();
    expect(s.marks).toContain(0);
    expect(s.marks).not.toContain(1919);
    s.cursor(45, '0,0'); s.tick();
    expect(s.marks).toContain(1919);
    expect(s.marks).not.toContain(0);
    s.cursor(8, '1920,0'); s.tick();
    expect(s.marks).toContain(0);
    vi.advanceTimersByTime(1000);
    expect(bus.invoke).not.toHaveBeenCalled();   // ink on screen: the stage stays
  });

  it('undoes both halves of a stroke across the monitor edge with one press', async () => {
    const s = await stage();
    s.cursor(12, '0,0'); s.draw(true); s.draw(false);   // an earlier stroke, kept
    s.cursor(1910, '0,0'); s.draw(true); s.cursor(1919, '0,0');
    s.cursor(0, '1920,0'); s.cursor(8, '1920,0'); s.draw(false); s.tick();
    s.cursor(45, '0,0'); s.tick();
    expect(s.marks).toContain(1919);
    bus.core('annotate', { action: 'undo' }); s.tick();
    for (let i = 0; i < 20; i++) s.tick();
    expect(s.marks).toEqual([12]);
    s.cursor(8, '1920,0'); s.tick();
    expect(s.marks).toEqual([]);   // 0.14.12: the other half was taken, this one stayed
    s.cursor(45, '0,0'); s.tick();
    expect(s.marks).toEqual([12]);
  });

  it.each(['laser', 'spotlight'])('keeps a released %s visible while its animation is unfinished', async (tool) => {
    const s = await stage();
    s.cursor(80);
    bus.core('pointer', { tool, active: true });
    for (let i = 0; i < 50; i++) s.tick();
    bus.core('pointer', { tool, active: false });
    vi.advanceTimersByTime(450);
    expect(bus.invoke).not.toHaveBeenCalled();
    for (let i = 0; i < 80; i++) s.tick();
    expect(bus.invoke).toHaveBeenCalledWith('stage_idle');
  });

  it.each([
    ['mode', 'laser'], ['core_exit', 'laser'],
    ['mode', 'spotlight'], ['core_exit', 'spotlight'],
  ])('starts with only the new ink after %s interrupts the %s', async (event, tool) => {
    const s = await stage();
    s.cursor(80, '0,0');
    bus.core('pointer', { tool, active: true });
    for (let i = 0; i < 50; i++) s.tick();
    bus.core(event, { value: 'input' });
    bus.core('mode', { value: 'present' });
    s.cursor(220, '0,0'); s.draw(true); s.tick();
    expect(s.marks).toEqual([220]);
  });

  it('starts the next laser at its new sample without predicting from the previous session', async () => {
    const s = await stage();
    s.cursor(60, '0,0'); s.tick();
    s.cursor(90, '0,0'); s.tick();
    bus.core('mode', { value: 'input' });
    bus.core('mode', { value: 'present' });
    s.cursor(1900, '0,0');
    bus.core('pointer', { tool: 'laser', active: true }); s.tick();
    expect(s.marks).toContain(1900);
    expect(new Set(s.marks)).toEqual(new Set([1900]));
  });

  it.each(['undo', 'clear'])('accepts %s on a zero-sized canvas', async (action) => {
    const s = await stage(0, 0);
    s.cursor(0); s.draw(true); s.draw(false);
    expect(() => bus.core('annotate', { action })).not.toThrow();
    s.tick();
    vi.advanceTimersByTime(450);
    expect(bus.invoke).toHaveBeenCalledWith('stage_idle');
  });

  it.each(['mode', 'core_exit'])('%s drops annotations and pending fades across monitors', async (event) => {
    const s = await stage();
    s.cursor(35, '0,0'); s.draw(true); s.draw(false);
    s.cursor(75, '-1920,0'); s.draw(true); s.draw(false);
    bus.core('annotate', { action: 'undo' }); s.tick();
    expect(s.marks).toContain(75);
    bus.core(event, { value: 'input' }); s.tick();
    expect(s.marks).toEqual([]);
    s.cursor(40, '0,0'); s.tick();
    expect(s.marks).toEqual([]);
  });

  it('fades only the visible part of a global clear and leaves the next monitor clean', async () => {
    const s = await stage();
    s.cursor(12, '0,0'); s.draw(true); s.draw(false);
    s.cursor(54, '0,-1080'); s.draw(true); s.draw(false);
    bus.core('annotate', { action: 'clear' }); s.tick();
    expect(s.marks).toEqual([54]);
    s.cursor(90, '0,0'); s.tick();
    expect(s.marks).toEqual([]);
  });
});
