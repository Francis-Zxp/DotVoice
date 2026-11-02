import { afterEach, describe, expect, it, vi } from 'vitest';
import { createGlassRenderer, type GlassFrame } from './glassGL';

vi.mock('./backdrop', () => ({ glassTextures: (image: unknown) => ({ sharp: image, soft: image, thick: image }) }));
vi.mock('../lib/bridge', () => ({ inTauri: true }));
afterEach(() => vi.unstubAllGlobals());

function setup() {
  vi.stubGlobal('devicePixelRatio', 1.5);
  const gl = new Proxy({
    getShaderParameter: () => true, getProgramParameter: () => true,
    isContextLost: () => false, getUniformLocation: (_: unknown, key: string) => key,
  } as Record<string, unknown>, { get(target, key: string) { return target[key] ??= vi.fn(() => ({})); } });
  const canvas = new EventTarget() as HTMLCanvasElement;
  Object.assign(canvas, { getContext: vi.fn(() => gl), style: {}, width: 0, height: 0, remove: vi.fn() });
  const ready = vi.fn();
  const renderer = createGlassRenderer(canvas, ready)!;
  const frame: GlassFrame = { width: 320, height: 58, radius: 29, origin: { x: 90, y: 12 }, view: { w: 500, h: 580 },
    lens: 1, angle: -2.094, material: { ink: 'dark', tint: [1, 1, 1, .12], interiorVeil: 0, minLuminance: .4, maxLuminance: 1 } };
  return { gl, canvas, ready, renderer, frame };
}

describe('capsule WebGL lifecycle', () => {
  it('prewarms a low power context, uploads each capture once, and draws only changed frames', () => {
    const { gl, canvas, renderer, frame } = setup();
    expect(canvas.getContext).toHaveBeenCalledWith('webgl2', expect.objectContaining({ powerPreference: 'low-power', antialias: false }));
    const image = {} as HTMLCanvasElement;
    renderer.setSource(image);
    const uploads = vi.mocked(gl.texImage2D as () => void).mock.calls.length;
    expect(uploads).toBe(4); // three backdrops and the packed thin/thick refraction LUT
    renderer.draw(frame);
    renderer.draw(frame);
    expect(gl.drawArrays).toHaveBeenCalledTimes(1);
    renderer.setSource(image);
    renderer.draw({ ...frame, width: 360 });
    expect(gl.texImage2D).toHaveBeenCalledTimes(uploads);
    expect(gl.drawArrays).toHaveBeenCalledTimes(2);
    expect(gl.clear).toHaveBeenCalledTimes(2);
    expect(gl.scissor).toHaveBeenLastCalledWith(0, 633, 540, 87);
    renderer.destroy();
  });

  it('falls back on context loss and rebuilds the textures before returning to GL', () => {
    const { canvas, renderer, ready, frame, gl } = setup();
    renderer.setSource({} as HTMLCanvasElement);
    renderer.draw(frame);
    const loss = new Event('webglcontextlost', { cancelable: true });
    canvas.dispatchEvent(loss);
    expect(loss.defaultPrevented).toBe(true);
    expect(ready).toHaveBeenLastCalledWith(false);
    renderer.draw({ ...frame, width: 330 });
    expect(gl.drawArrays).toHaveBeenCalledTimes(1);
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(ready).toHaveBeenLastCalledWith(true);
    expect(gl.drawArrays).toHaveBeenCalledTimes(2);
    expect(gl.texImage2D).toHaveBeenCalledTimes(8);
    renderer.destroy();
  });

  it('changes only the drawing buffer on a DPI change, and releases resources/listeners on disposal', () => {
    const { canvas, renderer, gl, frame, ready } = setup();
    renderer.setSource({} as HTMLCanvasElement);
    renderer.draw(frame);
    vi.stubGlobal('devicePixelRatio', 2);
    renderer.draw(frame);
    expect(canvas.width).toBe(960);
    expect(canvas.height).toBe(960);
    expect(gl.texImage2D).toHaveBeenCalledTimes(4);
    expect(gl.drawArrays).toHaveBeenCalledTimes(2);
    renderer.destroy();
    expect(gl.deleteTexture).toHaveBeenCalledTimes(4);
    expect(gl.deleteShader).toHaveBeenCalledTimes(2);
    expect(gl.deleteProgram).toHaveBeenCalledTimes(1);
    expect(canvas.remove).toHaveBeenCalledOnce();
    ready.mockClear();
    canvas.dispatchEvent(new Event('webglcontextrestored'));
    expect(ready).not.toHaveBeenCalled();
    expect(gl.drawArrays).toHaveBeenCalledTimes(2);
  });

  it('keeps the CSS fallback when WebGL2 is unavailable', () => {
    const canvas = { getContext: () => null } as unknown as HTMLCanvasElement;
    const ready = vi.fn();
    expect(createGlassRenderer(canvas, ready)).toBeNull();
    expect(ready).not.toHaveBeenCalled();
  });

  it('keeps dispersion subtle on thin pills and lowers it further for thick notes', () => {
    const { renderer, frame, gl } = setup();
    renderer.setSource({} as HTMLCanvasElement);
    renderer.draw(frame);
    expect(gl.uniform1f).toHaveBeenCalledWith('uAberr', .035);
    renderer.draw({ ...frame, height: 184 });
    expect(gl.uniform1f).toHaveBeenCalledWith('uAberr', expect.closeTo(.02, 8));
    renderer.destroy();
  });

  it('confines the document veil to the interior beyond the unchanged 8px lens rim', async () => {
    const { material } = await vi.importActual<typeof import('./backdrop')>('./backdrop');
    const { renderer, frame, gl } = setup();
    const shaders = vi.mocked(gl.shaderSource as (...args: unknown[]) => void).mock.calls.map(([, code]) => String(code));
    expect(shaders.find(code => code.includes('out vec4 o;'))).toContain('uInteriorVeil * smoothstep(8., 10., inset)');
    renderer.setSource({} as HTMLCanvasElement);
    const doc = material({ mean: .9, p10: .7, p90: 1, busy: .5 }, true, 'light', 'light');
    renderer.draw({ ...frame, material: doc });
    expect(gl.uniform1f).toHaveBeenCalledWith('uInteriorVeil', expect.closeTo(.9, 8));
    const ide = material({ mean: .03, p10: .01, p90: .08, busy: .7 }, false, 'light', 'light');
    renderer.draw({ ...frame, height: 184, material: ide });
    expect(gl.uniform1f).toHaveBeenLastCalledWith('uInteriorVeil', 0);
    renderer.destroy();
  });

  it('passes the material bounds to GL with enough contrast for 8-bit backdrop rounding', async () => {
    const { material, HINT_LUMINANCE, linearLuminance } = await vi.importActual<typeof import('./backdrop')>('./backdrop');
    const { renderer, frame, gl } = setup();
    renderer.setSource({} as HTMLCanvasElement);
    for (const ink of ['dark', 'light'] as const) {
      const next = material({ mean: .5, p10: 0, p90: 1, busy: 1 }, false, ink, ink);
      renderer.draw({ ...frame, material: next });
      const ranges = vi.mocked(gl.uniform2f as (...args: unknown[]) => void).mock.calls.filter(([name]) => name === 'uRange');
      const [, low, high] = ranges[ranges.length - 1] as [string, number, number];
      const edge = ink === 'dark' ? low : high;
      const encoded = edge <= .0031308 ? edge * 12.92 : 1.055 * edge ** (1 / 2.4) - .055;
      const pixel = Math.round(encoded * 255);
      const background = linearLuminance(pixel, pixel, pixel), hint = HINT_LUMINANCE[ink];
      expect((Math.max(background, hint) + .05) / (Math.min(background, hint) + .05)).toBeGreaterThan(4.7);
    }
    renderer.destroy();
  });
});
