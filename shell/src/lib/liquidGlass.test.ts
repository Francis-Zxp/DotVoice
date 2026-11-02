import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { displacementMap, glassOn, LENS, mapAt, mountLens, refractionProfile } from './liquidGlass';

describe('rounded rectangle lens', () => {
  it('refracts inward at the rim and becomes flat at the centre', () => {
    const profile = refractionProfile(9, 10);
    expect(profile[0]).toBeGreaterThan(10);
    expect(profile.every((v) => Number.isFinite(v) && v >= 0)).toBe(true);
    expect(profile[profile.length - 1]).toBeLessThan(.001);
    for (let i = 1; i < profile.length; i++) expect(profile[i]).toBeLessThanOrEqual(profile[i - 1]);
  });

  it('supports a circular profile with a flat inner tail', () => {
    const profile = refractionProfile(9, 10, 1.5, 'circle');
    expect(profile[0]).toBeGreaterThan(5);
    expect(profile.at(-1)).toBeLessThan(.1);
    expect(refractionProfile(9, 10, 1)[0]).toBeCloseTo(0);
  });

  it('leaves the clear centre exactly neutral', () => {
    const p = refractionProfile(9, 10), max = Math.max(...p);
    expect(mapAt(90, 15, 180, 30, 15, 9, p, max)).toEqual([128, 128]);
    expect(mapAt(30, 15, 180, 30, 15, 9, p, max)).toEqual([128, 128]);
  });

  it('encodes opposite normals symmetrically with convex inward sampling', () => {
    const p = refractionProfile(9, 10), max = Math.max(...p);
    expect(mapAt(0, 15, 180, 30, 15, 9, p, max)[0]).toBe(255);
    expect(mapAt(180, 15, 180, 30, 15, 9, p, max)[0]).toBe(1);
    for (let y = 0; y < 31; y++) for (let x = 0; x < 51; x++) {
      const a = mapAt(x + .5, y + .5, 101, 31, 15, 9, p, max);
      const b = mapAt(100.5 - x, y + .5, 101, 31, 15, 9, p, max);
      const c = mapAt(x + .5, 30.5 - y, 101, 31, 15, 9, p, max);
      expect(Math.abs(a[0] + b[0] - 255)).toBeLessThanOrEqual(1);
      expect(Math.abs(a[1] + c[1] - 255)).toBeLessThanOrEqual(1);
      expect(a[1]).toBe(b[1]);
    }
  });

  it('keeps the corner and edge strip join continuous', () => {
    const p = refractionProfile(9, 10), max = Math.max(...p);
    for (let y = 1; y < 15; y++) {
      const corner = mapAt(14.5, y + .5, 31, 31, 15, 9, p, max);
      const edge = mapAt(15.5, y + .5, 31, 31, 15, 9, p, max);
      expect(Math.abs(corner[0] - edge[0])).toBeLessThanOrEqual(4);
      expect(Math.abs(corner[1] - edge[1])).toBeLessThanOrEqual(1);
    }
  });

  it('generates one minimal opaque map for the eight reusable patches', () => {
    const { size, data, max } = displacementMap(LENS.thumb);
    expect(size).toBe(31);
    expect(data).toHaveLength(size * size * 4);
    expect(max).toBeGreaterThan(10);
    const middle = ((size * 15) + 15) * 4;
    expect([...data.slice(middle, middle + 4)]).toEqual([128, 128, 128, 255]);
    for (let i = 3; i < data.length; i += 4) expect(data[i]).toBe(255);
  });
});

class SvgNode {
  attributes: Record<string, string> = {};
  children: SvgNode[] = [];
  parent: SvgNode | null = null;
  constructor(public tag: string) {}
  setAttribute(key: string, value: string) { this.attributes[key] = value; }
  append(child: SvgNode) { this.children.push(child); child.parent = this; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((el) => el !== this); }
}

describe('shared nine-patch filters', () => {
  let defs: SvgNode, encoded: number, root: { dataset: { theme: string }; classList: { contains: (name: string) => boolean } };
  beforeEach(() => {
    defs = new SvgNode('defs'); encoded = 0;
    root = { dataset: { theme: 'glass' }, classList: { contains: (name) => name === 'lg' } };
    vi.stubGlobal('document', {
      documentElement: root,
      querySelector: (selector: string) => selector === '#lg-defs defs' ? defs : null,
      createElementNS: (_namespace: string, tag: string) => new SvgNode(tag),
      createElement: () => ({ width: 0, height: 0,
        getContext: () => ({ createImageData: (w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4) }), putImageData() {}, drawImage() {} }),
        toDataURL: () => `data:image/png;base64,fixture${++encoded}`,
      }),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it('attaches eight patches to shared sRGB definitions with exact element bounds', () => {
    const lens = mountLens(LENS.bar)!;
    lens.resize(400, 38); lens.setBoost(1);
    const filter = defs.children[0], images = filter.children.filter((el) => el.tag === 'feImage');
    expect(filter.attributes).toMatchObject({ id: lens.id, width: '400', height: '38', filterUnits: 'userSpaceOnUse', 'color-interpolation-filters': 'sRGB' });
    expect(images).toHaveLength(8);
    expect(images[0].attributes).toMatchObject({ x: '18', width: '364', height: '19', preserveAspectRatio: 'none' });
    expect(images[4].attributes).toMatchObject({ x: '0', width: '19', height: '19' });
    expect(images[5].attributes.x).toBe('381');
    lens.destroy(); expect(defs.children).toHaveLength(0);
  });

  it('resizes attributes without re-encoding any tile and keeps the corner radius', () => {
    const spec = { ...LENS.bar, thickness: 14.1 }, lens = mountLens(spec)!;
    const count = encoded;
    lens.resize(600, 38); lens.resize(300, 60);
    const images = defs.children[0].children.filter((el) => el.tag === 'feImage');
    expect(count).toBe(8); expect(encoded).toBe(count);
    expect(images[4].attributes).toMatchObject({ width: '19', height: '19' });
    expect(images[7].attributes).toMatchObject({ x: '281', y: '41' });
    const second = mountLens(spec)!;
    expect(encoded).toBe(count); expect(second.id).not.toBe(lens.id);
    lens.destroy(); second.destroy();
  });

  it('uses three chromatic passes only on the traveling droplet', () => {
    const lens = mountLens(LENS.thumb)!;
    lens.resize(100, 30); lens.setBoost(1);
    const passes = defs.children[0].children.filter((el) => el.tag === 'feDisplacementMap');
    expect(passes).toHaveLength(3);
    const scales = passes.map((el) => Number(el.attributes.scale));
    expect(scales[0]).toBeLessThan(scales[1]); expect(scales[1]).toBeLessThan(scales[2]);
    lens.setBoost(1.7);
    expect(Number(passes[1].attributes.scale)).toBeCloseTo(scales[1] * 1.7);
    const bar = mountLens(LENS.bar)!;
    expect(defs.children[1].children.filter((el) => el.tag === 'feDisplacementMap')).toHaveLength(1);
    lens.destroy(); bar.destroy();
  });

  it('enables optics only when the glass theme and runtime policy both allow it', () => {
    expect(glassOn()).toBe(true);
    root.dataset.theme = 'light'; expect(glassOn()).toBe(false);
    root.dataset.theme = 'glass'; root.classList.contains = () => false;
    expect(glassOn()).toBe(false);
  });
});
