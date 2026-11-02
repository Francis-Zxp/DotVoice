import { useLayoutEffect, type RefObject } from 'react';
import { isGlassTheme } from './glassPolicy';

export type Surface = 'squircle' | 'circle';
export interface LensSpec { r: number; bezel: number; thickness: number; ior?: number; scaleRatio: number; aberration?: number }

/* A convex profile bends the viewing ray toward the centre. The analytic slope
   avoids a numerical derivative at the steep outer edge. */
export function refractionProfile(bezel: number, thickness: number, ior = 1.5, surface: Surface = 'squircle', n = 64) {
  return Float32Array.from({ length: n }, (_, i) => {
    const t = (i + .5) / n, u = 1 - t;
    const height = surface === 'circle' ? Math.sqrt(1 - u * u) : Math.pow(1 - u ** 4, .25);
    const slope = surface === 'circle' ? u / height : u ** 3 / height ** 3;
    const normalAngle = Math.atan(slope);
    const rayAngle = normalAngle - Math.asin(Math.sin(normalAngle) / ior);
    return Math.tan(rayAngle) * (thickness + bezel * height);
  });
}

const encode = (v: number) => Math.max(0, Math.min(255, Math.round(128 + v * 127)));
export function mapAt(x: number, y: number, width: number, height: number, r: number, bezel: number, profile: Float32Array, max: number) {
  const dx = x - Math.max(r, Math.min(width - r, x));
  const dy = y - Math.max(r, Math.min(height - r, y));
  const length = Math.hypot(dx, dy), inset = r - length;
  if (!length || inset < 0 || inset >= bezel) return [128, 128];
  const sample = Math.min(profile.length - 1, Math.floor(inset / bezel * profile.length));
  const magnitude = profile[sample] / max / length;
  return [encode(-dx * magnitude), encode(-dy * magnitude)];
}

export function displacementMap(spec: LensSpec) {
  const size = spec.r * 2 + 1, bezel = Math.min(spec.bezel, spec.r - 1);
  const profile = refractionProfile(bezel, spec.thickness, spec.ior), max = Math.max(.001, ...profile);
  const data = new Uint8ClampedArray(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const [red, green] = mapAt(x + .5, y + .5, size, size, spec.r, bezel, profile, max);
    const offset = (y * size + x) * 4;
    data.set([red, green, 128, 255], offset);
  }
  return { size, data, max };
}

type Tile = 'tl' | 'tr' | 'bl' | 'br' | 'top' | 'bottom' | 'left' | 'right';
const cache = new Map<string, Record<Tile, string> & { max: number }>();
export function tilesFor(spec: LensSpec) {
  const key = `${spec.r}/${spec.bezel}/${spec.thickness}/${spec.ior ?? 1.5}`;
  const cached = cache.get(key);
  if (cached) return cached;
  const { size, data, max } = displacementMap(spec), r = spec.r;
  const canvas = document.createElement('canvas'); canvas.width = canvas.height = size;
  const context = canvas.getContext('2d')!, pixels = context.createImageData(size, size);
  pixels.data.set(data); context.putImageData(pixels, 0, 0);
  const cut = (x: number, y: number, w: number, h: number) => {
    const tile = document.createElement('canvas'); tile.width = w; tile.height = h;
    tile.getContext('2d')!.drawImage(canvas, x, y, w, h, 0, 0, w, h);
    return tile.toDataURL();
  };
  const tiles = { max, tl: cut(0, 0, r, r), tr: cut(r + 1, 0, r, r), bl: cut(0, r + 1, r, r), br: cut(r + 1, r + 1, r, r),
    top: cut(r, 0, 1, r), bottom: cut(r, r + 1, 1, r), left: cut(0, r, r, 1), right: cut(r + 1, r, r, 1) };
  cache.set(key, tiles);
  return tiles;
}

const NS = 'http://www.w3.org/2000/svg';
const attrs = (el: Element, values: Record<string, string | number>) => {
  for (const [key, value] of Object.entries(values)) el.setAttribute(key, String(value));
};
function svg<K extends keyof SVGElementTagNameMap>(parent: Element, tag: K, values: Record<string, string | number>) {
  const el = document.createElementNS(NS, tag); attrs(el, values); parent.append(el); return el;
}
let nextId = 0;
export function mountLens(spec: LensSpec) {
  const defs = document.querySelector('#lg-defs defs');
  if (!defs) return null;
  const tiles = tilesFor(spec), id = `lg-${++nextId}`, r = spec.r;
  const filter = svg(defs, 'filter', { id, x: 0, y: 0, filterUnits: 'userSpaceOnUse', primitiveUnits: 'userSpaceOnUse', 'color-interpolation-filters': 'sRGB' });
  const neutral = svg(filter, 'feFlood', { x: 0, y: 0, 'flood-color': 'rgb(128,128,128)', result: 'neutral' });
  const order: Tile[] = ['top', 'bottom', 'left', 'right', 'tl', 'tr', 'bl', 'br'];
  const images = Object.fromEntries(order.map((key) => [key, svg(filter, 'feImage', { href: tiles[key], preserveAspectRatio: 'none', result: key })])) as Record<Tile, SVGFEImageElement>;
  const merge = svg(filter, 'feMerge', { result: 'map' });
  for (const input of ['neutral', ...order]) svg(merge, 'feMergeNode', { in: input });
  const dispersion = spec.aberration ?? 0;
  const channels = dispersion ? [1 - dispersion, 1, 1 + dispersion] : [1];
  const passes = channels.map((factor, i) => ({ factor, el: svg(filter, 'feDisplacementMap', {
    in: 'SourceGraphic', in2: 'map', xChannelSelector: 'R', yChannelSelector: 'G', result: `pass${i}`,
  }) }));
  if (dispersion) {
    for (let i = 0; i < 3; i++) {
      const matrix = Array(20).fill(0); matrix[i * 6] = 1; matrix[18] = 1;
      svg(filter, 'feColorMatrix', { in: `pass${i}`, type: 'matrix', values: matrix.join(' '), result: `channel${i}` });
    }
    svg(filter, 'feBlend', { in: 'channel0', in2: 'channel1', mode: 'screen', result: 'redGreen' });
    svg(filter, 'feBlend', { in: 'redGreen', in2: 'channel2', mode: 'screen' });
  }
  return {
    id,
    resize(width: number, height: number) {
      if (width < r * 2 || height < r * 2) return;
      attrs(filter, { width, height }); attrs(neutral, { width, height });
      const middleW = width - r * 2 + 2, middleH = height - r * 2 + 2;
      attrs(images.top, { x: r - 1, y: 0, width: middleW, height: r });
      attrs(images.bottom, { x: r - 1, y: height - r, width: middleW, height: r });
      attrs(images.left, { x: 0, y: r - 1, width: r, height: middleH });
      attrs(images.right, { x: width - r, y: r - 1, width: r, height: middleH });
      for (const [key, x, y] of [['tl', 0, 0], ['tr', width - r, 0], ['bl', 0, height - r], ['br', width - r, height - r]] as const)
        attrs(images[key], { x, y, width: r, height: r });
    },
    setBoost(boost: number) {
      for (const { el, factor } of passes) el.setAttribute('scale', String(tiles.max * spec.scaleRatio * boost * factor));
    },
    destroy() { filter.remove(); },
  };
}

export type Lens = NonNullable<ReturnType<typeof mountLens>>;
export type LensElement = HTMLElement & { __lens?: Lens };
export const glassOn = () => isGlassTheme(document.documentElement.dataset.theme) && document.documentElement.classList.contains('lg');
const active = new Set<HTMLElement>(), waiting = new Set<() => void>();
export function useLens(ref: RefObject<HTMLElement | null>, spec: LensSpec | null, materialize = false) {
  useLayoutEffect(() => {
    const el = ref.current as LensElement | null;
    if (!el || !spec) return;
    let lens: Lens | null = null, radius = 0, frame = 0, intersecting = true;
    const release = () => {
      if (!lens) return;
      cancelAnimationFrame(frame);
      lens.destroy(); lens = null; active.delete(el); delete el.__lens;
      el.style.removeProperty('--lg-lens');
    };
    const sync = () => {
      const rect = el.getBoundingClientRect(), width = el.offsetWidth, height = el.offsetHeight;
      const visible = intersecting && rect.bottom > 0 && rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth;
      // Compact controls can be shorter than the nominal material. Their corners
      // must fit the measured box rather than silently losing the whole filter.
      const r = Math.min(spec.r, Math.floor(width / 2), Math.floor(height / 2));
      const eligible = glassOn() && visible && r >= 2 && width * height <= 120_000;
      if (!eligible) { release(); return; }
      if (lens && radius !== r) release();
      if (!lens && active.size < 8) {
        lens = mountLens(r === spec.r ? spec : { ...spec, r });
        if (lens) {
          radius = r;
          active.add(el); el.__lens = lens; el.style.setProperty('--lg-lens', `url(#${lens.id})`); lens.setBoost(1);
          if (materialize && !document.documentElement.classList.contains('reduced')) {
            const start = performance.now(); lens.setBoost(0);
            window.dispatchEvent(new CustomEvent('lg-activity', { detail: 300 }));
            const enter = (now: number) => {
              const t = Math.min(1, (now - start) / 300); lens?.setBoost(1 - (1 - t) ** 3);
              if (t < 1 && lens) frame = requestAnimationFrame(enter);
            };
            frame = requestAnimationFrame(enter);
          }
        }
      }
      lens?.resize(width, height);
    };
    sync(); waiting.add(sync);
    const resize = new ResizeObserver(sync); resize.observe(el);
    const visibility = new IntersectionObserver(([entry]) => {
      intersecting = entry.isIntersecting; sync(); for (const update of waiting) update();
    }); visibility.observe(el);
    const policy = new MutationObserver(() => { sync(); });
    policy.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme'] });
    return () => {
      resize.disconnect(); visibility.disconnect(); policy.disconnect(); waiting.delete(sync); release();
      for (const update of waiting) update();
    };
  }, [ref, spec, materialize]);
}

export const LENS = {
  thumb: { r: 15, bezel: 9, thickness: 10, scaleRatio: .7, aberration: .05 },
  seg: { r: 14, bezel: 8, thickness: 9, scaleRatio: .7 },
  segSmall: { r: 12, bezel: 8, thickness: 9, scaleRatio: .7 },
  nav: { r: 12, bezel: 8, thickness: 10, scaleRatio: .6 },
  pill26: { r: 13, bezel: 9, thickness: 10, scaleRatio: .7 },
  pill30: { r: 15, bezel: 10, thickness: 12, scaleRatio: .8 },
  bar: { r: 19, bezel: 12, thickness: 14, scaleRatio: .8 },
  toast: { r: 22, bezel: 14, thickness: 16, scaleRatio: .8 },
  chip24: { r: 12, bezel: 8, thickness: 9, scaleRatio: .7 },
  tip: { r: 10, bezel: 8, thickness: 9, scaleRatio: .6 },
} satisfies Record<string, LensSpec>;
