import { refractionProfile } from '../lib/liquidGlass';
import { glassTextures, type Material } from './backdrop';

export interface GlassFrame {
  width: number; height: number; radius: number;
  origin: { x: number; y: number }; view: { w: number; h: number };
  lens: number; angle: number; material: Material;
}

const SIZE = 480;
const VERTEX = `#version 300 es
uniform vec2 uCanvas;
out vec2 vLocal;
void main() {
  vec2 v = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  vLocal = v * uCanvas;
  gl_Position = vec4(v.x * 2. - 1., 1. - v.y * 2., 0., 1.);
}`;
const FRAGMENT = `#version 300 es
precision highp float;
uniform sampler2D uSharp, uSoft, uThick, uLut;
uniform vec2 uView, uOrigin, uSize, uMaxDisp, uLight, uRange;
uniform float uR, uLens, uThickMix, uAberr, uSpec, uInteriorVeil;
uniform vec4 uTint;
in vec2 vLocal;
out vec4 o;
float sdRR(vec2 p, vec2 h, float r) {
  vec2 q = abs(p) - h + r;
  return min(max(q.x, q.y), 0.) + length(max(q, 0.)) - r;
}
vec3 linearise(vec3 c) { return mix(c / 12.92, pow((c + .055) / 1.055, vec3(2.4)), step(vec3(.04045), c)); }
vec3 encode(vec3 c) { return mix(c * 12.92, 1.055 * pow(max(c, vec3(0.)), vec3(1. / 2.4)) - .055, step(vec3(.0031308), c)); }
void main() {
  vec2 h = uSize * .5, p = vLocal - h;
  float r = min(uR, min(h.x, h.y)), d = sdRR(p, h, r), a = clamp(.5 - d, 0., 1.);
  if (a <= 0.) discard;
  vec2 e = vec2(.5, 0.);
  vec2 n = normalize(vec2(sdRR(p + e.xy, h, r) - sdRR(p - e.xy, h, r),
                          sdRR(p + e.yx, h, r) - sdRR(p - e.yx, h, r)) + 1e-6);
  float inset = max(0., -d), bezel = mix(14., 18., uThickMix), t = clamp(inset / bezel, 0., 1.);
  vec2 profile = texture(uLut, vec2(t, .5)).rg * uMaxDisp;
  float mag = mix(profile.r, profile.g, uThickMix) * .8 * uLens * step(inset, bezel);
  vec2 off = -n * mag, px = uOrigin + vLocal;
  // Keep the partially covered outer pixel neutral; dispersion belongs inside the refracting band.
  float aberr = uAberr * smoothstep(.7, 2., inset);
  vec3 lens = vec3(texture(uSharp, (px + off * (1. - aberr)) / uView).r,
                   texture(uSharp, (px + off) / uView).g,
                   texture(uSharp, (px + off * (1. + aberr)) / uView).b);
  vec2 uv = (px + off) / uView;
  vec3 body = mix(texture(uSoft, uv).rgb, texture(uThick, uv).rgb, uThickMix);
  vec3 col = linearise(mix(body, lens, (1. - smoothstep(0., bezel, inset)) * .85));
  col = mix(col, linearise(uTint.rgb), uTint.a);
  col = mix(col, linearise(uTint.rgb), uInteriorVeil * smoothstep(8., 10., inset));
  float facing = abs(dot(n, uLight));
  col += uSpec * pow(facing, 3.) * (exp(-inset / 1.1) + .35 * exp(-inset / 5.));
  col = clamp(col, 0., 1.);
  // Keep the text's interior readable while allowing the unoccupied outer rim to catch light.
  float y = dot(col, vec3(.2126, .7152, .0722));
  if (inset >= 7.) {
    if (y < uRange.x) col = mix(col, vec3(1.), (uRange.x - y) / max(1e-6, 1. - y));
    if (y > uRange.y) col *= uRange.y / max(1e-6, y);
  }
  o = vec4(encode(col) * a, a);
}`;

/** One prewarmed context; no animation loop. Captures upload once and springs only change uniforms. */
export function createGlassRenderer(canvas: HTMLCanvasElement, available: (value: boolean) => void) {
  const gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, powerPreference: 'low-power' });
  if (!gl) return null;
  let program: WebGLProgram | null = null, shaders: WebGLShader[] = [], textures: WebGLTexture[] = [];
  let source: HTMLCanvasElement | null = null, frame: GlassFrame | null = null, key = '', lost = false;
  let maxDisp: [number, number] = [0, 0];
  const locations = new Map<string, WebGLUniformLocation | null>();
  canvas.className = 'lg-gl';
  canvas.style.width = canvas.style.height = `${SIZE}px`;

  const uniform = (name: string) => {
    if (!locations.has(name)) locations.set(name, gl.getUniformLocation(program!, name));
    return locations.get(name)!;
  };
  const texture = (unit: number) => {
    const tex = gl.createTexture()!;
    textures.push(tex); gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  };
  const upload = () => {
    if (!source) return;
    const images = glassTextures(source);
    [images.sharp, images.soft, images.thick].forEach((image, i) => {
      gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, textures[i]);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
    });
  };
  const init = () => {
    locations.clear(); shaders = []; textures = [];
    program = gl.createProgram()!;
    for (const [type, code] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]] as const) {
      const shader = gl.createShader(type)!;
      shaders.push(shader); gl.shaderSource(shader, code); gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error('glass shader');
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('glass program');
    gl.useProgram(program);
    for (const [i, name] of ['uSharp', 'uSoft', 'uThick', 'uLut'].entries()) { texture(i); gl.uniform1i(uniform(name), i); }
    const profiles = [refractionProfile(14, 18), refractionProfile(18, 26)];
    maxDisp = profiles.map(p => Math.max(...p)) as [number, number];
    const lut = new Uint8Array(64 * 4);
    for (let i = 0; i < 64; i++) {
      lut[i * 4] = Math.round(profiles[0][i] / maxDisp[0] * 255);
      lut[i * 4 + 1] = Math.round(profiles[1][i] / maxDisp[1] * 255);
      lut[i * 4 + 3] = 255;
    }
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 64, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, lut);
    upload(); key = '';
  };
  const draw = (next: GlassFrame) => {
    frame = next;
    if (lost || !source || !program) return;
    const dpr = Math.max(1, devicePixelRatio), nextKey = JSON.stringify([next, dpr]);
    if (nextKey === key) return;
    key = nextKey;
    const pixels = Math.round(SIZE * dpr);
    if (canvas.width !== pixels || canvas.height !== pixels) { canvas.width = canvas.height = pixels; }
    gl.viewport(0, 0, pixels, pixels);
    gl.disable(gl.SCISSOR_TEST); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
    const w = Math.min(pixels, Math.ceil(next.width * dpr)), h = Math.min(pixels, Math.ceil(next.height * dpr));
    gl.enable(gl.SCISSOR_TEST); gl.scissor(0, pixels - h, w, h);
    gl.useProgram(program);
    gl.uniform2f(uniform('uCanvas'), SIZE, SIZE);
    gl.uniform2f(uniform('uView'), next.view.w, next.view.h);
    gl.uniform2f(uniform('uOrigin'), next.origin.x, next.origin.y);
    gl.uniform2f(uniform('uSize'), next.width, next.height);
    gl.uniform2f(uniform('uMaxDisp'), ...maxDisp);
    gl.uniform2f(uniform('uLight'), Math.cos(next.angle), Math.sin(next.angle));
    gl.uniform2f(uniform('uRange'), next.material.minLuminance, next.material.maxLuminance);
    const thick = Math.max(0, Math.min(1, (next.height - 58) / (184 - 58)));
    gl.uniform1f(uniform('uThickMix'), thick * thick * (3 - 2 * thick));
    gl.uniform1f(uniform('uR'), next.radius); gl.uniform1f(uniform('uLens'), next.lens);
    gl.uniform1f(uniform('uAberr'), .035 - thick * .015);
    gl.uniform1f(uniform('uSpec'), thick ? .4 : next.material.ink === 'dark' ? .55 : .35);
    gl.uniform1f(uniform('uInteriorVeil'), next.material.interiorVeil);
    gl.uniform4f(uniform('uTint'), ...next.material.tint);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const onLost = (event: Event) => { event.preventDefault(); lost = true; key = ''; available(false); };
  const onRestored = () => {
    try { lost = false; init(); if (frame) draw(frame); available(true); }
    catch { lost = true; available(false); }
  };
  const release = () => {
    textures.forEach(t => gl.deleteTexture(t)); shaders.forEach(s => gl.deleteShader(s));
    if (program) gl.deleteProgram(program);
    program = null;
  };
  try { init(); } catch { release(); return null; }
  canvas.addEventListener('webglcontextlost', onLost);
  canvas.addEventListener('webglcontextrestored', onRestored);
  available(true);
  return {
    draw,
    setSource(image: HTMLCanvasElement) { if (source === image) return; source = image; key = ''; if (!lost) upload(); },
    destroy() {
      canvas.removeEventListener('webglcontextlost', onLost); canvas.removeEventListener('webglcontextrestored', onRestored);
      release(); canvas.remove();
    },
  };
}

export type GlassRenderer = NonNullable<ReturnType<typeof createGlassRenderer>>;
