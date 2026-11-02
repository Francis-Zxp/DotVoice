import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const hook = vi.hoisted(() => ({ effect: null as null | (() => void | (() => void)) }));
vi.mock('react', async (original) => ({
  ...await original<typeof import('react')>(),
  useLayoutEffect: (effect: () => void | (() => void)) => { hook.effect = effect; },
}));
import { LENS, useLens, type LensElement, type LensSpec } from './liquidGlass';

class SvgNode {
  attributes: Record<string, string> = {};
  children: SvgNode[] = [];
  parent: SvgNode | null = null;
  constructor(public tag: string) {}
  setAttribute(key: string, value: string) { this.attributes[key] = value; }
  append(child: SvgNode) { this.children.push(child); child.parent = this; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((node) => node !== this); }
}

describe('live shared lens lifecycle', () => {
  let defs: SvgNode, classes: Set<string>, cleanups: (() => void)[];
  let visibility: ((entries: { isIntersecting: boolean }[]) => void)[], policy: (() => void)[];
  beforeEach(() => {
    defs = new SvgNode('defs'); classes = new Set(['lg']); cleanups = []; visibility = []; policy = [];
    vi.stubGlobal('document', {
      documentElement: { dataset: { theme: 'glass' }, classList: { contains: (name: string) => classes.has(name) } },
      querySelector: () => defs,
      createElementNS: (_namespace: string, tag: string) => new SvgNode(tag),
      createElement: () => ({ width: 0, height: 0,
        getContext: () => ({ createImageData: (w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4) }), putImageData() {}, drawImage() {} }),
        toDataURL: () => 'data:image/png;base64,fixture',
      }),
    });
    vi.stubGlobal('innerWidth', 1200); vi.stubGlobal('innerHeight', 800);
    vi.stubGlobal('requestAnimationFrame', () => 1); vi.stubGlobal('cancelAnimationFrame', () => {});
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) { visibility.push(callback); }
      observe() {} disconnect() {}
    });
    vi.stubGlobal('MutationObserver', class {
      constructor(callback: () => void) { policy.push(callback); }
      observe() {} disconnect() {}
    });
  });
  afterEach(() => { cleanups.forEach((cleanup) => cleanup()); vi.unstubAllGlobals(); });

  const attach = (width: number, height: number, spec: LensSpec = LENS.pill26) => {
    const values = new Map<string, string>();
    const el = { offsetWidth: width, offsetHeight: height,
      getBoundingClientRect: () => ({ left: 20, top: 20, right: 20 + width, bottom: 20 + height }),
      style: { setProperty: (key: string, value: string) => values.set(key, value), removeProperty: (key: string) => values.delete(key) },
    } as unknown as LensElement;
    useLens({ current: el }, spec);
    const cleanup = hook.effect!(); if (cleanup) cleanups.push(cleanup);
    return { el, values };
  };

  it('fits a compact status pill to its measured 24px height and attaches a fully sized filter', () => {
    const { el, values } = attach(69, 24);
    expect(el.__lens).toBeDefined();
    expect(values.get('--lg-lens')).toBe(`url(#${el.__lens!.id})`);
    const filter = defs.children[0];
    expect(filter.attributes).toMatchObject({ width: '69', height: '24' });
    expect(filter.children.find((node) => node.tag === 'feImage')!.attributes.height).toBe('12');
  });

  it('waits for policy and releases the filter when accessibility disables optics', () => {
    classes.clear();
    const { el, values } = attach(90, 30);
    expect(el.__lens).toBeUndefined();
    classes.add('lg'); policy.forEach((update) => update());
    expect(el.__lens).toBeDefined();
    classes.clear(); policy.forEach((update) => update());
    expect(el.__lens).toBeUndefined(); expect(values.has('--lg-lens')).toBe(false);
    expect(defs.children).toHaveLength(0);
  });

  it('keeps the eight-filter and area budgets and lends a released slot to a visible waiter', () => {
    const hosts = Array.from({ length: 9 }, () => attach(100, 30));
    expect(defs.children).toHaveLength(8);
    expect(hosts[8].el.__lens).toBeUndefined();
    visibility[0]([{ isIntersecting: false }]);
    expect(hosts[0].el.__lens).toBeUndefined();
    expect(hosts[8].el.__lens).toBeDefined();
    expect(defs.children).toHaveLength(8);
    expect(attach(600, 300, LENS.bar).el.__lens).toBeUndefined();
    expect(defs.children).toHaveLength(8);
  });
});
