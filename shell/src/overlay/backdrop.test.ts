import { afterEach, describe, expect, it, vi } from 'vitest';
import { invoke } from '@tauri-apps/api/core';
import { captureBackdrop, glassTextures, HINT_LUMINANCE, linearLuminance, material, sampleTone } from './backdrop';

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));
vi.mock('../lib/bridge', () => ({ inTauri: true }));
afterEach(() => vi.unstubAllGlobals());

describe('capsule backdrop and readable material', () => {
  it('requests one source pixel for every CSS pixel, without multiplying by DPI', async () => {
    vi.stubGlobal('innerWidth', 500);
    vi.stubGlobal('devicePixelRatio', 1.5);
    const buffer = new ArrayBuffer(12);
    new DataView(buffer).setUint32(0, 1, true);
    new DataView(buffer).setUint32(4, 1, true);
    vi.mocked(invoke).mockResolvedValueOnce(buffer);
    vi.stubGlobal('ImageData', class {});
    vi.stubGlobal('document', { createElement: () => ({ getContext: () => ({ putImageData: vi.fn() }) }) });
    expect(await captureBackdrop()).not.toBeNull();
    expect(invoke).toHaveBeenLastCalledWith('overlay_backdrop', { width: 500 });
  });

  it('samples linear luminance and its percentiles from the blurred source', () => {
    vi.stubGlobal('innerWidth', 3);
    vi.stubGlobal('innerHeight', 1);
    const image = { width: 3, height: 1, getContext: () => ({ getImageData: () => ({
      data: new Uint8ClampedArray([0, 0, 0, 255, 128, 128, 128, 255, 255, 255, 255, 255]),
    }) }) } as unknown as HTMLCanvasElement;
    const tone = sampleTone(image, { x: 0, y: 0, w: 3, h: 1 });
    expect(tone.mean).toBeCloseTo((1 + .21586) / 3, 4);
    expect(tone.p10).toBeCloseTo(0, 2);
    expect(tone.p90).toBeCloseTo(1, 2);
    expect(linearLuminance(128, 128, 128)).toBeCloseTo(.21586, 4);
  });

  it('flips small glass on bright/dark backdrops with hysteresis, while notes keep their theme', () => {
    const tone = (mean: number) => ({ mean, p10: mean, p90: mean, busy: 0 });
    expect(material(tone(.8), true, 'light', 'light').ink).toBe('dark');
    expect(material(tone(.1), true, 'dark', 'dark').ink).toBe('light');
    expect(material(tone(.45), true, 'light', 'dark').ink).toBe('dark');
    expect(material(tone(.8), false, 'light', 'dark').ink).toBe('light');
  });

  it('washes neutral white and black backdrops without relying on contrast to add a veil', () => {
    for (const mean of [0, 1]) {
      const m = material({ mean, p10: mean, p90: mean, busy: 1 }, true, 'light', 'light');
      expect(m.tint[3]).toBeGreaterThanOrEqual(.18);
      expect(m.tint[3]).toBeLessThanOrEqual(.24);
    }
  });

  it('dissolves document clouds inside pills and notes without changing their ink or rim tint', () => {
    const document = { mean: .9, p10: .7, p90: 1, busy: .5, color: [.95, .95, .95] as [number, number, number] };
    for (const small of [true, false]) {
      const m = material(document, small, 'light', 'light');
      expect(m.ink).toBe(small ? 'dark' : 'light');
      expect(m.interiorVeil).toBeCloseTo(.9, 8);
      // The same blurred heading/paper variation becomes at most a faint, even haze.
      const spread = (1 - m.tint[3]) * (1 - m.interiorVeil);
      expect(spread).toBeLessThan(.08);
      if (small) {
        const tintY = linearLuminance(...m.tint.slice(0, 3).map(c => c * 255) as [number, number, number]);
        const cloud = .35 * (1 - m.tint[3]) + tintY * m.tint[3];
        expect(cloud * (1 - m.interiorVeil) + tintY * m.interiorVeil).toBeGreaterThan(.9);
        expect(m.tint[3]).toBeCloseTo(.234, 8);
      }
    }
  });

  it('leaves IDE, midtone neutral and saturated photo interiors unchanged', () => {
    for (const tone of [
      { mean: .03, p10: .01, p90: .08, busy: .7, color: [.18, .19, .2] },
      { mean: .6, p10: .5, p90: .7, busy: .2, color: [.8, .8, .8] },
      { mean: .9, p10: .7, p90: 1, busy: .8, color: [.9, .6, .3] },
    ]) {
      for (const small of [true, false]) {
        expect(material({ ...tone, color: tone.color as [number, number, number] }, small, 'light', 'light').interiorVeil).toBe(0);
      }
    }
  });

  it('introduces the document interior veil gradually as neutral backdrops brighten', () => {
    const veil = (mean: number) => material({ mean, p10: mean, p90: mean, busy: 0 }, true, 'dark', 'dark').interiorVeil;
    expect(veil(.65)).toBe(0);
    expect(veil(.75)).toBeCloseTo(.45, 8);
    expect(veil(.85)).toBeCloseTo(.9, 8);
    expect(veil(1)).toBeCloseTo(.9, 8);
  });

  it('chooses the ink requiring less veil on a mixed photo, with a small hysteresis', () => {
    const photo = { mean: .4, p10: .26, p90: .85, busy: 1 };
    const selected = material(photo, true, 'light', 'light');
    const light = material(photo, false, 'light', 'light');
    expect(selected.ink).toBe('dark');
    expect(selected.tint[3]).toBeLessThan(light.tint[3] / 2);
    const balanced = { mean: .18, p10: .15, p90: .22, busy: 0 };
    expect(material(balanced, true, 'light', 'dark').ink).toBe('dark');
    expect(material(balanced, true, 'dark', 'light').ink).toBe('light');
  });

  it('uses the backdrop hue and only the calculated contrast floor', () => {
    const t = { mean: .3, p10: .05, p90: .8, busy: 1, color: [.9, .3, .6] as [number, number, number] };
    const m = material(t, false, 'dark', 'dark');
    expect(m.tint[0]).toBeGreaterThan(m.tint[2]);
    expect(m.tint[2]).toBeGreaterThan(m.tint[1]);
    const y = linearLuminance(...m.tint.slice(0, 3).map(c => c * 255) as [number, number, number]);
    expect(m.tint[3]).toBeCloseTo((m.minLuminance - t.p10) / (y - t.p10), 6);
  });

  it('samples the backdrop colour in linear light instead of losing its hue', () => {
    vi.stubGlobal('innerWidth', 2);
    vi.stubGlobal('innerHeight', 1);
    const image = { width: 2, height: 1, getContext: () => ({ getImageData: () => ({
      data: new Uint8ClampedArray([255, 0, 0, 255, 0, 0, 255, 255]),
    }) }) } as unknown as HTMLCanvasElement;
    const tone = sampleTone(image, { x: 0, y: 0, w: 2, h: 1 });
    expect(tone).toMatchObject({ color: [expect.closeTo(.73536, 4), 0, expect.closeTo(.73536, 4)] });
  });

  it('dissolves interior text with 10/12 CSS px blur while keeping a sharp refraction source', () => {
    vi.stubGlobal('innerWidth', 500);
    const filters: string[] = [];
    vi.stubGlobal('document', { createElement: () => ({ getContext: () => ({
      drawImage: vi.fn(), set filter(value: string) { if (value !== 'none') filters.push(value); },
    }) }) });
    const image = { width: 500, height: 580 } as HTMLCanvasElement;
    const first = glassTextures(image);
    expect(filters).toEqual(['blur(0.5px) saturate(1.15) brightness(1)', 'blur(10px) saturate(1.15) brightness(1)', 'blur(12px) saturate(1.12) brightness(1)']);
    expect(glassTextures(image)).toBe(first);
    expect(filters).toHaveLength(3);
  });

  it('scales the baked interior blur with capture pixels, independently of display DPI', () => {
    vi.stubGlobal('innerWidth', 500);
    vi.stubGlobal('devicePixelRatio', 1.5);
    const filters: string[] = [];
    vi.stubGlobal('document', { createElement: () => ({ getContext: () => ({
      drawImage: vi.fn(), set filter(value: string) { if (value !== 'none') filters.push(value); },
    }) }) });
    glassTextures({ width: 1000, height: 1160 } as HTMLCanvasElement);
    expect(filters).toEqual(['blur(1px) saturate(1.15) brightness(1)', 'blur(20px) saturate(1.15) brightness(1)', 'blur(24px) saturate(1.12) brightness(1)']);
  });

  it('keeps neutral veil out of saturated photos and leaves rounding room above 4.5:1', () => {
    const tone = { mean: .6, p10: .6, p90: .6, busy: 1, color: [.9, .6, .3] as [number, number, number] };
    expect(material(tone, false, 'dark', 'dark').tint[3]).toBe(0);
    for (const ink of ['light', 'dark'] as const) {
      const m = material(tone, false, ink, ink);
      const bg = ink === 'dark' ? m.minLuminance : m.maxLuminance;
      const hint = HINT_LUMINANCE[ink];
      expect((Math.max(hint, bg) + .05) / (Math.min(hint, bg) + .05)).toBeGreaterThanOrEqual(4.8 - 1e-9);
    }
  });

  it('protects the weakest hint at 4.5:1, including extreme mixed scenes and highlights', () => {
    for (const ink of ['dark', 'light'] as const) {
      const m = material({ mean: .5, p10: 0, p90: 1, busy: 1 }, false, ink, ink);
      const hint = HINT_LUMINANCE[ink];
      const bg = ink === 'dark' ? m.minLuminance : m.maxLuminance;
      expect((Math.max(hint, bg) + .05) / (Math.min(hint, bg) + .05)).toBeGreaterThanOrEqual(4.5);
      const tinted = m.tint[3] * linearLuminance(...m.tint.slice(0, 3).map(c => c * 255) as [number, number, number])
        + (1 - m.tint[3]) * (ink === 'dark' ? 0 : 1);
      expect((Math.max(hint, tinted) + .05) / (Math.min(hint, tinted) + .05)).toBeGreaterThanOrEqual(4.5);
    }
  });
});
