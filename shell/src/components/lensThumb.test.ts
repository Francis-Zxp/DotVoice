import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useStore: () => false }));

class TestElement extends EventTarget {
  nodeType = 1; namespaceURI = 'http://www.w3.org/1999/xhtml';
  attributes = new Map<string, string>(); children: TestElement[] = []; parentNode: TestElement | null = null;
  ownerDocument: any; style: any = { setProperty: (key: string, value: string) => { this.style[key] = value; }, removeProperty: (key: string) => { delete this.style[key]; } };
  constructor(public tagName: string, document?: unknown) { super(); this.ownerDocument = document; }
  get nodeName() { return this.tagName.toUpperCase(); }
  get firstChild(): TestElement | null { return this.children[0] ?? null; }
  get lastChild(): TestElement | null { return this.children.at(-1) ?? null; }
  get nextSibling(): TestElement | null { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }
  get parentElement(): TestElement | null { return this.parentNode; }
  appendChild(child: TestElement) { child.parentNode?.removeChild(child); this.children.push(child); child.parentNode = this; return child; }
  append(child: TestElement) { this.appendChild(child); }
  insertBefore(child: TestElement, before: TestElement) { child.parentNode?.removeChild(child); this.children.splice(this.children.indexOf(before), 0, child); child.parentNode = this; return child; }
  removeChild(child: TestElement) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; return child; }
  remove() { this.parentNode?.removeChild(this); }
  setAttribute(key: string, value: string) { this.attributes.set(key, String(value)); }
  removeAttribute(key: string) { this.attributes.delete(key); }
  getAttribute(key: string) { return this.attributes.get(key) ?? null; }
  hasAttribute(key: string) { return this.attributes.has(key); }
  querySelectorAll() { return this.children.filter(child => child.tagName === 'button'); }
  get dataset() { return new Proxy({}, { get: (_, key) => this.getAttribute(`data-${String(key)}`) ?? undefined,
    set: (_, key, value) => { this.setAttribute(`data-${String(key)}`, String(value)); return true; },
    deleteProperty: (_, key) => { this.removeAttribute(`data-${String(key)}`); return true; } }); }
  get offsetWidth() { return parseFloat(this.style.width) || 80; }
  get offsetHeight() { return parseFloat(this.style.height) || 30; }
  get offsetLeft() { return 3 + (this.parentNode?.children.indexOf(this) ?? 0) * 90; }
  get offsetTop() { return 3; }
  getBoundingClientRect() { return { x: 0, y: 0, top: 0, left: 0, right: this.offsetWidth, bottom: this.offsetHeight, width: this.offsetWidth, height: this.offsetHeight }; }
  getContext() { return { createImageData: (w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4) }), putImageData() {}, drawImage() {} }; }
  toDataURL() { return 'data:image/png;base64,fixture'; }
}

let cleanup: (() => void) | undefined;
afterEach(() => { cleanup?.(); cleanup = undefined; vi.unstubAllGlobals(); vi.useRealTimers(); vi.resetModules(); });

describe('travelling lens thumb', () => {
  it('keeps its real Motion updates and shared filter active until the current trip settles', async () => {
    vi.useFakeTimers();
    let now = 0, nextFrame = 0;
    const frames = new Map<number, FrameRequestCallback>();
    const document: any = new EventTarget();
    document.nodeType = 9;
    document.createElement = (tag: string) => new TestElement(tag, document);
    document.createElementNS = (_ns: string, tag: string) => new TestElement(tag, document);
    document.documentElement = document.createElement('html');
    document.documentElement.dataset.theme = 'glass';
    document.documentElement.classList = { contains: (name: string) => name === 'lg' };
    document.body = document.createElement('body');
    const defs = document.createElementNS('', 'defs');
    document.querySelector = () => defs;
    const window = new EventTarget() as any;
    window.document = document; window.HTMLElement = TestElement; window.HTMLIFrameElement = class {};
    window.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {} });
    window.getComputedStyle = (el: TestElement) => el.style;
    for (const [key, value] of Object.entries({ document, window, Element: TestElement, HTMLElement: TestElement, SVGElement: class {},
      getComputedStyle: window.getComputedStyle, performance: { now: () => now }, innerWidth: 1200, innerHeight: 800,
      requestAnimationFrame: (callback: FrameRequestCallback) => { frames.set(++nextFrame, callback); return nextFrame; },
      cancelAnimationFrame: (id: number) => frames.delete(id),
      ResizeObserver: class { observe() {} disconnect() {} }, IntersectionObserver: class { observe() {} disconnect() {} },
      MutationObserver: class { observe() {} disconnect() {} }, IS_REACT_ACT_ENVIRONMENT: true })) vi.stubGlobal(key, value);
    const { createElement, act, useRef } = await import('react');
    const { createRoot } = await import('react-dom/client');
    const { LensThumb } = await import('./ui');
    const { LENS } = await import('../lib/liquidGlass');
    const container = document.createElement('div'), root = createRoot(container);
    cleanup = () => { act(() => root.unmount()); };
    function Control({ index, reduced }: { index: number; reduced: boolean }) {
      const host = useRef<HTMLDivElement>(null);
      return createElement('div', { ref: host }, ...[0, 1, 2].map(key => createElement('button', { key })),
        createElement(LensThumb, { host, index, lens: LENS.thumb, reduced }));
    }
    const render = async (index: number, reduced = false) => { await act(async () => root.render(createElement(Control, { index, reduced }))); };
    const advance = async (duration: number) => {
      for (let end = now + duration; now < end;) {
        now += 16;
        await act(async () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(frame => frame(now)); await vi.advanceTimersByTimeAsync(16); });
      }
    };
    await render(0); await advance(450);
    const thumb = container.firstChild.lastChild as TestElement & { __lens?: { id: string } };
    // At rest the lens sits under the labels (z-index 1), so its backdrop blur never softens their text.
    expect(String(thumb.style.zIndex)).toBe('0');
    await render(2);
    const filter = defs.children.find((child: TestElement) => child.getAttribute('id') === thumb.__lens?.id);
    const displacement = filter?.children.find((child: TestElement) => child.tagName === 'feDisplacementMap');
    const baseScale = Number(displacement?.getAttribute('scale'));
    await advance(96);
    expect(thumb.style.transform).toContain('translateX(');
    const x = Number(thumb.style.transform.match(/translateX\(([-\d.]+)px\)/)?.[1]);
    expect(x).toBeGreaterThan(3); expect(x).toBeLessThan(183);
    expect((thumb.dataset as any).moving).toBe('true');
    expect(String(thumb.style.zIndex)).toBe('3');
    expect(Number((thumb.dataset as any).boost)).toBeGreaterThan(1.05);
    expect(Number((thumb.dataset as any).stretch)).toBeGreaterThan(1);
    expect(thumb.__lens).toBeDefined();
    expect(thumb.style['--lg-lens']).toBe(`url(#${thumb.__lens!.id})`);
    expect(Number(displacement?.getAttribute('scale'))).toBeGreaterThan(baseScale);
    await render(1); await advance(96);
    expect((thumb.dataset as any).moving).toBe('true');
    expect(Number((thumb.dataset as any).boost)).toBeGreaterThan(1.05);
    expect(thumb.__lens).toBeDefined();
    await advance(900);
    expect((thumb.dataset as any).moving).toBeUndefined();
    expect(String(thumb.style.zIndex)).toBe('0');
    expect((thumb.dataset as any).boost).toBeUndefined();
    expect(thumb.__lens).toBeUndefined();
    await render(0, true); await advance(96);
    expect((thumb.dataset as any).moving).toBeUndefined();
    expect(thumb.__lens).toBeUndefined();
  });
});
