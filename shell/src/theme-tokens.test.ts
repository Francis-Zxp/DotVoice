/* Contrast of the engine accent tokens in styles.css, theme by theme (light, the OS dark
   palette, [data-theme=dark], glass and glass-light). --engine-openless fills the current engine's icon
   tile under a white glyph; --engine-*-text colour text and icons on a surface. A text shade
   used as the fill made the dark tile pale lavender (white glyph 2.4:1, 0.11.4 review). */
import { describe, expect, it } from 'vitest';
import { ENGINE_TONE } from './lib/engine';

// Read from disk: vitest hands CSS imports (?raw too) over as empty strings. The specifier is
// built so the shell's DOM-only typings need no node types.
const fs = await import(/* @vite-ignore */ ['node', 'fs'].join(':'));
const css: string = fs.readFileSync(new URL('./styles.css', import.meta.url), 'utf8');

type RGB = [number, number, number];

/** The custom properties of the rule whose selector list is exactly `selector`. */
function block(selector: string): Record<string, string> {
  const head = new RegExp(`^[ \\t]*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{`, 'm').exec(css);
  if (!head) throw new Error(`no block ${selector}`);
  const start = head.index + head[0].length;
  const body = css.slice(start, css.indexOf('}', start));
  return Object.fromEntries([...body.matchAll(/(--[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

/** A theme's tokens with var(--x) references resolved within the theme (all are on :root). */
function resolved(t: Record<string, string>): Record<string, string> {
  const get = (value: string, depth = 0): string => {
    const ref = /^var\((--[\w-]+)\)$/.exec(value);
    return ref && depth < 8 ? get(t[ref[1]] ?? value, depth + 1) : value;
  };
  return Object.fromEntries(Object.entries(t).map(([k, v]) => [k, get(v)]));
}

const light = resolved(block(':root'));
const systemDark = resolved({ ...block(':root'), ...block(':root:not([data-theme="light"], [data-theme="glass-light"])') });
const darkRaw = { ...block(':root'), ...block(':root[data-theme="dark"], :root[data-theme="glass"]') };
const dark = resolved(darkRaw);
const glass = resolved({ ...darkRaw, ...block(':root[data-theme="glass"]') });
// The light glass theme keeps the light palette under its own material tokens.
const glassLight = resolved({ ...block(':root'), ...block(':root[data-theme="glass-light"]') });
const THEMES = { light, systemDark, dark, glass, glassLight };

/** #rgb / #rrggbb, or rgb()/rgba() (comma or space syntax) as [rgb, alpha]. */
function parse(value: string): [RGB, number] {
  const hex = value.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const h = hex[1].length === 3 ? [...hex[1]].map((c) => c + c).join('') : hex[1];
    return [[0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) as RGB, 1];
  }
  const rgba = value.match(/^rgba?\(([^)]+)\)$/);
  if (!rgba) throw new Error(`not a colour: ${value}`);
  const [r, g, b, a = 1] = rgba[1].trim().split(/\s*[,/]\s*|\s+/).map(Number);
  return [[r, g, b], a];
}
const rgb = (value: string) => parse(value)[0];
/** `top` at `alpha` over `base` (also color-mix(in srgb, top a%, transparent) over base). */
const over = (top: RGB, alpha: number, base: RGB) => top.map((v, i) => v * alpha + base[i] * (1 - alpha)) as RGB;
const layer = (value: string, base: RGB) => { const [c, a] = parse(value); return over(c, a, base); };
const lum = (c: RGB) => {
  const lin = (v: number) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
};
const ratio = (a: RGB, b: RGB) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
const WHITE: RGB = [255, 255, 255];

/* The surfaces a token sits on: the opaque panel, and the window where it is opaque (glass's
   window is translucent over the desktop; its panel stands in). */
const surfaces = (t: Record<string, string>) => [rgb(t['--panel-solid']), ...(parse(t['--window'])[1] === 1 ? [rgb(t['--window'])] : [])];

const TOKENS = ['--engine-openless', '--engine-openless-text', '--engine-volc-text', '--engine-dashscope-text', '--engine-hotkey-text'];

describe('engine accent tokens', () => {
  it('are defined in every theme, the OS dark palette matching [data-theme=dark]', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      for (const token of TOKENS) expect(t[token], `${name} ${token}`).toMatch(/^#/);
    }
    for (const token of TOKENS) expect(systemDark[token]).toBe(dark[token]);
  });

  it('give the 百炼 and hotkey cards\' badge text AA and icons 3:1, on every card background', () => {
    const cases = [['--engine-dashscope-text', ENGINE_TONE.dashscope], ['--engine-hotkey-text', '--present']] as const;
    for (const [name, t] of Object.entries(THEMES)) {
      for (const [token, fill] of cases) {
        const tone = rgb(fill.startsWith('--') ? t[fill] : fill);
        const text = rgb(t[token]);
        for (const surface of surfaces(t)) {
          // .engine-card: --field at rest; selected, .engine-thumb runs tone 15% → 5% over the panel.
          const cards = [layer(t['--field'], surface), over(tone, 0.15, rgb(t['--panel-solid'])), over(tone, 0.05, rgb(t['--panel-solid']))];
          for (const card of cards) {
            expect(ratio(text, over(tone, 0.13, card)), `${name} ${token} badge`).toBeGreaterThanOrEqual(4.5);
            expect(ratio(text, over(tone, 0.11, card)), `${name} ${token} icon`).toBeGreaterThanOrEqual(3);
          }
        }
      }
    }
  });

  it('keep the OpenLess fill dark enough for the white glyph on the current engine tile', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      const fill = rgb(t['--engine-openless']);
      // .engine-card[data-current] .engine-ico: linear-gradient(mix(tone 72%, white), tone).
      expect(ratio(WHITE, fill), `${name}: white on the fill`).toBeGreaterThanOrEqual(4.5);
      expect(ratio(WHITE, over(fill, 0.72, WHITE)), `${name}: white on the tile's light end`).toBeGreaterThanOrEqual(3);
    }
  });

  it('give OpenLess text and icons AA on the panel', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      for (const surface of surfaces(t)) {
        expect(ratio(rgb(t['--engine-openless-text']), surface), `${name} on ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('give the Doubao hint button (12.5px text) AA on the hint strip, hovered or not', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      const text = rgb(t['--engine-volc-text']);
      for (const surface of surfaces(t)) {
        // The strip: color-mix(in srgb, volc 7%, transparent); hover adds .btn-ghost's --field.
        const strip = over(rgb(ENGINE_TONE.volc), 0.07, surface);
        expect(ratio(text, strip), `${name} strip`).toBeGreaterThanOrEqual(4.5);
        expect(ratio(text, layer(t['--field'], strip)), `${name} hovered`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });
});

describe('text tokens', () => {
  it('give informational faint text (.faint, --text-faint) AA on the panel and the window in every theme', () => {
    expect(css).toMatch(/\.faint \{ color: var\(--text-faint\); \}/);
    for (const [name, t] of Object.entries(THEMES)) {
      for (const surface of surfaces(t)) {
        expect(ratio(layer(t['--text-faint'], surface), surface), `${name} on ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('keep white words on the recording stage readable in every mode (≥ 3.5:1 where the flood is lightest)', () => {
    const flood = /\.stage-flood \{[^}]*?background: linear-gradient\(160deg, color-mix\(in srgb, var\(--mode\) (\d+)%, black\)/.exec(css);
    expect(flood, 'the stage flood starts from the mode colour mixed with black').toBeTruthy();
    const share = Number(flood![1]) / 100;
    expect(/\.stage-flood \{[^}]*,\s*white\)/.test(css), 'no white-mixed highlight under the words').toBe(false);
    for (const mode of ['--input', '--notes', '--present']) {
      const lightest = over(rgb(light[mode]), share, [0, 0, 0]);
      expect(ratio(WHITE, lightest), mode).toBeGreaterThanOrEqual(3.5);
    }
  });
});

/** The declarations of the (first) rule whose selector list is exactly `selector`. */
function rule(selector: string): string {
  const head = new RegExp(`^[ \\t]*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{`, 'm').exec(css);
  if (!head) throw new Error(`no rule ${selector}`);
  const start = head.index + head[0].length;
  return css.slice(start, css.indexOf('}', start));
}

describe('status colours (plan §3.3, B26 / B27)', () => {
  // [text token, the fill its tint is made of]: green, amber and red words, and the recording indigo.
  const TEXT = [['--ok-text', '--ok'], ['--warn-text', '--warn'], ['--bad-text', '--bad'], ['--live-text', '--live']] as const;

  it('status words are AA on the panel, the window, a field and their own 10–13% tints, in every theme', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      for (const [token, fill] of TEXT) {
        const text = rgb(t[token]);
        for (const surface of surfaces(t)) {
          for (const base of [surface, layer(t['--field'], surface)]) {
            expect(ratio(text, base), `${name} ${token} on ${base}`).toBeGreaterThanOrEqual(4.5);
            for (const share of [0.1, 0.11, 0.13]) {
              expect(ratio(text, over(rgb(t[fill]), share, base)), `${name} ${token} on its ${share * 100}% tint`).toBeGreaterThanOrEqual(4.5);
            }
          }
        }
      }
    }
  });

  it('mode words (the voice page\'s mode pill, 气声) are AA on the panel, the window, a field and their own 10–14% tints, in every theme', () => {
    // 0.14.1 wrote them in the fill colours: 2.6–3.3:1 in some themes (Codex review).
    for (const [name, t] of Object.entries(THEMES)) {
      for (const [token, fill] of [['--input-text', '--input'], ['--notes-text', '--notes'], ['--present-text', '--present']]) {
        const text = rgb(t[token]);
        for (const surface of surfaces(t)) {
          for (const base of [surface, layer(t['--field'], surface)]) {
            expect(ratio(text, base), `${name} ${token} on ${base}`).toBeGreaterThanOrEqual(4.5);
            for (const share of [0.1, 0.14]) {
              expect(ratio(text, over(rgb(t[fill]), share, base)), `${name} ${token} on its ${share * 100}% tint`).toBeGreaterThanOrEqual(4.5);
            }
          }
        }
      }
    }
    expect(rule('.mode-input')).toMatch(/--mode-text: var\(--input-text\)/);
    expect(rule('.whisper-tag')).toMatch(/[^-]color: var\(--input-text\)/);
  });

  it('state dots and marks (ready, recording, attention, error) keep 3:1 against the surface', () => {
    for (const [name, t] of Object.entries(THEMES)) {
      for (const token of ['--ready', '--live', '--attention', '--bad']) {
        for (const surface of surfaces(t)) expect(ratio(rgb(t[token]), surface), `${name} ${token}`).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it('recording is never the error red; text in a status colour uses its -text shade', () => {
    for (const selector of ['.status-pill[data-phase="recording"]', '.glyph[data-state="recording"]', '.state-chip[data-state="recording"]', '.dot.live', '.live-bars']) {
      expect(rule(selector), selector).not.toMatch(/--bad/);
    }
    expect(rule('.live-bars')).toMatch(/color: var\(--live\)/);
    // Only "待命" is green: paused / connected keeps the grey chip.
    expect(css).not.toMatch(/\.state-chip\[data-state="connected"\]/);
    for (const selector of ['.state-chip[data-state="ready"]', '.engine-status[data-tone="ok"]', '.engine-using', '.test-result[data-tone="ok"]',
      '.test-result[data-tone="bad"]', '.try-ok', '.state-chip[data-state="attention"]', '.engine-using[data-tone="bad"]']) {
      expect(rule(selector), selector).toMatch(/(^|[^-])color: var\(--(ok|warn|bad)-text\)/);
    }
    // Raw --ok / --warn / --bad as a colour only for icons (3:1 suffices), never for words.
    const raw = [...css.matchAll(/^\s*([^{}\n]+?) \{[^}]*?[^-]color: var\(--(ok|warn|bad)\);/gm)].map((m) => m[1]);
    expect(raw.every((selector) => /-ico/.test(selector)), raw.join(' | ')).toBe(true);
  });
});

describe('reduced motion (B36)', () => {
  it('the Windows setting stops CSS animations too, and infinite ones settle on a still look', () => {
    const media = /@media \(prefers-reduced-motion: reduce\) \{\s*\*, \*::before, \*::after \{([^}]*)\}/.exec(css);
    expect(media, 'a prefers-reduced-motion reset').toBeTruthy();
    for (const body of [media![1], rule('.reduced *, .reduced *::before, .reduced *::after')]) {
      expect(body).toMatch(/animation-duration: \.001ms !important/);
      expect(body).toMatch(/animation-iteration-count: 1 !important/);
      expect(body).toMatch(/transition-duration: \.001ms !important/);
    }
  });
});

describe('motion cost', () => {
  it('reveals the answer per character with opacity only (no per-glyph blur; inline spans ignore transforms)', () => {
    const frames = /@keyframes score-in \{([^}]*\})\s*\}/.exec(css);
    expect(frames, 'score-in is defined').toBeTruthy();
    expect(frames![1]).not.toMatch(/filter|transform/);
  });
});

describe('phase-one glass material', () => {
  it('keeps secondary control text AA over the known window and content materials', () => {
    const bases = [rgb(glass['--panel-solid']), [26, 28, 36] as RGB, [16, 18, 24] as RGB,
      layer(glass['--window'], [122, 111, 156]), layer(glass['--window'], [63, 111, 120])];
    for (const base of bases) {
      const average = .213 * base[0] + .715 * base[1] + .072 * base[2];
      const filtered = base.map(v => Math.max(0, Math.min(255,
        (average + (v - average) * Number(glass['--lg-sat'])) * Number(glass['--lg-bright'])))) as RGB;
      const surface = layer(glass['--lg-tint'], filtered);
      for (const token of ['--text', '--text-2', '--text-faint']) {
        expect(ratio(layer(glass[token], surface), surface), token).toBeGreaterThanOrEqual(4.5);
      }
      expect(ratio(rgb(glass['--text']), rgb(glass['--lg-tint-solid']))).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('uses a thin Mica window tint and quiet content instead of a second lens', () => {
    expect(parse(glass['--window'])[1]).toBeCloseTo(.38);
    expect(parse(glass['--panel'])[1]).toBeGreaterThanOrEqual(.9);
    expect(Number(glass['--lg-blur'].replace('px', ''))).toBeLessThanOrEqual(8);
  });

  it('lets the travelling lens see labels while the track has its own glass behind them', () => {
    const track = rule(':root[data-theme^="glass"] :is(.mode-switch, .segmented)');
    expect(track).not.toMatch(/backdrop-filter|filter:|opacity:|mask:/);
    const back = rule(':root[data-theme^="glass"] :is(.mode-switch, .segmented)::before');
    expect(back).toMatch(/z-index: -1/);
    expect(back).toMatch(/pointer-events: none/);
    expect(back).toMatch(/backdrop-filter: blur\(2px\)/);
  });

  it('floats the GL capsule on two soft shadows without the legacy outline or mode light spill', () => {
    const capsule = rule(':root.overlay .capsule.gl');
    expect(capsule).not.toMatch(/--edge-out|inset/);
    expect(capsule).toMatch(/0 3px 7px -2px/);
    expect(capsule).toMatch(/0 14px 32px -10px/);
    expect(rule(':root.overlay .capsule.gl .lg-glow')).toMatch(/display: none/);
  });

  it('keeps decorative score strokes off glass note text and frosts the fallback interior', () => {
    expect(rule(':root.overlay .capsule[data-ink] .capsule-score > canvas')).toMatch(/display: none/);
    const capsule = block(':root.overlay[data-theme^="glass"] .capsule');
    expect(capsule['--body-filter']).toMatch(/blur\(10px\)/);
    expect(capsule['--body-filter-thick']).toMatch(/blur\(12px\)/);
  });

  it('keeps context-loss fallback depth and light without the old grey contour', () => {
    const capsule = rule(':root.overlay[data-theme^="glass"] .capsule');
    expect(capsule).toMatch(/0 14px 32px -10px/);
    expect(rule(':root.overlay[data-theme^="glass"] .capsule .lg-spec')).toMatch(/box-shadow: none/);
    expect(rule(':root.overlay[data-theme^="glass"] .capsule .lg-rim')).not.toMatch(/rgb\(0 0 0/);
  });

  it('keeps the refusal orb glyph readable with either adaptive text colour', () => {
    for (const ink of ['light', 'dark']) {
      const tokens = block(`:root.overlay .capsule[data-ink="${ink}"]`);
      expect(ratio([255, 255, 255], rgb(tokens['--lg-muted-orb'])), ink).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('light glass material (0.14)', () => {
  it('keeps control text AA over light Acrylic, from a bright desktop to a busy one', () => {
    // Light Acrylic is bright whatever is behind it; the darker two stand for a busy wallpaper.
    const bases = [rgb(glassLight['--panel-solid']), [243, 243, 243] as RGB, [226, 229, 236] as RGB,
      layer(glassLight['--window'], [160, 150, 190]), layer(glassLight['--window'], [130, 170, 180])];
    for (const base of bases) {
      const average = .213 * base[0] + .715 * base[1] + .072 * base[2];
      const filtered = base.map(v => Math.max(0, Math.min(255,
        (average + (v - average) * Number(glassLight['--lg-sat'])) * Number(glassLight['--lg-bright'])))) as RGB;
      const surface = layer(glassLight['--lg-tint'], filtered);
      for (const token of ['--text', '--text-2', '--text-faint']) {
        expect(ratio(layer(glassLight[token], surface), surface), `${token} over ${base}`).toBeGreaterThanOrEqual(4.5);
      }
    }
    expect(ratio(rgb(glassLight['--text']), rgb(glassLight['--lg-tint-solid']))).toBeGreaterThanOrEqual(4.5);
  });

  it('is clear rather than milky: a thin window tint, bright panels, dark ink', () => {
    expect(parse(glassLight['--window'])[1]).toBeLessThanOrEqual(.4);
    expect(parse(glassLight['--panel'])[1]).toBeGreaterThanOrEqual(.75);
    expect(lum(rgb(glassLight['--text']))).toBeLessThan(.05);
  });

  it('is never repainted by the Windows dark scheme (every "not light" rule spares it too)', () => {
    const notLight = [...css.matchAll(/:not\(\[data-theme="light"\][^)]*\)/g)].map((m) => m[0]);
    expect(notLight.length).toBeGreaterThan(0);
    for (const selector of notLight) expect(selector).toMatch(/\[data-theme="glass-light"\]/);
  });
});
