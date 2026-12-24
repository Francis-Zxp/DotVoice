import { afterEach, describe, expect, it, vi } from 'vitest';
import { FrameWatchdog, glassMode, installGlassPolicy } from './glassPolicy';

afterEach(() => vi.unstubAllGlobals());

describe('glass accessibility policy', () => {
  const allowed = { theme: 'glass', supported: true, transparency: false, contrast: false, forced: false, reduced: false, lite: false };
  it('limits optics to the glass theme and a supported browser', () => {
    expect(glassMode(allowed)).toBe('full');
    for (const theme of ['system', 'light', 'dark']) expect(glassMode({ ...allowed, theme })).toBe('off');
    expect(glassMode({ ...allowed, supported: false })).toBe('solid');
  });
  it('uses solid material for each accessibility override, even when lite is saved', () => {
    for (const key of ['transparency', 'contrast', 'forced', 'reduced'] as const) {
      expect(glassMode({ ...allowed, [key]: true, lite: true })).toBe('solid');
    }
    expect(glassMode({ ...allowed, lite: true })).toBe('lite');
  });
});

function environment() {
  const classes = new Set<string>();
  const classList = { contains: (name: string) => classes.has(name), toggle: (name: string, value: boolean) => value ? classes.add(name) : classes.delete(name) };
  const document = Object.assign(new EventTarget(), { documentElement: { classList }, hidden: false });
  const window = new EventTarget();
  const media = Array.from({ length: 3 }, () => Object.assign(new EventTarget(), { matches: false }));
  const values = new Map<string, string>(), callbacks = new Map<number, FrameRequestCallback>();
  let sequence = 0, now = 0;
  vi.stubGlobal('document', document); vi.stubGlobal('window', window);
  vi.stubGlobal('CSS', { supports: () => true });
  vi.stubGlobal('localStorage', { getItem: (key: string) => values.get(key), setItem: (key: string, value: string) => values.set(key, value) });
  vi.stubGlobal('matchMedia', (query: string) => media[query.includes('transparency') ? 0 : query.includes('contrast') ? 1 : 2]);
  vi.stubGlobal('performance', { now: () => now });
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callbacks.set(++sequence, callback); return sequence; });
  vi.stubGlobal('cancelAnimationFrame', (id: number) => callbacks.delete(id));
  return { classes, document, window, media, values, callbacks, step(ms: number) {
    now += ms;
    const pending = [...callbacks.values()]; callbacks.clear(); pending.forEach(callback => callback(now));
  } };
}

describe('live glass policy', () => {
  const appearance = { theme: 'glass' as const, reduced_motion: false };
  it('responds to every system accessibility setting and removes its listeners on cleanup', () => {
    const env = environment(), stop = installGlassPolicy(appearance);
    expect(env.classes.has('lg')).toBe(true);
    for (const media of env.media) {
      media.matches = true; media.dispatchEvent(new Event('change'));
      expect(env.classes.has('lg-solid')).toBe(true); expect(env.classes.has('lg')).toBe(false);
      media.matches = false; media.dispatchEvent(new Event('change'));
      expect(env.classes.has('lg')).toBe(true);
    }
    stop();
    env.media[0].matches = true; env.media[0].dispatchEvent(new Event('change'));
    expect(env.classes.has('lg')).toBe(true);
  });

  it('stays idle without activity and persists lite mode after three seconds of slow motion', () => {
    const env = environment(), stop = installGlassPolicy(appearance);
    expect(env.callbacks.size).toBe(0);
    env.window.dispatchEvent(new CustomEvent('lg-activity', { detail: 3300 }));
    for (let i = 0; i < 130; i++) env.step(24);
    expect(env.classes.has('lg-lite')).toBe(true); expect(env.classes.has('lg')).toBe(false);
    expect(env.values.get('dotvoice.glass-lite')).toBe('1');
    expect(env.callbacks.size).toBe(0);
    stop();
    const restore = installGlassPolicy(appearance);
    expect(env.classes.has('lg-lite')).toBe(true);
    restore();
  });

  it('stops sampling once smooth motion passes, and never counts a hidden interval', () => {
    const env = environment(), stop = installGlassPolicy(appearance);
    env.window.dispatchEvent(new CustomEvent('lg-activity', { detail: 3300 }));
    env.step(16);
    env.document.hidden = true; env.document.dispatchEvent(new Event('visibilitychange'));
    expect(env.callbacks.size).toBe(0);
    env.step(10_000);
    env.document.hidden = false; env.document.dispatchEvent(new Event('visibilitychange'));
    env.window.dispatchEvent(new CustomEvent('lg-activity', { detail: 3300 }));
    env.document.dispatchEvent(new Event('scroll'));
    expect(env.callbacks.size).toBe(0);   // just awake (lib/rest): slow frames now say nothing about the PC
    env.step(1000);
    env.window.dispatchEvent(new CustomEvent('lg-activity', { detail: 3300 }));
    for (let i = 0; i < 195; i++) env.step(16);
    expect(env.classes.has('lg')).toBe(true);
    env.window.dispatchEvent(new CustomEvent('lg-activity', { detail: 500 }));
    expect(env.callbacks.size).toBe(0);
    stop();
  });
});

describe('active animation frame watchdog', () => {
  it('samples three seconds before deciding, and ignores one slow warm-up frame', () => {
    const watch = new FrameWatchdog();
    expect(watch.sample(60)).toBeNull();
    for (let i = 0; i < 183; i++) expect(watch.sample(16)).toBeNull();
    expect(watch.sample(16)).toBe(false);
    expect(watch.sample(40)).toBeNull();
  });
  it('switches to lite only when more than ten percent of active frames exceed 20 ms', () => {
    const watch = new FrameWatchdog();
    let result: boolean | null = null;
    for (let i = 0; result === null; i++) result = watch.sample(i % 5 === 0 ? 24 : 16);
    expect(result).toBe(true);
    const smooth = new FrameWatchdog();
    let fine: boolean | null = null;
    for (let i = 0; fine === null; i++) fine = smooth.sample(i % 11 === 0 ? 24 : 16);
    expect(fine).toBe(false);
  });
});
