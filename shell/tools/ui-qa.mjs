// UI QA against the built frontend with the browser mock core.
// No microphone, receiver, OpenLess or external pages are touched.
// Env: DOTVOICE_DIST (built folder, default shell/dist), DOTVOICE_QA_PORT (default 5175),
//      DOTVOICE_QA_SHOTS (screenshot folder, default design/qa-0.13).
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromium } from 'playwright-core';
import { preview } from 'vite';

const root = resolve(import.meta.dirname, '..');
const dist = resolve(process.env.DOTVOICE_DIST || resolve(root, 'dist'));
const port = Number(process.env.DOTVOICE_QA_PORT || 5175);
const shots = resolve(process.env.DOTVOICE_QA_SHOTS || resolve(root, '..', 'design', 'qa-0.13'));
mkdirSync(shots, { recursive: true });
const server = await preview({ root, configLoader: 'native', build: { outDir: dist }, preview: { port, strictPort: true }, logLevel: 'error' });
const base = `http://localhost:${port}`;
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const results = [];
const check = async (name, fn, capture) => {
  try { await fn(); results.push(['PASS', name]); } catch (error) { results.push(['FAIL', name, error.message.split('\n')[0]]); }
  if (capture) {
    try { await capture(); } catch (error) { results.push(['FAIL', name + ': screenshot', error.message.split('\n')[0]]); }
  }
};
const reducedPrefs = `{mode:'input',category:'idea',sounds:{enabled:true,volume:'medium'},overlay:{enabled:true,on_switch:true,linger_seconds:30,position:null},airmouse:{enabled:true,skip_slideshow:true},hotkeys:{toggle_mode:'',arm_toggle:''},appearance:{theme:'system',reduced_motion:true}}`;
// Mid-recording in the mock's demo session (recording from 2.1 s, words every 110 ms from 2.4 s).
const MID_RECORDING_MS = 4200;
const PAGES = [['语音', 'voice'], ['笔记', 'notes'], ['设备', 'devices'], ['续航', 'battery'], ['设置', 'settings']];
const go = async (page, label) => {
  await page.locator('.nav-item', { hasText: label }).click();
  await page.waitForFunction((l) => document.querySelector('.nav-item[aria-current="page"]')?.textContent?.includes(l), label);
  await page.waitForTimeout(350);
};
const SETTINGS_TABS = [
  ['语音', ['set-engine', 'set-voice']],
  ['笔与按键', ['set-devices', 'set-keys', 'set-hotkeys']],
  ['飞鼠与演示', ['set-airmouse', 'set-present']],
  ['声音与胶囊', ['set-feedback']],
  ['外观', ['set-appearance']],
  ['通用', ['set-general']],
];
const settingsTab = async (page, label) => {
  await page.getByRole('tab', { name: label, exact: true }).click();
  await page.getByRole('tabpanel', { name: label, exact: true }).waitFor();
};
// How often the page has called a core method (the mock's call log).
const called = (page, method) => page.evaluate((m) => window.__demo.calls.filter((c) => c === m).length, method);
// Words that must be gone from the first `selector` (the words they replace fade out for a moment).
const without = (page, selector, pattern, timeout = 2000) => page.waitForFunction(([selector, source]) => {
  const el = document.querySelector(selector);
  return !!el && !new RegExp(source).test(el.innerText);
}, [selector, pattern.source], { timeout }).catch(async () => {
  throw new Error(`${selector} still shows ${pattern}: ${(await page.locator(selector).first().innerText().catch(() => '')).replace(/\n/g, ' | ')}`);
});
// The brand colour as the page resolves it, under the OS palette (theme null) or a
// forced data-theme: the swatch's --brand and a probe .btn-primary's gradient.
const brandOf = (page, theme) => page.evaluate((theme) => {
  const root = document.documentElement, was = root.dataset.theme;
  if (theme) root.dataset.theme = theme;
  const swatch = document.createElement('i');
  swatch.style.color = 'var(--brand)';
  const button = document.createElement('button');
  button.className = 'btn btn-primary';
  document.body.append(swatch, button);
  const out = { brand: getComputedStyle(swatch).color, button: getComputedStyle(button).backgroundImage };
  swatch.remove(); button.remove();
  if (theme) { if (was === undefined) delete root.dataset.theme; else root.dataset.theme = was; }
  return out;
}, theme);
// The logo's indigo (hue ~245, strongly saturated), not the 0.7 rose (#d23a68).
const isIndigo = (rgb) => {
  const [r, g, b] = rgb.match(/[\d.]+/g).map(Number);
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const hue = max === b && max > min ? 240 + (60 * (r - g)) / (max - min) : -1;
  return hue >= 235 && hue <= 255 && (max - min) / max > 0.6;
};
// WCAG contrast from rendered pixels: the median pixel of an element's box with its text and
// glyphs made transparent is the background; the foreground is its computed colour (alpha
// composited over that background) or the given colour.
const luminance = (rgb) => {
  const lin = (c) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
};
const contrast = (a, b) => { const x = luminance(a), y = luminance(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
// Hue in degrees of an "rgb(...)" string (-1 for a grey): recording is indigo, never the error red.
const hueOf = (rgb) => {
  const [r, g, b] = rgb.match(/[\d.]+/g).slice(0, 3).map((v) => Number(v) / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  if (max - min < 0.04) return -1;
  const h = max === r ? (g - b) / (max - min) : max === g ? 2 + (b - r) / (max - min) : 4 + (r - g) / (max - min);
  return (h * 60 + 360) % 360;
};
const isRed = (rgb) => { const h = hueOf(rgb); return h >= 0 && (h < 25 || h > 335); };
// The colour of `selector` under a forced theme (null: the page's own), from the first match.
const colourOf = (page, selector, theme = null) => page.evaluate(([selector, theme]) => {
  const root = document.documentElement, was = root.dataset.theme;
  if (theme) root.dataset.theme = theme;
  const el = document.querySelector(selector);
  const colour = el ? getComputedStyle(el).color : '';
  if (theme) { if (was === undefined) delete root.dataset.theme; else root.dataset.theme = was; }
  return colour;
}, [selector, theme]);
const contrastOf = async (page, locator, fg, weakest = false, settle = 400) => {
  const color = fg ?? (await locator.evaluate((e) => getComputedStyle(e).color)).match(/[\d.]+/g).map(Number);
  // Hide the text, keeping each node's own inline colour (React set some) to put back after.
  await locator.evaluate((e) => [e, ...e.querySelectorAll('*')].forEach((n) => {
    n.dataset.qaColor = n.style.getPropertyValue('color');
    n.style.setProperty('color', 'transparent', 'important');
  }));
  await page.mouse.move(0, 0);
  if (settle) await page.waitForTimeout(settle);
  const png = await locator.screenshot({ animations: 'disabled' });
  await locator.evaluate((e) => [e, ...e.querySelectorAll('*')].forEach((n) => {
    n.style.removeProperty('color');
    if (n.dataset.qaColor) n.style.setProperty('color', n.dataset.qaColor);
    delete n.dataset.qaColor;
  }));
  const pixels = await page.evaluate(async ([b64, weakest]) => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + b64;
    await img.decode();
    const canvas = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0);
    const d = ctx.getImageData(0, 0, img.width, img.height).data, px = [];
    for (let i = 0; i < d.length; i += 4) px.push([d[i], d[i + 1], d[i + 2]]);
    px.sort((a, b) => a[0] + a[1] + a[2] - (b[0] + b[1] + b[2]));
    return weakest ? px : [px[px.length >> 1]];
  }, [png.toString('base64'), weakest]);
  const a = color.length > 3 ? color[3] : 1;
  return pixels.reduce((lowest, bg) => Math.min(lowest, contrast(color.slice(0, 3).map((v, i) => v * a + bg[i] * (1 - a)), bg)), Infinity);
};

const enableGlass = async (page, reduced = true) => {
  await page.waitForFunction(() => window.__demo);
  await page.evaluate((reduced) => {
    localStorage.removeItem('dotvoice.glass-lite');
    const demo = window.__demo;
    demo.snap.prefs = { ...demo.snap.prefs, overlay: { ...demo.snap.prefs.overlay, linger_seconds: 30 }, appearance: { ...demo.snap.prefs.appearance, theme: 'glass', reduced_motion: reduced, reduce_transparency: false, glass_lite: false } };
    demo.emit('prefs', demo.snap.prefs);
  }, reduced);
  await page.waitForTimeout(450);
};
// Every fixture starts a new session; switching mode during recording keeps the old card.
const capsuleFixture = (kind) => {
  const demo = window.__demo;
  demo.state('disconnected', '');
  if (kind === 'refusal') { demo.refuse('paused', { quiet: false }); return; }
  demo.setMode(kind === 'note' ? 'notes' : 'input', 'key');
  demo.state('starting');
  demo.state('recording');
  if (kind === 'note') {
    demo.emit('result', { destination: 'notes', text: '玻璃里的文字清晰可读。\n边缘折射背景，内容保持安静。', seconds: .42 });
    demo.state('idle');
  }
};
const voiceScrollFixture = () => {
  window.__demo.state('processing');
  window.__demo.emit('result', { text: '这里是一段用于检查滚动与玻璃层次的模拟转写正文。'.repeat(50), destination: 'input', seconds: .42 });
  window.__demo.state('idle');
};
// How far each visible lens thumb sits from its host's current button, in px.
const lensDrift = (page, hosts) => page.evaluate((hosts) => [...document.querySelectorAll(hosts)].filter((host) => host.offsetParent).map((host) => {
  const lens = host.querySelector(':scope > .lg-thumb'), on = host.querySelector(':scope > button[aria-current="page"], :scope > button[aria-pressed="true"]');
  if (!lens || !on || getComputedStyle(lens).display === 'none') return null;
  const a = lens.getBoundingClientRect(), b = on.getBoundingClientRect();
  return Math.round(Math.max(Math.abs(a.left - b.left), Math.abs(a.top - b.top), Math.abs(a.width - b.width), Math.abs(a.height - b.height)) * 10) / 10;
}).filter((drift) => drift != null), hosts);
const attachedLens = async (page, selector) => {
  const info = await page.locator(selector).first().evaluate((el) => {
    const back = el.querySelector(':scope > .lg-back');
    const filter = getComputedStyle(el).getPropertyValue('--lg-lens').match(/#(lg-\d+)/)?.[1];
    const f = filter ? document.getElementById(filter) : null;
    return { host: el.classList.contains('lg-surface'), back: !!back, css: back ? getComputedStyle(back).backdropFilter : '',
      id: filter, shared: f?.parentElement?.parentElement?.id, display: f ? getComputedStyle(f.parentElement.parentElement).display : '', units: f?.getAttribute('filterUnits'), primitives: f?.getAttribute('primitiveUnits'),
      width: Number(f?.getAttribute('width')), height: Number(f?.getAttribute('height')),
      actual: [el.offsetWidth, el.offsetHeight], tiles: f?.querySelectorAll('feImage').length };
  });
  assert.ok(info.host && info.back && info.id && info.css.includes(info.id), `${selector}: ${JSON.stringify(info)}`);
  assert.equal(info.shared, 'lg-defs');
  assert.notEqual(info.display, 'none', 'shared SVG definitions remain available to the compositor');
  assert.equal(info.units, 'userSpaceOnUse');
  assert.equal(info.primitives, 'userSpaceOnUse');
  assert.equal(info.tiles, 8, 'eight edge/corner tiles plus the neutral centre');
  assert.ok(Math.abs(info.width - info.actual[0]) <= 1 && Math.abs(info.height - info.actual[1]) <= 1, JSON.stringify(info));
  assert.ok(info.width * info.height <= 120000, 'lens stays within the phase-1 area budget');
};

async function liquidGlassQA() {
  const first = results.length;
  for (const scheme of ['light', 'dark']) {
    const glass = await browser.newPage({ viewport: { width: 1200, height: 800 }, colorScheme: scheme });
    glass.setDefaultTimeout(3000);
    await glass.goto(base + '/');
    await enableGlass(glass);
    await check(`glass ${scheme}: a shared sized lens on the status`, async () => {
      assert.equal(await glass.evaluate(() => document.documentElement.classList.contains('lg')), true, 'glass policy enabled');
      assert.equal(await glass.locator('#liquid-lens').count(), 0, 'dead noise filter removed');
      await attachedLens(glass, '.status-pill');
    });
    await check(`glass ${scheme}: a shared sized lens on the toast`, async () => {
      await glass.evaluate(() => window.__demo.blocked());
      await glass.locator('.toast').first().waitFor({ timeout: 3000 });
      await attachedLens(glass, '.toast');
    });
    await check(`glass ${scheme}: a shared sized lens on the tooltip`, async () => {
      await go(glass, '设备');
      await glass.getByRole('button', { name: 'Tidepool：说明', exact: true }).hover();
      await glass.getByRole('tooltip').waitFor({ timeout: 3000 });
      await attachedLens(glass, '.tip');
    });
    await glass.mouse.move(600, 420);
    await glass.evaluate(() => document.querySelectorAll('.toast button[aria-label="关闭提示"]').forEach((b) => b.click()));
    await check(`glass ${scheme}: date chips stay on glass above scrolled notes`, async () => {
      await glass.setViewportSize({ width: 1200, height: 620 });
      await go(glass, '笔记');
      // The list's own scroller (the tag filter above it scrolls too, since 0.14.2).
      const scrolled = await glass.locator('section[aria-label="笔记列表"] > .scroll').evaluate((el) => { el.scrollTop = 65; return el.scrollTop; });
      assert.ok(scrolled > 0, 'notes are actually scrolled');
      await attachedLens(glass, '.day-chip');
    }, () => glass.screenshot({ path: resolve(shots, `glass-notes-scrolled-${scheme}.png`) }));
    await glass.setViewportSize({ width: 1200, height: 800 });
    await check(`glass ${scheme}: settings scroll underneath a shared sized sticky lens`, async () => {
      await go(glass, '设置');
      await settingsTab(glass, '语音');
      await glass.evaluate(() => { document.getElementById('main').scrollTop = 180; });
      await glass.waitForTimeout(250);
      await attachedLens(glass, '.section-bar');
      const over = await glass.evaluate(() => {
        const bar = document.querySelector('.section-bar').getBoundingClientRect(), section = document.querySelector('#set-engine').getBoundingClientRect();
        return section.top < bar.bottom && section.bottom > bar.bottom;
      });
      assert.equal(over, true, 'settings content passes underneath the sticky bar');
      assert.ok(await glass.locator('#lg-defs filter').count() <= 8, 'at most eight active lenses');
    }, () => glass.screenshot({ path: resolve(shots, `glass-settings-scrolled-${scheme}.png`) }));
    await check(`glass ${scheme}: the scrolled voice panel stays standard and 回到最新 stays on glass`, async () => {
      await go(glass, '语音');
      await glass.evaluate(voiceScrollFixture);
      await glass.waitForTimeout(500);
      const scroll = await glass.locator('.voice-transcript').evaluate((el) => {
        el.scrollTop = 30; el.dispatchEvent(new Event('scroll'));
        return { top: el.scrollTop, height: el.scrollHeight, view: el.clientHeight };
      });
      assert.ok(scroll.top > 0 && scroll.height > scroll.view + 40, `transcript actually overflows and scrolls: ${JSON.stringify(scroll)}`);
      await glass.locator('.transcript-latest').waitFor({ timeout: 3000 });
      await attachedLens(glass, '.transcript-latest');
      const panel = await glass.locator('section.stage').evaluate((el) => ({ color: getComputedStyle(el).backgroundColor, filter: getComputedStyle(el).backdropFilter }));
      assert.ok(!panel.filter.includes('url('), 'content is standard material');
      assert.ok(Number(panel.color.match(/[\d.]+/g)?.[3] ?? 1) >= .7, `standard panel ${panel.color}`);
    }, () => glass.screenshot({ path: resolve(shots, `glass-voice-scrolled-${scheme}.png`) }));
    await glass.close();
  }

  // The theme arrives after the first paint (the core's prefs), as on every real start: each lens
  // measures its button again, although no size changed (0.14.1 left the sidebar's 52 px low).
  // Reduced motion stays as it was: a change of it alone re-measures every lens.
  const late = await browser.newPage({ viewport: { width: 1200, height: 800 } });
  late.setDefaultTimeout(3000);
  await late.goto(base + '/');
  await late.locator('.nav-item[aria-current="page"]').waitFor();
  await check('glass after the first paint: the sidebar and mode lenses sit on their buttons', async () => {
    await enableGlass(late, false);
    await late.waitForTimeout(400);
    const drift = await lensDrift(late, '.sidebar, .mode-switch');
    assert.ok(drift.length === 2 && drift.every((d) => d <= 1.5), `lens drift ${JSON.stringify(drift)} px`);
  }, () => late.screenshot({ path: resolve(shots, 'glass-late-theme-sidebar.png') }));
  await check('glass after the first paint: the settings lenses sit on their buttons', async () => {
    await late.evaluate(() => { const demo = window.__demo; demo.snap.prefs = { ...demo.snap.prefs, appearance: { ...demo.snap.prefs.appearance, theme: 'dark' } }; demo.emit('prefs', demo.snap.prefs); });
    await go(late, '设置');
    await enableGlass(late, false);
    await late.waitForTimeout(400);
    const drift = await lensDrift(late, '.segmented');
    assert.ok(drift.length > 0 && drift.every((d) => d <= 1.5), `lens drift ${JSON.stringify(drift)} px`);
  });
  await late.close();

  const moving = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'no-preference' });
  moving.setDefaultTimeout(3000);
  await moving.clock.install();
  await moving.goto(base + '/');
  await enableGlass(moving, false);
  await moving.clock.pauseAt(await moving.evaluate(() => Date.now() + 50));
  await check('glass: the droplet stretches and boosts over a label during real travel', async () => {
    assert.equal(await moving.evaluate(() => document.documentElement.classList.contains('reduced') || matchMedia('(prefers-reduced-motion: reduce)').matches), false, 'fixture allows full motion');
    await moving.evaluate(() => {
      window.__qaDrop = [];
      const start = performance.now();
      const sample = (at) => {
        const el = document.querySelector('.mode-switch .lg-thumb');
        if (el) {
          const box = el.getBoundingClientRect(), buttons = [...document.querySelectorAll('.mode-switch button')];
          const from = buttons[0].getBoundingClientRect(), to = buttons[2].getBoundingClientRect();
          const centre = box.x + box.width / 2, origin = from.x + from.width / 2, target = to.x + to.width / 2;
          const crosses = buttons.some((b) => { const r = b.querySelector(':scope > span:not(.legacy-thumb):not(.pending-dot)').getBoundingClientRect(); return box.right > r.left && box.left < r.right; });
          window.__qaDrop.push({ moving: el.dataset.moving, boost: Number(el.dataset.boost), stretch: Number(el.dataset.stretch), lens: !!el.__lens, css: getComputedStyle(el.querySelector(':scope > .lg-back')).backdropFilter,
            progress: (centre - origin) / (target - origin), crosses });
        }
        if (at - start < 1000) requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
      [...document.querySelectorAll('.mode-switch button')].find((b) => b.textContent.includes('演示')).click();
    });
    await moving.clock.runFor(96);
    const mid = await moving.evaluate(() => window.__qaDrop.at(-1));
    assert.ok(mid && mid.moving === 'true' && mid.lens && mid.css.includes('url(') && mid.boost > 1.05 && mid.stretch > 1, JSON.stringify(mid));
    assert.ok(mid.progress > .05 && mid.progress < .95 && mid.crosses, `screenshot is mid-travel over a label: ${JSON.stringify(mid)}`);
  }, () => moving.screenshot({ path: resolve(shots, 'glass-slider-mid-move.png'), animations: 'allow' }));
  await moving.clock.resume();
  await check('glass: the settled droplet leaves the text undeformed and honours reduced motion', async () => {
    await moving.waitForTimeout(1000);
    const samples = await moving.evaluate(() => window.__qaDrop);
    assert.ok(samples.some((f) => f.moving === 'true' && f.lens && f.boost > 1.05 && f.stretch > 1), JSON.stringify(samples));
    const last = samples.at(-1);
    assert.ok(last && last.moving !== 'true' && !last.lens && !last.css.includes('url('), JSON.stringify(last));
    await moving.evaluate(() => window.__demo.emit('prefs', { ...window.__demo.snap.prefs, appearance: { theme: 'glass', reduced_motion: true } }));
    await moving.locator('.mode-switch button', { hasText: '输入' }).click();
    await moving.waitForTimeout(50);
    assert.equal(await moving.locator('.mode-switch .lg-thumb[data-moving="true"]').count(), 0, 'reduced motion suppresses the droplet');
  });
  await check('glass: slider and scroll frame intervals are measured and slow rendering invokes the watchdog', async () => {
    await enableGlass(moving, false);
    await go(moving, '设置');
    await settingsTab(moving, '语音');
    const timing = await moving.evaluate(async () => {
      const frames = [], started = performance.now();
      let last = 0;
      await new Promise((done) => {
        const frame = (at) => {
          if (last) frames.push(at - last);
          last = at;
          const elapsed = at - started, main = document.getElementById('main');
          main.scrollTop = 180 + 140 * Math.sin(elapsed / 320);
          if (elapsed < 3300) requestAnimationFrame(frame); else done();
        };
        const buttons = [...document.querySelectorAll('.mode-switch button')];
        buttons[2].click();
        setTimeout(() => buttons[0].click(), 700);
        setTimeout(() => buttons[1].click(), 1400);
        requestAnimationFrame(frame);
      });
      return { count: frames.length, over20: frames.filter((t) => t > 20).length, max: Math.max(...frames), mean: frames.reduce((a, b) => a + b, 0) / frames.length, lite: document.documentElement.classList.contains('lg-lite') };
    });
    console.log(`  glass frame intervals (headless Edge; native 780M acceptance still required): ${JSON.stringify(timing)}`);
    assert.ok(timing.count >= 20 && Number.isFinite(timing.mean), 'frame telemetry is available');
    // Headless GPU scheduling is not the native hardware budget; never call a sampled slow run 60 fps.
    if (timing.over20 / timing.count > .1) assert.equal(timing.lite, true, 'watchdog enters lite mode on sustained slow frames');
  });
  await moving.close();

  for (const [feature, value, file] of [['prefers-reduced-transparency', 'reduce', 'reduced-transparency'], ['prefers-contrast', 'more', 'contrast-more'], ['forced-colors', 'active', 'forced-colors']]) {
    const fallback = await browser.newPage({ viewport: { width: 1200, height: 800 } });
    fallback.setDefaultTimeout(3000);
    const cdp = await fallback.context().newCDPSession(fallback);
    await cdp.send('Emulation.setEmulatedMedia', { features: [{ name: feature, value }] });
    await fallback.goto(base + '/');
    await enableGlass(fallback);
    await go(fallback, '设置');
    await fallback.waitForFunction(() => Number(getComputedStyle(document.querySelector('#main .page')).opacity) >= .999);
    await check(`glass: ${feature} produces a solid frosted surface without an optical filter`, async () => {
      const style = await fallback.locator('.section-bar > .lg-back').evaluate((el) => ({ root: document.documentElement.className, filter: getComputedStyle(el).backdropFilter, background: getComputedStyle(el).backgroundColor }));
      assert.ok(!style.root.split(' ').includes('lg') && style.root.includes('lg-solid'), JSON.stringify(style));
      assert.ok(!style.filter.includes('url('), JSON.stringify(style));
      assert.ok(Number(style.background.match(/[\d.]+/g)?.[3] ?? 1) >= .9, JSON.stringify(style));
      assert.equal(await fallback.locator('#lg-defs filter').count(), 0);
    }, () => fallback.screenshot({ path: resolve(shots, `glass-fallback-${file}.png`) }));
    await fallback.close();
  }

  // The solid capsule (Windows transparency effects off, 减少透明度) in both glasses: 0.14.1 kept
  // white words on glass-light's pale solid tint.
  for (const theme of ['glass', 'glass-light']) {
    const solid = await browser.newPage({ viewport: { width: 500, height: 580 } });
    solid.setDefaultTimeout(3000);
    const cdp = await solid.context().newCDPSession(solid);
    await cdp.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-transparency', value: 'reduce' }] });
    await solid.goto(base + '/overlay.html');
    await enableGlass(solid);
    await solid.evaluate((theme) => { const demo = window.__demo; demo.snap.prefs = { ...demo.snap.prefs, appearance: { ...demo.snap.prefs.appearance, theme } }; demo.emit('prefs', demo.snap.prefs); }, theme);
    await check(`solid capsule in ${theme}: 4.5:1 title and hint on the opaque tint`, async () => {
      await solid.evaluate(capsuleFixture, 'refusal');
      const card = solid.locator('.capsule.view-chip');
      await card.waitFor({ timeout: 3000 });
      await solid.waitForTimeout(600);
      assert.ok(await solid.evaluate(() => document.documentElement.classList.contains('lg-solid')), 'the solid material is in use');
      const ratios = [await contrastOf(solid, card.locator('.lg-title'), undefined, true, 0), await contrastOf(solid, card.locator('.lg-faint').first(), undefined, true, 0)];
      assert.ok(ratios.every((v) => v >= 4.5), `${ratios.map((v) => v.toFixed(2)).join('/')} (title/hint)`);
    }, () => solid.screenshot({ path: resolve(shots, `solid-capsule-${theme}.png`) }));
    await solid.close();
  }

  for (const desk of ['doc', 'ide', 'photo']) {
    const cap = await browser.newPage({ viewport: { width: 500, height: 580 }, deviceScaleFactor: 1.5 });
    cap.setDefaultTimeout(3000);
    await cap.addInitScript(() => {
      window.__qaGlassDraws = 0;
      const draw = WebGL2RenderingContext.prototype.drawArrays;
      WebGL2RenderingContext.prototype.drawArrays = function (...args) { window.__qaGlassDraws++; return draw.apply(this, args); };
    });
    await cap.goto(base + '/overlay.html?desk=' + desk);
    await enableGlass(cap);
    for (const kind of ['input', 'note', 'refusal']) {
      await check(`glass capsule ${kind} ${desk}: a real WebGL fixture, 1 CSS px capture and 4.5:1 body/hint text`, async () => {
        await cap.evaluate(capsuleFixture, kind);
        const card = cap.locator(`.capsule.view-${kind === 'note' ? 'note' : kind === 'input' ? 'live' : 'chip'}`);
        await card.waitFor({ timeout: 3000 });
        await cap.waitForTimeout(1400);
        assert.ok((await card.getAttribute('class')).split(' ').includes('gl'), 'fixture uses the WebGL renderer');
        assert.equal(Number(await card.getAttribute('data-backdrop-width')), 500, 'one capture pixel per CSS px');
        assert.equal(await card.locator(':scope > canvas.lg-gl').count(), 1);
        const hint = kind === 'note' ? card.locator('.lg-divider .lg-faint').first() : card.locator('.lg-faint').first();
        if (kind === 'note') assert.equal(await card.locator('.capsule-score > canvas').isVisible(), false, 'no decorative white strokes above note lines');
        const body = kind === 'note' ? card.locator('p') : kind === 'refusal' ? card.locator('.lg-title') : card.locator('[data-live-title]');
        const ratios = [await contrastOf(cap, body, undefined, true, 0), await contrastOf(cap, hint, undefined, true, 0)];
        console.log(`  glass capsule contrast ${desk} ${kind} (weakest rendered background pixel): ${ratios.map((v) => v.toFixed(2)).join('/')}`);
        assert.ok(ratios.every((v) => v >= 4.5), `${desk} ${kind}: ${ratios.map((v) => v.toFixed(2)).join('/')} (body/hint)`);
        if (desk === 'doc' && kind !== 'note') assert.equal(await card.getAttribute('data-ink'), 'dark', 'small capsule flips to dark ink on white');
      }, () => cap.screenshot({ path: resolve(shots, `glass-capsule-${kind}-${desk}.png`) }));
    }
    await check(`glass capsule ${desk}: the settled glass stops drawing`, async () => {
      await cap.evaluate(capsuleFixture, 'note');
      await cap.locator('.capsule.view-note.gl').waitFor({ timeout: 3000 });
      await cap.waitForTimeout(1400);
      const before = await cap.evaluate(() => window.__qaGlassDraws);
      await cap.waitForTimeout(450);
      assert.equal(await cap.evaluate(() => window.__qaGlassDraws), before, 'no continuous WebGL draws while idle');
      assert.ok(before > 0, 'the fixture was actually drawn');
    });
    if (desk === 'photo') await check('glass capsule: WebGL context loss immediately restores the CSS fallback', async () => {
      await cap.evaluate(capsuleFixture, 'refusal');
      await cap.locator('.capsule.view-chip.gl').waitFor({ timeout: 3000 });
      await cap.waitForTimeout(1000);
      await cap.evaluate(() => {
        const canvas = document.querySelector('.capsule > canvas.lg-gl');
        const ext = canvas?.getContext('webgl2')?.getExtension('WEBGL_lose_context');
        if (!ext) throw new Error('WEBGL_lose_context is unavailable');
        ext.loseContext();
      });
      await cap.waitForFunction(() => !!document.querySelector('.capsule:not(.gl) .lg-glass'), null, { timeout: 3000 });
    }, () => cap.screenshot({ path: resolve(shots, 'glass-capsule-context-loss-fallback.png') }));
    await cap.close();
  }
  for (const [status, name, detail] of results.slice(first)) console.log(`${status}  ${name}${detail ? ' — ' + detail : ''}`);
}

try {
  await liquidGlassQA();
  // The light liquid glass (0.14): its own palette on the shared glass material - also while
  // Windows itself is dark (the system scheme must not repaint it).
  {
    const light = await browser.newPage({ viewport: { width: 1200, height: 800 }, colorScheme: 'dark' });
    light.setDefaultTimeout(3000);
    await light.goto(base + '/');
    await light.waitForFunction(() => window.__demo);
    await light.evaluate(() => {
      localStorage.removeItem('dotvoice.glass-lite');
      const demo = window.__demo;
      demo.snap.prefs = { ...demo.snap.prefs, appearance: { ...demo.snap.prefs.appearance, theme: 'glass-light', reduced_motion: true, reduce_transparency: false, glass_lite: false } };
      demo.emit('prefs', demo.snap.prefs);
    });
    await light.waitForTimeout(450);
    await check('glass light theme: the shared glass material with a light palette and dark ink, even when Windows is dark', async () => {
      const info = await light.evaluate(() => ({ theme: document.documentElement.dataset.theme, lg: document.documentElement.classList.contains('lg'),
        ink: getComputedStyle(document.body).color, scheme: getComputedStyle(document.documentElement).colorScheme }));
      assert.equal(info.theme, 'glass-light');
      assert.equal(info.lg, true, 'glass policy enabled');
      assert.equal(info.scheme, 'light');
      const [r, g, b] = info.ink.match(/\d+/g).map(Number);
      assert.ok(r + g + b < 200, 'dark ink: ' + info.ink);
      await attachedLens(light, '.status-pill');
      for (const [label, name] of [['语音', 'voice'], ['设备', 'devices'], ['笔记', 'notes'], ['续航', 'battery']]) {
        await go(light, label);
        await light.screenshot({ path: resolve(shots, `glass-light-${name}.png`) });
      }
      await go(light, '设备');
      const art = await light.evaluate(() => [...document.querySelectorAll('.da')].map((el) => getComputedStyle(el).getPropertyValue('--da-k').trim()));
      assert.ok(art.length > 0 && art.every((k) => k === '0'), 'the device pictures keep their light rendering: ' + art.join(','));
      await go(light, '设置');
      await settingsTab(light, '外观');
      await light.locator('.theme-option[aria-checked="true"]', { hasText: '液态玻璃 · 浅' }).waitFor();
      // The tab's content fades in: shoot it settled.
      await light.waitForFunction(() => {
        let opacity = 1;
        for (let n = document.querySelector('.theme-picker'); n; n = n.parentElement) opacity *= Number(getComputedStyle(n).opacity);
        return opacity > .99;
      });
      await light.screenshot({ path: resolve(shots, 'glass-light-settings-appearance.png') });
    });
    await light.close();
  }
  for (const scheme of ['light', 'dark']) {
    for (const [width, height] of [[1200, 800], [880, 620]]) {
      const page = await browser.newPage({ viewport: { width, height }, colorScheme: scheme, reducedMotion: 'reduce' });
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
      await page.goto(base + '/');
      await page.getByRole('button', { name: '启用语音' }).waitFor();
      for (const [label, file] of PAGES) {
        await go(page, label);
        await page.waitForTimeout(450);
        await page.screenshot({ path: resolve(shots, width === 1200 ? `${file}-${scheme}.png` : `${file}-${scheme}-${width}.png`) });
      }
      if (width === 1200) {
        // Every token block: light, [data-theme=dark], the OS dark palette and glass.
        await check(`${scheme}: the brand colour is the logo's indigo in every theme (no 0.7 rose)`, async () => {
          for (const theme of scheme === 'light' ? [null, 'dark'] : [null, 'glass']) {
            const { brand, button } = await brandOf(page, theme);
            assert.ok(isIndigo(brand), `${theme ?? scheme}: --brand is ${brand}`);
            assert.ok(button.includes(brand) && !button.includes('rgb(210, 58, 104)'), `${theme ?? scheme}: .btn-primary is ${button}`);
          }
        });
      }
      await check(`${scheme} ${width}: no console errors across pages`, async () => assert.deepEqual(errors, []));
      await page.close();
    }
  }

  const page = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await page.goto(base + '/');
  await page.getByRole('button', { name: '启用语音' }).waitFor();

  await check('title-bar switch and voice mode dots cover all three modes', async () => {
    assert.equal(await page.locator('[data-mode-card] .mode-dot').count(), 3);
    for (const [label, long, mode] of [['演示', '演示模式', 'present'], ['输入', '输入到光标', 'input'], ['笔记', '留作笔记', 'notes']]) {
      const button = page.locator('header[data-tauri-drag-region] button', { hasText: label });
      await button.click();
      await page.waitForFunction((l) => document.querySelector('header [aria-pressed="true"]')?.textContent?.includes(l), label);
      assert.equal(await button.getAttribute('aria-pressed'), 'true');
      assert.equal(await page.locator('[data-mode-card]').getAttribute('data-mode-card'), mode);
      assert.equal(await page.locator('[data-mode-card]').getByRole('button', { name: long, exact: true }).getAttribute('aria-pressed'), 'true');
    }
    for (const [long, label] of [['输入到光标', '输入'], ['演示模式', '演示'], ['留作笔记', '笔记']]) {
      const dot = page.locator('[data-mode-card]').getByRole('button', { name: long, exact: true });
      await dot.click();
      await page.waitForFunction((l) => document.querySelector('header [aria-pressed="true"]')?.textContent?.includes(l), label);
      assert.equal(await dot.getAttribute('aria-pressed'), 'true');
    }
  });

  await check('sidebar shows each present pen with its own battery, plus Tidepool (never an absent pen)', async () => {
    const rows = page.locator('.dock [data-dock-row]');
    await page.waitForFunction(() => document.querySelectorAll('.dock [data-dock-row]').length === 3);
    const text = (await rows.allTextContents()).join('\n');
    for (const want of ['BS-OH085 #1', '76%', 'BS-OH085 #2', '18%', 'Tidepool', '未上报']) assert.ok(text.includes(want), `missing ${want}`);
    assert.match(await rows.filter({ hasText: 'BS-OH085 #2' }).innerText(), /BS-OH085 #2[\s\S]*18%/);
    assert.ok(!text.includes('BS-OH085 #3'), 'absent pen listed');
    assert.equal(await page.locator('[data-dock-row="baseus:c0ffee01"]').count(), 0);
    await page.locator('.dock-head', { hasText: '3 台在线' }).waitFor();
    assert.equal(await rows.count(), 3);
  });

  await check('Tidepool battery says 未上报 and explains why on hover', async () => {
    await page.locator('[data-dock-row="tidepool"] .dock-na', { hasText: '未上报' }).hover();
    const tip = page.getByRole('tooltip');
    await tip.waitFor({ timeout: 3000 });
    assert.match(await tip.innerText(), /Tidepool 固件 4.0.6 起才把电量发给电脑/);
    await page.mouse.move(600, 420);
    await tip.waitFor({ state: 'detached', timeout: 3000 });
  });

  await check('devices page lists every paired pen with battery and status words, plus Tidepool', async () => {
    await go(page, '设备');
    try {
      await page.waitForFunction(() => document.querySelectorAll('.pen-card[data-instance]').length === 3);
      for (const [id, name, battery] of [['baseus:3f9a12c0', 'BS-OH085 #1', '76%'], ['baseus:7b21e4d9', 'BS-OH085 #2', '18%']]) {
        const pen = page.locator(`[data-instance="${id}"]`);
        const text = await pen.innerText();
        assert.ok(text.includes(name) && text.includes(battery), text);
        assert.equal(await pen.locator('.state-chip').innerText(), '已连接');
      }
      const absent = page.locator('[data-instance="baseus:c0ffee01"].is-away');
      assert.equal(await absent.locator('.state-chip[data-state="offline"]').innerText(), '未连接');
      const tidepool = page.locator('article').filter({ has: page.getByRole('heading', { name: 'Tidepool OS', exact: true }) });
      assert.match(await tidepool.locator('.tp-metrics').innerText(), /无线在线[\s\S]*未上报/);
    } finally {
      await go(page, '语音');
    }
  });

  await check('a newly plugged-in pen appears live from the "instances" event', async () => {
    await page.evaluate(() => {
      const list = window.__demo.snap.instances.map((p) => ({ ...p }));
      list.push({ id: 'baseus:5eed0004', model: 'baseus', label: 'BS-OH085 #4', present: true, battery: { percent: 100, reported_at: Date.now() / 1000 }, last_used: null, active: false });
      window.__demo.setInstances(list);
    });
    await page.waitForFunction(() => document.querySelectorAll('.dock [data-dock-row]').length === 4);
    assert.match(await page.locator('[data-dock-row="baseus:5eed0004"]').innerText(), /BS-OH085 #4[\s\S]*100%/);
    // Its number tells two pens apart: the whole name fits, at the widest battery reading too.
    const name = page.locator('[data-dock-row="baseus:5eed0004"] .truncate');
    assert.ok(await name.evaluate((el) => el.scrollWidth <= el.clientWidth), 'the tray cuts the pen\'s name');
    await page.locator('.dock-head', { hasText: '4 台在线' }).waitFor();
    await page.evaluate(() => window.__demo.setInstances(window.__demo.snap.instances.filter((p) => p.id !== 'baseus:5eed0004')));
    await page.waitForFunction(() => document.querySelectorAll('.dock [data-dock-row]').length === 3);
    assert.equal(await page.locator('[data-dock-row="baseus:5eed0004"]').count(), 0);
    await page.locator('.dock-head', { hasText: '3 台在线' }).waitFor();
  });

  // 0.14.1 cut PV60 to "PV60 PV…" beside "约 90%" on a 150 % display: the name had no spare pixel.
  await check('a PV60 with an estimated battery keeps its whole name in the tray, at full and narrow width', async () => {
    const saved = await page.evaluate(() => window.__demo.snap.instances);
    try {
      await page.evaluate(() => {
        const list = window.__demo.snap.instances.map((p) => ({ ...p }));
        list.unshift({ id: 'pv60:c85418a1', model: 'pv60', label: null, present: true, battery: { percent: 90, reported_at: Date.now() / 1000, estimate: true }, last_used: null, active: false });
        window.__demo.setInstances(list);
      });
      const row = page.locator('[data-dock-row="pv60:c85418a1"]');
      await row.waitFor();
      for (const width of [1200, 960]) {
        await page.setViewportSize({ width, height: 800 });
        await page.waitForTimeout(150);
        const room = await page.evaluate(() => {
          const ctx = document.createElement('canvas').getContext('2d');
          return [...document.querySelectorAll('.dock-row-in > .truncate')].map((el) => {
            const cs = getComputedStyle(el);
            ctx.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
            return [el.textContent, Math.floor(el.clientWidth - ctx.measureText(el.textContent).width)];
          });
        });
        assert.ok(room.every(([, spare]) => spare >= 4), `names need at least 4 px to spare at ${width} px: ${JSON.stringify(room)}`);
      }
      assert.match(await row.innerText(), /PV60[\s\S]*90%/);
      assert.match(await row.getAttribute('aria-label'), /约 90%（按电压估算）/);
      assert.equal(await row.locator('.battery-wrap').getAttribute('title'), '按电压估算');
    } finally {
      await page.setViewportSize({ width: 1200, height: 800 });
      await page.evaluate((list) => window.__demo.setInstances(list), saved);
    }
  });

  await check('enable button arms the (mock) core', async () => {
    await page.getByRole('button', { name: '启用语音' }).click();
    await page.getByRole('button', { name: '暂停语音' }).waitFor({ timeout: 3000 });
  });

  await check('local preview words stay hidden: the voice page shows the voice line, then the final text', async () => {
    await page.evaluate(() => (window).__demo.play('notes'));  // no streaming source configured
    await page.locator('main [data-wave-only]').waitFor({ timeout: 6000 });
    await page.waitForTimeout(MID_RECORDING_MS - 2100);
    const text = await page.locator('main').innerText();
    assert.ok(text.includes('正在听') && text.includes('说完显示文字'), 'waveform-only state');
    assert.ok(!text.includes('长按翻译键胶囊'), 'local guesses are not shown');
    await page.screenshot({ path: resolve(shots, 'voice-notes-wave.png') });
    await page.waitForFunction(() => document.querySelector('main')?.textContent?.includes('长按翻译键，胶囊就告诉我'), null, { timeout: 15000 });
    assert.equal(await page.locator('main [data-wave-only]').count(), 0);
  });

  await check('accurate live words (OpenLess / cloud) still stream into the voice page', async () => {
    await page.evaluate(() => (window).__demo.play('notes', { source: 'remote' }));
    await page.waitForFunction(() => document.querySelector('main')?.textContent?.includes('长按翻译键胶囊'), null, { timeout: 12000 });
    assert.equal(await page.locator('main [data-wave-only]').count(), 0);
    await page.screenshot({ path: resolve(shots, 'voice-notes-live.png') });
    await page.waitForFunction(() => document.querySelector('main')?.textContent?.includes('长按翻译键，胶囊就告诉我'), null, { timeout: 15000 });
  });

  await check('a new recording after a result never blanks the window (0.8 black screen)', async () => {
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.evaluate(() => (window).__demo.play('input'));
    await page.waitForFunction(() => document.querySelector('main')?.textContent?.includes('读取配置文件，'), null, { timeout: 15000 });
    await page.evaluate(() => (window).__demo.play('notes'));
    await page.waitForTimeout(3500);
    assert.deepEqual(errors, []);
    assert.equal(await page.locator('.nav-item').count(), 5);
  });

  await check('the pen that is recording is marked in the sidebar and says 正在录音 on its device card', async () => {
    await page.waitForFunction(() => document.querySelector('[data-dock-row="baseus:3f9a12c0"]')?.getAttribute('data-state') === 'recording', null, { timeout: 8000 });
    assert.equal(await page.locator('[data-dock-row="baseus:3f9a12c0"] .live-bars').count(), 1);
    try {
      await go(page, '设备');
      const pen = page.locator('[data-instance="baseus:3f9a12c0"] .state-chip[data-state="recording"]');
      await pen.waitFor({ timeout: 3000 });
      assert.ok((await pen.innerText()).includes('正在录音'));
      // Sound bars (the shape says "recording", also under reduced motion), not a pulsing dot.
      assert.equal(await pen.locator('.live-bars').count(), 1);
    } finally {
      await go(page, '语音');
    }
    await page.waitForFunction(() => document.querySelector('[data-dock-row="baseus:3f9a12c0"]')?.getAttribute('data-state') !== 'recording', null, { timeout: 20000 });
  });

  await check('recording is never the error red (B26): bars, status words and the title-bar pill are indigo in every theme', async () => {
    await page.evaluate(() => window.__demo.play('input'));
    await page.waitForFunction(() => document.querySelector('[data-dock-row="baseus:3f9a12c0"]')?.getAttribute('data-state') === 'recording', null, { timeout: 8000 });
    try {
      for (const [label, selectors] of [
        ['语音', ['.status-pill[data-phase="recording"] .live-bars', '[data-dock-row="baseus:3f9a12c0"][data-state="recording"] .live-bars', '.status-pill[data-phase="recording"]']],
        ['设备', ['[data-instance="baseus:3f9a12c0"] .state-chip[data-state="recording"] .live-bars', '[data-instance="baseus:3f9a12c0"] .state-chip[data-state="recording"]']],
      ]) {
        await go(page, label);
        await page.locator(selectors[0]).waitFor({ timeout: 3000 });
        for (const theme of [null, 'dark', 'glass']) {
          for (const selector of selectors) {
            const colour = await colourOf(page, selector, theme);
            assert.ok(colour, `missing ${selector}`);
            const hue = hueOf(colour);
            assert.ok(!isRed(colour) && hue >= 225 && hue <= 265, `${theme ?? 'light'} ${selector}: ${colour} (hue ${hue.toFixed(0)})`);
          }
        }
      }
      // The error red stays for errors: the engine's own failure dot.
      assert.ok(isRed(await page.evaluate(() => { const i = document.createElement('i'); i.className = 'dot'; i.dataset.tone = 'bad'; document.body.append(i);
        const c = getComputedStyle(i).backgroundColor; i.remove(); return c; })), 'an error dot is red');
    } finally {
      await go(page, '语音');
      await page.waitForFunction(() => window.__demo.snap.state.phase === 'idle', null, { timeout: 20000 });
    }
  });

  await check('the recording timer keeps counting across a page switch', async () => {
    await page.waitForFunction(() => window.__demo.snap.state.phase === 'idle', null, { timeout: 20000 });
    await go(page, '语音');
    await page.evaluate(() => window.__demo.play('input'));
    await page.waitForFunction(() => window.__demo.snap.state.phase === 'recording', null, { timeout: 5000 });
    await page.waitForTimeout(1600);
    await go(page, '笔记');
    await go(page, '语音');
    const text = await page.locator('section.stage header').innerText();
    const time = /正在听\s*(\d+):(\d{2})/.exec(text);
    assert.ok(time && Number(time[1]) * 60 + Number(time[2]) >= 2, `the timer restarted: ${text}`);
    await page.waitForFunction(() => window.__demo.snap.state.phase === 'idle', null, { timeout: 15000 });
  });

  await check('voice page: a PV60 microphone still opening says 开麦中… with no timer, slow says so honestly, then it listens and ends with 语音键', async () => {
    await go(page, '语音');
    // The last recording's end-to-text time (usage recent_sessions[].latency).
    await page.locator('main [data-latency]', { hasText: '上一段：结束操作到出字 1.0 s' }).waitFor({ timeout: 3000 });
    try {
      await page.evaluate(() => window.__demo.pv60('input', { slow: true, hold: 'slow' }));
      await page.locator('main [data-wave-only][data-mic="warming"]', { hasText: '开麦中…' }).waitFor({ timeout: 3000 });
      const header = await page.locator('section.stage header').innerText();
      assert.ok(header.includes('开麦中') && !/\d:\d{2}/.test(header), `no timer while the microphone opens: ${header}`);
      assert.equal(await page.locator('section.stage').getAttribute('data-listening'), 'false', 'not listening yet');
      await page.locator('main [data-wave-only][data-mic="slow"]', { hasText: '麦克风还在打开' }).waitFor({ timeout: 3000 });
      assert.ok((await page.locator('main').innerText()).includes('再按一次语音键结束'));
      await page.evaluate(() => window.__demo.state('idle', ''));
      // Live: the stage listens, the timer runs from now, the stop hint names the PV60's key (B25:
      // the pages describe BS-OH085, but the PV60 records) and the recording pen is named (two pens online).
      await page.evaluate(() => window.__demo.pv60('input', { hold: 'tail' }));
      await page.locator('section.stage[data-listening="true"]').waitFor({ timeout: 3000 });
      await page.locator('section.stage header [data-owner]', { hasText: 'PV60' }).waitFor({ timeout: 2000 });
      const footer = await page.locator('section.stage footer').innerText();
      assert.ok(footer.includes('再按一次语音键结束') && !footer.includes('⑥'), footer);
      await page.locator('section.stage header', { hasText: '正在收尾…' }).waitFor({ timeout: 5000 });
      await page.screenshot({ path: resolve(shots, 'voice-pv60-tail.png') });
    } finally {
      await page.evaluate(() => window.__demo.state('idle', ''));
    }
  });

  await check('voice page: a stop pressed while the PV60 microphone was still opening says 正在收尾…, never "press again"; the title pill rings, never green', async () => {
    await go(page, '语音');
    try {
      await page.evaluate(() => window.__demo.pv60('input', { slow: true, hold: 'slow' }));
      await page.locator('main [data-wave-only][data-mic="warming"]').waitFor({ timeout: 3000 });
      // Still opening: 开麦中 with the grey ring of something on its way, not the green "ready" dot.
      await page.locator('.status-pill[data-mic="warming"]', { hasText: '开麦中' }).waitFor({ timeout: 2000 });
      assert.equal(await page.locator('.status-pill .dot-ring').count(), 1, 'the opening microphone shows a ring');
      assert.equal(await page.locator('.status-pill .dot[data-on]').count(), 0, 'never the green ready dot while the microphone opens');
      await page.locator('main [data-wave-only][data-mic="slow"]').waitFor({ timeout: 3000 });
      // The user does what the slow hint says: the stop. The core keeps mic 'slow' and adds the tail.
      await page.evaluate(() => { const d = window.__demo; d.snap.state = { ...d.snap.state, tail: true }; d.emit('state', d.snap.state); });
      await page.locator('main [data-wave-only][data-mic="unheard"]', { hasText: '正在收尾…' }).waitFor({ timeout: 3000 });
      // No "press again" after the stop, nor the opening words.
      await without(page, 'section.stage', /再按一次语音键结束|麦克风还在打开|开麦中/);
      const stage = await page.locator('section.stage').innerText();
      assert.ok(stage.includes('还没收到笔的声音'), stage);
      assert.equal(await page.locator('section.stage').getAttribute('data-listening'), 'false', 'nothing heard: not the listening stage');
      await page.locator('.status-pill[data-mic="unheard"]', { hasText: '正在收尾' }).waitFor({ timeout: 2000 });
      assert.equal(await page.locator('.status-pill .dot[data-on]').count(), 0);
    } finally {
      await page.evaluate(() => window.__demo.state('idle', ''));
    }
    // The newest recording was cancelled (no end-to-text time): no older recording's time as 上一段.
    const usage = await page.evaluate(() => window.__demo.snap.usage);
    try {
      await page.locator('main [data-latency]').waitFor({ timeout: 3000 });
      await page.evaluate(() => {
        const d = window.__demo, now = Date.now() / 1000;
        d.emit('usage', { ...d.snap.usage, recent_sessions: [...d.snap.usage.recent_sessions,
          { audio_seconds: 2, speech_seconds: 1, ended: now, outcome: 'interrupted', latency: { stop_to_text_ms: null } }] });
      });
      await page.locator('main [data-latency]').waitFor({ state: 'detached', timeout: 3000 });
    } finally {
      await page.evaluate((u) => window.__demo.emit('usage', u), usage);
    }
  });

  await check('an engine error says why on the voice page; an exited core offers 重新启动核心 and says why a restart failed (B35)', async () => {
    await go(page, '语音');
    try {
      await page.evaluate(() => window.__demo.state('error', 'OpenLess 远程输入暂不可达；保持启用时将自动重连'));
      await page.locator('main', { hasText: '语音引擎没有接通' }).waitFor({ timeout: 3000 });
      assert.ok((await page.locator('main').innerText()).includes('OpenLess 远程输入暂不可达'));
      await page.getByRole('button', { name: '立即重试', exact: true }).waitFor({ timeout: 2000 });
      await page.evaluate(() => { const d = window.__demo; d.coreQa.restartError = '找不到点声核心程序（预览）'; d.emit('core_exit', { code: 1, restarting: false, message: '点声核心已退出' }); });
      await page.locator('.banner[role="alert"]', { hasText: '点声核心已退出' }).waitFor({ timeout: 3000 });
      // The orb restarts the core instead of arming one that is gone.
      await page.locator('.orb-btn[aria-label="重新启动核心"]').waitFor({ timeout: 2000 });
      const before = await called(page, 'action');
      await page.locator('.banner').getByRole('button', { name: '重新启动核心' }).click();
      await page.locator('[data-restart-error]', { hasText: '找不到点声核心程序' }).waitFor({ timeout: 3000 });
      await page.locator('.orb-btn[aria-label="重新启动核心"]').click();
      await page.locator('.toast', { hasText: '找不到点声核心程序' }).waitFor({ timeout: 3000 });
      assert.equal(await called(page, 'action'), before, 'no arm sent to an exited core');
    } finally {
      await page.evaluate(() => { const d = window.__demo; d.coreQa.restartError = ''; d.emit('ready', { ...d.snap, state: { phase: 'idle', message: '', armed: true } }); d.state('idle', ''); });
      await page.evaluate(() => document.querySelectorAll('.toast button[aria-label="关闭提示"]').forEach((b) => b.click()));
    }
    await page.locator('.banner[role="alert"]').waitFor({ state: 'detached', timeout: 3000 });
  });

  await check('a switch deferred to the end of the recording is cancelled by clicking the current mode', async () => {
    await go(page, '语音');
    await page.evaluate(() => {
      window.__demo.state('recording');
      window.__demo.emit('mode', { value: window.__demo.snap.destination, pending: 'present', source: 'key', armed: true });
    });
    const badge = page.locator('[data-mode-card] .mode-card-pending', { hasText: '本段结束后切到演示' });
    await badge.waitFor({ timeout: 3000 });
    const before = await called(page, 'set_mode');
    await page.locator('[data-mode-card] .mode-dot[aria-pressed="true"]').click();
    await badge.waitFor({ state: 'detached', timeout: 3000 });
    assert.equal(await called(page, 'set_mode'), before + 1);
    // The title-bar switch too.
    await page.evaluate(() => window.__demo.emit('mode', { value: window.__demo.snap.destination, pending: 'present', source: 'key', armed: true }));
    const dot = page.locator('header .pending-dot');
    await dot.waitFor({ timeout: 3000 });
    await page.locator('header[data-tauri-drag-region] button[aria-pressed="true"]').click();
    await dot.waitFor({ state: 'detached', timeout: 3000 });
    await page.evaluate(() => window.__demo.state('idle'));
  });

  await check('reduced motion keeps the main button ring still while listening', async () => {
    const prefs = await page.evaluate(() => window.__demo.snap.prefs);
    try {
      await page.evaluate((p) => window.__demo.emit('prefs', { ...p, appearance: { ...p.appearance, reduced_motion: true } }), prefs);
      await page.evaluate(() => window.__demo.state('recording'));
      await page.locator('.orb-wrap[data-listening="true"]').waitFor();
      for (const level of [0.01, 0.2, 0.05]) {
        await page.evaluate((l) => window.__demo.emit('level', l), level);
        await page.waitForTimeout(60);
      }
      assert.equal(await page.locator('.orb-wrap .orb-ring').evaluate((el) => el.style.transform), '');
    } finally {
      await page.evaluate((p) => { window.__demo.emit('prefs', p); window.__demo.state('idle'); }, prefs);
    }
  });

  await check('a resting score repaints its voice lines when Windows switches to dark', async () => {
    const ink = () => page.evaluate(() => {
      const c = document.querySelector('.voice-transcript canvas');
      const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
      let n = 0, sum = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 40) { n++; sum += d[i] + d[i + 1] + d[i + 2]; }
      return n ? sum / n / 3 : -1;
    });
    await page.waitForTimeout(1800);  // the answer's reveal has finished: the canvas is at rest
    const light = await ink();
    try {
      await page.emulateMedia({ colorScheme: 'dark' });
      await page.waitForTimeout(400);
      const dark = await ink();
      assert.ok(light >= 0 && light < 120 && dark > 150, `ink ${light} → ${dark}`);
    } finally {
      await page.emulateMedia({ colorScheme: 'light' });
    }
  });

  await check('Ctrl+number switches pages', async () => {
    await page.keyboard.press('Control+2');
    await page.waitForFunction(() => document.querySelector('.nav-item[aria-current="page"]')?.textContent?.includes('笔记'));
    await page.keyboard.press('Control+1');
    await page.waitForFunction(() => document.querySelector('.nav-item[aria-current="page"]')?.textContent?.includes('语音'));
  });

  await check('notes are newest first with exact times, and delete can be undone', async () => {
    // The earlier demo note session saves its note ~0.9 s after recording ends: let it land
    // first, or the count below races it (a pre-existing flake, 2026-10-14).
    await page.waitForFunction(() => ['idle', 'disconnected'].includes(window.__demo.snap.state.phase), null, { timeout: 20000 });
    await page.waitForTimeout(400);
    await go(page, '笔记');
    const items = page.locator('[data-note-id]');
    await items.first().waitFor();
    assert.match(await items.first().innerText(), /\d{2}:\d{2}:\d{2}/);
    const before = await items.count();
    const firstId = await items.first().getAttribute('data-note-id');
    await page.getByRole('button', { name: /删除/ }).click();
    await page.getByRole('button', { name: '撤销' }).waitFor();
    await page.waitForFunction((n) => document.querySelectorAll('[data-note-id]').length === n, before - 1);
    await page.getByRole('button', { name: '撤销' }).click();
    await page.waitForFunction((n) => document.querySelectorAll('[data-note-id]').length === n, before);
    assert.equal(await items.first().getAttribute('data-note-id'), firstId, 'restored note returns to the top');
  });

  await check('tags can be added from the suggestion and filtered', async () => {
    const before = await page.locator('[data-note-id]').count();
    // After the undo the detail pane swaps notes (AnimatePresence mode="wait"): the leaving
    // pane fades out first. On a slow CPU a click on 标签 landed there, and its input was
    // unmounted under the cursor (2026-10-14). Wait for the restored note's pane alone.
    await page.waitForFunction(() => {
      const panes = document.querySelectorAll('[data-note-detail]');
      return panes.length === 1 && panes[0].getAttribute('data-note-detail') === document.querySelector('[data-note-id]')?.getAttribute('data-note-id');
    });
    await page.getByRole('button', { name: '标签', exact: true }).click();
    await page.getByPlaceholder('标签名').fill('试验');
    await page.getByPlaceholder('标签名').press('Enter');
    await page.getByRole('button', { name: /^试验/ }).first().waitFor();
    await page.locator('[role="group"][aria-label="按标签筛选"] button', { hasText: '试验' }).click();
    await page.waitForFunction(() => document.querySelectorAll('[data-note-id]').length === 1);
    await page.screenshot({ path: resolve(shots, 'notes-tag-filter.png') });
    await page.locator('[role="group"][aria-label="按标签筛选"] button', { hasText: '全部' }).click();
    await page.waitForFunction((n) => document.querySelectorAll('[data-note-id]').length === n, before);
  });

  await check('removing the last note of a tag filter falls back to 全部 (never an empty filter with no chip on)', async () => {
    const group = page.locator('[role="group"][aria-label="按标签筛选"]');
    await group.locator('button', { hasText: '试验' }).click();
    await page.waitForFunction(() => document.querySelectorAll('[data-note-id]').length === 1);
    await page.waitForFunction(() => document.querySelectorAll('[data-note-detail]').length === 1);
    await page.getByRole('button', { name: '移除标签 试验' }).click();
    await group.locator('button[aria-pressed="true"]', { hasText: '全部' }).waitFor({ timeout: 3000 });
    assert.equal(await group.locator('button', { hasText: '试验' }).count(), 0);
    assert.ok(await page.locator('[data-note-id]').count() > 1);
  });

  await check('an unsaved 整理稿 survives opening another note and leaving the page', async () => {
    const items = page.locator('[data-note-id]');
    const [first, second] = [await items.nth(0).getAttribute('data-note-id'), await items.nth(1).getAttribute('data-note-id')];
    const shown = (id) => page.waitForFunction((id) => {
      const panes = document.querySelectorAll('[data-note-detail]');
      return panes.length === 1 && panes[0].getAttribute('data-note-detail') === id;
    }, id);
    await items.nth(0).click();
    await shown(first);
    await page.getByRole('button', { name: '编辑', exact: true }).click();
    const editor = page.getByRole('textbox', { name: '编辑整理稿' });
    await editor.fill('未保存的草稿内容');
    await page.locator(`[data-note-id="${second}"]`).click();
    await shown(second);
    assert.equal(await editor.count(), 0);
    await page.locator(`[data-note-id="${first}"]`).click();
    await shown(first);
    assert.equal(await editor.inputValue(), '未保存的草稿内容', 'back on the note: the draft is still there');
    await go(page, '设备');
    await go(page, '笔记');
    await shown(first);
    assert.equal(await editor.inputValue(), '未保存的草稿内容', 'back on the page: the draft is still there');
    await page.getByRole('button', { name: '取消', exact: true }).click();
    await editor.waitFor({ state: 'detached' });
    assert.ok(!(await page.locator('[data-note-detail]').innerText()).includes('未保存的草稿内容'));
  });

  await check('search filters notes, Esc clears it', async () => {
    const before = await page.locator('[data-note-id]').count();
    const box = page.getByRole('textbox', { name: '搜索笔记' });
    await box.fill('对照组');
    await page.waitForFunction(() => document.querySelectorAll('[data-note-id]').length === 1);
    await box.press('Escape');
    await page.waitForFunction((n) => document.querySelectorAll('[data-note-id]').length === n, before);
  });

  await check('day headers stay inside the rounded list panel', async () => {
    const ok = await page.evaluate(() => {
      const list = document.querySelector('section.glass');
      const box = list.getBoundingClientRect();
      return [...list.querySelectorAll('.sticky')].every((h) => { const r = h.getBoundingClientRect(); return r.left >= box.left && r.right <= box.right; });
    });
    assert.equal(ok, true);
  });

  await check('880×620: long note titles and tags leave the body and edit/save controls reachable', async () => {
    const crowded = await browser.newPage({ viewport: { width: 1600, height: 1200 } });
    crowded.setDefaultTimeout(3000);
    try {
      await crowded.goto(base);
      await enableGlass(crowded);
      await go(crowded, '笔记');
      const ids = await crowded.locator('[data-note-id]').evaluateAll((els) => els.slice(0, 3).map((el) => el.dataset.noteId));
      assert.equal(ids.length, 3);
      const title = '长标题需要在小窗口中完整阅读并保留正文与编辑操作'.repeat(3).slice(0, 48);
      for (const [index, id] of ids.entries()) {
        await crowded.locator(`[data-note-id="${id}"]`).click();
        const detail = crowded.locator(`[data-note-detail="${id}"]:not([inert])`);
        await detail.waitFor();
        if (index === 0) {
          await detail.getByRole('button', { name: '编辑', exact: true }).click();
          await detail.getByRole('textbox', { name: '编辑整理稿' }).fill(title + '\n' + '正文需要始终可读，并且能够编辑保存。'.repeat(40));
          await detail.getByRole('button', { name: '保存修改', exact: true }).click();
          await detail.getByRole('textbox', { name: '编辑整理稿' }).waitFor({ state: 'detached' });
        }
        const remove = detail.getByRole('button', { name: /^移除标签 / });
        while (await remove.count()) {
          const label = await remove.first().getAttribute('aria-label');
          await remove.first().click();
          await detail.getByRole('button', { name: label, exact: true }).waitFor({ state: 'detached' });
        }
        for (let tag = 0; tag < 8; tag++) {
          const name = `标签${index}${tag}需要完整显示文字`;
          assert.equal(name.length, 12);
          await detail.getByRole('button', { name: '标签', exact: true }).click();
          // A combobox: the input suggests existing tags (list="tag-options").
          const input = detail.getByRole('combobox', { name: '新标签' });
          await input.fill(name);
          await input.press('Enter');
          await detail.getByRole('button', { name: `移除标签 ${name}`, exact: true }).waitFor();
          await input.waitFor({ state: 'detached' });
        }
      }
      await crowded.setViewportSize({ width: 880, height: 620 });
      const filters = crowded.getByRole('group', { name: '按标签筛选' });
      const list = crowded.getByRole('region', { name: '笔记列表' });
      assert.ok((await list.boundingBox()).height >= 120, 'the note list retains a usable height');
      assert.ok(await filters.evaluate((el) => el.scrollHeight > el.clientHeight), 'global tags scroll instead of consuming the page');
      await crowded.locator(`[data-note-id="${ids[0]}"]`).click();
      const detail = crowded.locator(`[data-note-detail="${ids[0]}"]:not([inert])`);
      await detail.waitFor();
      assert.equal((await detail.locator('h2').innerText()).length, 48);
      assert.equal(await detail.getByRole('button', { name: /^移除标签 / }).count(), 8);
      const body = detail.locator('[data-note-body]');
      assert.ok((await body.boundingBox()).height >= 120, 'the reading body retains at least 120px');
      const edit = detail.getByRole('button', { name: '编辑', exact: true });
      const reachable = (button) => button.evaluate((el) => {
        const r = el.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth && el.contains(hit);
      });
      assert.ok(await reachable(edit), '编辑 is visible and unobstructed');
      await edit.click();
      // 编辑 moves the version row (the header shrinks): its thumb moves with it, never glides after it.
      await crowded.waitForTimeout(60);
      const gap = await detail.locator('[aria-label="版本"]').evaluate((group) => {
        const thumb = group.querySelector('.thumb').getBoundingClientRect(), on = group.querySelector('[aria-pressed="true"]').getBoundingClientRect();
        return Math.max(Math.abs(thumb.top - on.top), Math.abs(thumb.left - on.left));
      });
      assert.ok(gap <= 1, `the version thumb stays on 整理稿 (${gap} px away)`);
      assert.ok((await body.boundingBox()).height >= 120, 'the editing body retains at least 120px');
      const save = detail.getByRole('button', { name: '保存修改', exact: true });
      assert.ok(await reachable(save), '保存修改 is visible and unobstructed');
      await save.click();
      await detail.getByRole('textbox', { name: '编辑整理稿' }).waitFor({ state: 'detached' });
      await crowded.screenshot({ path: resolve(shots, 'notes-long-title-tags-880.png') });
    } finally {
      await crowded.close();
    }
  });

  await check('pens can be renamed inline, and the new name shows everywhere', async () => {
    await go(page, '设备');
    await page.getByRole('button', { name: /重命名 BS-OH085 #1/ }).click();
    const input = page.getByRole('textbox', { name: '笔的名称' });
    await input.fill('会议室');
    await input.press('Enter');
    await page.locator('[data-instance="baseus:3f9a12c0"]', { hasText: '会议室' }).waitFor();
    await go(page, '语音');
    await page.locator('[data-dock-row="baseus:3f9a12c0"]', { hasText: '会议室' }).waitFor();
    await go(page, '设备');
    // Esc cancels without saving
    await page.getByRole('button', { name: /重命名 BS-OH085 #2/ }).click();
    await page.getByRole('textbox', { name: '笔的名称' }).fill('不要保存');
    await page.getByRole('textbox', { name: '笔的名称' }).press('Escape');
    assert.ok(!(await page.locator('main').innerText()).includes('不要保存'));
    await page.screenshot({ path: resolve(shots, 'devices-renamed.png') });
  });

  await check('a pen name: at most 16 characters, a failed rename keeps the input, empty restores the default', async () => {
    await page.getByRole('button', { name: /重命名 会议室/ }).click();
    const input = page.getByRole('textbox', { name: '笔的名称' });
    assert.equal(await input.getAttribute('maxlength'), '16');
    await page.evaluate(() => window.__demo.fail('rename_instance', '名称没能保存'));
    await input.fill('第二会议室');
    await input.press('Enter');
    await page.locator('.toast', { hasText: '名称没能保存' }).waitFor({ timeout: 3000 });
    assert.equal(await input.inputValue(), '第二会议室', 'the typed name is kept');
    await input.fill('');
    await input.press('Enter');
    await page.locator('[data-instance="baseus:3f9a12c0"]', { hasText: 'BS-OH085 #1' }).waitFor({ timeout: 3000 });
    await page.locator('.toast', { hasText: '已恢复默认名称' }).waitFor({ timeout: 3000 });
  });

  await check('both models stand by automatically: no model to pick, and the PV60 records with 单击切换 only (no 按住说话)', async () => {
    await page.evaluate(() => window.__demo.state('disconnected'));
    try {
      await page.locator('[data-device-auto="true"]', { hasText: '自动：按哪支笔就用哪支笔' }).waitFor({ timeout: 3000 });
      assert.equal(await page.getByRole('button', { name: '使用这个型号' }).count(), 0, 'nothing to switch: every pen records');
      // The PV60's press and release arrive together: 按住说话 cannot work and is not offered (plan §2.4).
      await page.locator('[data-model="pv60"] [data-pv60-mode]', { hasText: '单击切换' }).waitFor({ timeout: 3000 });
      assert.equal(await page.locator('[role="group"][aria-label="PV60 录音方式"]').count(), 0);
      assert.ok(!(await page.locator('main').innerText()).includes('按住说话'), 'no 按住说话 anywhere on the page');
      assert.equal(await page.evaluate(() => window.__demo.snap.preference), 'auto');
    } finally {
      await page.evaluate(() => window.__demo.state('idle'));
      await page.evaluate(() => document.querySelectorAll('.toast button[aria-label="关闭提示"]').forEach((b) => b.click()));
    }
  });

  await check('a PV60 standing by tells its receiver and its pen apart, and only hints gently when the pen is quiet', async () => {
    const before = await page.evaluate(() => ({ devices: window.__demo.snap.devices, selected: window.__demo.snap.selected }));
    try {
      await page.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => d.id === 'pv60'
        ? { ...d, present: true, standby: { state: 'ready', ready: true, pen_at: null, pen_what: null } } : d), selected: 'baseus', preference: 'auto' }));
      const card = page.locator('[data-model="pv60"]');
      await card.locator('[data-standby="pv60"]', { hasText: '待命' }).waitFor({ timeout: 3000 });
      await card.locator('[data-pv60-standby]', { hasText: '接收器：已就绪' }).waitFor({ timeout: 3000 });
      await card.locator('[data-pv60-wake-hint]', { hasText: '若按键无反应，请打开笔的电源或按键唤醒' }).waitFor({ timeout: 3000 });
      assert.ok(!(await card.innerText()).includes('失败'), 'a quiet pen is no error');
      await page.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => d.id === 'pv60'
        ? { ...d, present: true, standby: { state: 'ready', ready: true, pen_at: Date.now() / 1000 - 5, pen_what: 'key' } } : d), selected: 'baseus' }));
      await card.locator('[data-pv60-standby]', { hasText: '笔：刚刚有活动（按键）' }).waitFor({ timeout: 3000 });
      assert.equal(await card.locator('[data-pv60-wake-hint]').count(), 0);
      await page.screenshot({ path: resolve(shots, 'devices-auto-standby.png') });
    } finally {
      await page.evaluate((b) => window.__demo.emit('devices', b), before);
    }
  });

  await check('a tooltip opened by keyboard focus closes when the page scrolls', async () => {
    const na = page.locator('main [data-battery-na][tabindex="0"]');
    await na.focus();
    const tip = page.getByRole('tooltip');
    await tip.waitFor({ timeout: 3000 });
    await page.evaluate(() => { const main = document.getElementById('main'); main.scrollTop += 120; main.dispatchEvent(new Event('scroll')); });
    await tip.waitFor({ state: 'detached', timeout: 2000 });
    await page.evaluate(() => { document.activeElement?.blur(); document.getElementById('main').scrollTop = 0; });
  });

  await check('a long settings tooltip near the top flips down and stays wholly inside the viewport', async () => {
    const tooltipPage = await browser.newPage({ viewport: { width: 880, height: 620 } });
    tooltipPage.setDefaultTimeout(3000);
    try {
      await tooltipPage.goto(base);
      await enableGlass(tooltipPage);
      await go(tooltipPage, '设置');
      await settingsTab(tooltipPage, '飞鼠与演示');
      const info = tooltipPage.getByRole('button', { name: '飞鼠变成完整的鼠标：说明', exact: true });
      await info.waitFor();
      const position = await info.evaluate(async (el) => {
        const main = document.getElementById('main');
        const target = main.getBoundingClientRect().top + main.querySelector('.section-bar').offsetHeight + 8;
        main.scrollTop += el.getBoundingClientRect().top - target;
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        const r = el.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return { top: r.top, target, reachable: el.contains(hit) };
      });
      assert.ok(Math.abs(position.top - position.target) <= 2 && position.reachable,
        `the settings info button is visible just below the sticky tabs: ${JSON.stringify(position)}`);
      // Use the actual position: Locator.hover would scroll the trigger back under the sticky tabs.
      const trigger = await info.boundingBox();
      await tooltipPage.mouse.move(trigger.x + trigger.width / 2, trigger.y + trigger.height / 2);
      const tip = tooltipPage.getByRole('tooltip');
      await tip.waitFor();
      await tooltipPage.waitForTimeout(250);
      const rect = await tip.boundingBox();
      assert.ok((await tip.innerText()).length > 80, 'the fixture opens a long explanation');
      assert.ok(rect.height > trigger.y - 16, 'the measured tooltip cannot fit above the trigger');
      assert.ok(rect.y >= trigger.y + trigger.height, 'insufficient space above flips the tooltip below');
      assert.ok(rect.x >= 0 && rect.y >= 0 && rect.x + rect.width <= 880 && rect.y + rect.height <= 620,
        `the whole tooltip stays in the viewport: ${JSON.stringify(rect)}`);
      await tooltipPage.screenshot({ path: resolve(shots, 'settings-tooltip-top-880.png') });
    } finally {
      await tooltipPage.close();
    }
  });

  await check('present tools can be chosen in settings', async () => {
    await go(page, '设置');
    assert.equal(await page.getByRole('tab', { name: '语音', exact: true }).getAttribute('aria-selected'), 'true', 'settings opens on voice');
    await settingsTab(page, '飞鼠与演示');
    await page.getByRole('button', { name: /^聚光灯/ }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('button[aria-pressed="true"]')].some((b) => b.textContent.startsWith('聚光灯')));
  });

  await check('settings tabs select exactly their sections and keep selection while scrolling', async () => {
    assert.equal(await page.getByRole('tablist', { name: '设置分类' }).getByRole('tab').count(), 6);
    for (const [label, sections] of SETTINGS_TABS) {
      await settingsTab(page, label);
      const tab = page.getByRole('tab', { name: label, exact: true });
      assert.equal(await tab.getAttribute('aria-selected'), 'true', label);
      assert.equal(await tab.getAttribute('aria-current'), 'true', label);
      assert.equal(await page.getByRole('tab', { selected: true }).count(), 1);
      assert.equal(await page.locator('[role="tabpanel"]').count(), 1);
      assert.deepEqual(await page.locator('.settings-section').evaluateAll((els) => els.map((el) => el.id)), sections, label);
      await page.evaluate(() => { document.getElementById('main').scrollTop = 180; });
      assert.equal(await tab.getAttribute('aria-selected'), 'true', label + ' after scrolling');
    }
  });

  await check('语音引擎 comes first: four engine cards, the running one marked 正在使用', async () => {
    await go(page, '设置');
    await settingsTab(page, '语音');
    await page.locator('#set-engine', { hasText: '远程输入已开启' }).waitFor();
    assert.equal(await page.evaluate(() => document.querySelector('.settings-section')?.id), 'set-engine');
    assert.equal(await page.locator('#set-engine .engine-card').count(), 4);
    const text = await page.locator('#set-engine').innerText();
    for (const want of ['豆包语音', '推荐', '阿里云百炼', 'OpenLess', '其他语音软件', '正在使用', '检测到 闪电说', '重新运行配置向导']) assert.ok(text.includes(want), `missing ${want}`);
    assert.equal(await page.locator('.engine-card[data-current="true"]').getAttribute('data-engine'), 'openless');
    assert.equal(await page.locator('#set-engine .engine-steps').count(), 0, 'ready OpenLess hides the setup steps');
    assert.ok((await page.locator('#set-engine').innerText()).includes('局域网监听'), 'OpenLess LAN note');
  });

  // 0.14.13: OpenLess 2.0.5 keeps its settings in its database, which 0.14.12 could not read: it then
  // said remote input was off and unpaired. Unreadable settings claim nothing; a live connection says on.
  await check('OpenLess settings that cannot be read: never "未开", and "已开启" once connected', async () => {
    const unread = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
    try {
      await unread.goto(base + '/?openless=unread');
      await go(unread, '设置');
      await settingsTab(unread, '语音');
      const section = unread.locator('#set-engine');
      await section.locator('text=读不到远程输入设置').waitFor();
      const text = await section.innerText();
      assert.ok(!text.includes('远程输入未开') && !text.includes('远程输入未配对'), 'nothing claimed that cannot be read');
      assert.equal(await unread.locator('.engine-card[data-engine="openless"]', { hasText: '运行中 · 远程输入未开' }).count(), 0);
      await unread.evaluate(() => window.__demo.state('idle'));   // armed: connected to OpenLess
      await section.getByRole('button', { name: '刷新' }).click();
      await section.locator('text=远程输入已开启').waitFor();
      assert.equal(await section.locator('.engine-steps').count(), 0, 'connected: the how-to steps aside');
    } finally {
      await unread.close();
    }
  });

  // 0.14.13 (F4): while a key saves, its field is read-only. A key typed over it then was wiped by the
  // save's success, and 测试连接 tested the first key.
  await check('a key field is read-only while its key saves', async () => {
    const slow = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
    try {
      await slow.goto(base + '/?slowsave=1');
      await go(slow, '设置');
      await settingsTab(slow, '语音');
      await slow.locator('.engine-card[data-engine="volc"]').click();
      const field = slow.getByLabel('豆包 API Key');
      await field.fill('vk-qa-first-0123456789');
      await field.press('Enter');
      await slow.locator('[data-secret="volc.api_key"][data-saving]').waitFor();
      assert.equal(await field.getAttribute('readonly'), '', 'read-only while saving');
      await field.press('End');
      await slow.keyboard.type('XYZ');
      assert.equal(await field.inputValue(), 'vk-qa-first-0123456789', 'nothing typed over it');
      await slow.locator('[data-secret="volc.api_key"] .secret-mask', { hasText: '6789' }).waitFor();
    } finally {
      await slow.close();
    }
  });

  await check('豆包语音: a saved key is shown masked only, 测试连接 answers inline, then it becomes the engine', async () => {
    await settingsTab(page, '语音');
    const raw = 'vk-qa-RAW-0123456789abcdef';
    await page.locator('.engine-card[data-engine="volc"]').click();
    const use = page.getByRole('button', { name: '使用豆包语音' });
    await use.waitFor();
    assert.equal(await use.isDisabled(), true, 'no key yet: cannot switch');
    assert.ok((await page.locator('#set-engine').innerText()).includes('先保存 API Key'));
    await page.getByLabel('豆包 API Key').fill(raw);
    await page.locator('[data-secret="volc.api_key"]').getByRole('button', { name: '保存' }).click();
    await page.locator('[data-secret="volc.api_key"] .secret-mask', { hasText: 'cdef' }).waitFor();
    assert.ok(!(await page.content()).includes(raw), 'the typed key left the page');
    await page.locator('[data-test="volc"] .btn').click();
    await page.locator('[data-test="volc"] .test-result[data-tone="ok"]', { hasText: '豆包语音连接正常' }).waitFor({ timeout: 4000 });
    await use.click();
    await page.locator('.engine-card[data-engine="volc"][data-current="true"]').waitFor();
    await page.locator('[data-engine-status]', { hasText: '豆包语音' }).waitFor();
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.engine.kind), 'volc');
    assert.ok((await page.locator('#set-engine .section-title').innerText()).includes('当前：豆包语音'), 'section hint names it');
  });

  await check('阿里云百炼 and 润色: model / region switches, custom polish shows URL, model, key and prompt', async () => {
    await settingsTab(page, '语音');
    await page.locator('.engine-card[data-engine="dashscope"]').click();
    const models = page.locator('[role="group"][aria-label="百炼模型"]');
    await models.getByRole('button', { name: 'Paraformer v2' }).click();
    await page.waitForFunction(() => window.__demo.snap.prefs.engine.dashscope.model === 'paraformer-realtime-v2');
    // Paraformer is Beijing-only: Singapore switches to Fun-ASR and no longer offers it.
    await page.locator('[role="group"][aria-label="百炼地域"]').getByRole('button', { name: '新加坡' }).click();
    await page.waitForFunction(() => window.__demo.snap.prefs.engine.dashscope.region === 'intl'
      && window.__demo.snap.prefs.engine.dashscope.model === 'fun-asr-realtime');
    assert.equal(await models.getByRole('button', { name: 'Paraformer v2' }).count(), 0, 'no Paraformer in Singapore');
    const polish = page.locator('[role="group"][aria-label="润色方式"]');
    await polish.getByRole('button', { name: '自定义' }).click();
    for (const label of ['润色 Base URL', '润色模型', '润色 API Key', '自定义润色提示词']) await page.getByLabel(label).waitFor();
    // Half filled in, the voice still works (typed as recognised): said inline, never a blocked engine.
    const incomplete = page.locator('[data-polish-incomplete]');
    assert.match(await incomplete.innerText(), /还缺 Base URL、模型.*按识别原文输入/);
    await page.getByLabel('润色 Base URL').fill('http://api.example.com/v1');
    await page.getByLabel('润色 Base URL').press('Enter');
    await page.locator('.toast', { hasText: 'Base URL' }).waitFor({ timeout: 3000 });
    assert.equal(await page.getByLabel('润色 Base URL').inputValue(), '', 'a refused value is reverted');
    await page.getByLabel('润色 Base URL').fill('https://api.example.com/v1');
    await page.getByLabel('润色 Base URL').press('Enter');
    await page.waitForFunction(() => window.__demo.snap.prefs.engine.polish.base_url === 'https://api.example.com/v1');
    await page.waitForFunction(() => !document.querySelector('[data-polish-incomplete]')?.textContent?.includes('Base URL'));
    assert.match(await incomplete.innerText(), /还缺 模型/);
    // Esc leaves a text field without saving what was typed.
    await page.getByLabel('润色模型').fill('esc-model');
    await page.getByLabel('润色模型').press('Escape');
    assert.equal(await page.getByLabel('润色模型').inputValue(), '', 'Esc restores the field');
    await page.waitForTimeout(200);
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.engine.polish.model), '', 'Esc never saves');
    assert.equal(await page.locator('.field-wrap', { has: page.getByLabel('润色模型') }).locator('.field-ok').count(), 0, 'no "已保存" tick');
    await page.screenshot({ path: resolve(shots, 'polish-incomplete.png') });
    await polish.getByRole('button', { name: '原文' }).click();
    await page.getByLabel('润色 Base URL').waitFor({ state: 'detached' });
  });

  await check('其他语音软件: detected apps first, the pen microphone in the hint, warning chips, a typed shortcut', async () => {
    await settingsTab(page, '语音');
    await page.locator('.engine-card[data-engine="hotkey"]').click();
    const tiles = page.locator('.app-tile');
    await tiles.first().waitFor();
    assert.equal(await tiles.first().getAttribute('data-profile'), 'shandianshuo', 'the running app is first');
    assert.match(await tiles.first().innerText(), /闪电说[\s\S]*运行中/);
    assert.match(await page.locator('[data-profile="wechat"]').innerText(), /版本过旧/);
    assert.match(await page.locator('[data-mic-hint]').innerText(), /BaseusPresent/);
    for (const id of ['admin', 'syllable', 'ctrlwin']) await page.locator(`.warn-chip[data-warn="${id}"]`).waitFor();
    await page.locator('#set-engine').getByRole('button', { name: '手动输入' }).click();
    await page.getByLabel('手动输入快捷键').fill('ctrl+alt+space');
    await page.getByLabel('手动输入快捷键').press('Enter');
    await page.waitForFunction(() => window.__demo.snap.prefs.engine.hotkey.keys === 'Ctrl + Alt + 空格');
    await page.locator('#set-engine .keycaps', { hasText: '空格' }).waitFor();
    await page.locator('#set-engine').getByRole('button', { name: '恢复默认快捷键' }).click();
    await page.waitForFunction(() => window.__demo.snap.prefs.engine.hotkey.keys === '');
    await page.getByRole('button', { name: '使用闪电说' }).click();
    await page.locator('[data-engine-status]', { hasText: '闪电说' }).waitFor();
    // Back to OpenLess for the rest of the run.
    await page.locator('.engine-card[data-engine="openless"]').click();
    await page.getByRole('button', { name: '使用 OpenLess' }).click();
    await page.locator('.engine-card[data-engine="openless"][data-current="true"]').waitFor();
  });

  // The Doubao key is saved and OpenLess runs: the hint shows. Its button text is AA and the
  // current engine's white glyph keeps 3:1 on its tile in every theme (a light text shade of
  // the OpenLess violet once filled the dark tile: white on pale lavender, 2.4:1).
  await check('Doubao hint button and the current engine icon stay legible in light, dark and glass', async () => {
    await settingsTab(page, '语音');
    const hint = page.locator('[data-engine-hint="volc"]');
    await hint.waitFor();
    const button = hint.getByRole('button', { name: '使用豆包语音' });
    const tile = page.locator('.engine-card[data-engine="openless"][data-current="true"] .engine-ico');
    const was = await page.evaluate(() => document.documentElement.dataset.theme ?? null);
    const found = [];
    try {
      for (const theme of ['light', 'dark', 'glass']) {
        await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
        await page.waitForTimeout(800);  // colours and backgrounds transition (.2–.3 s)
        const text = await contrastOf(page, button);
        const glyph = await contrastOf(page, tile, [255, 255, 255]);
        found.push(`${theme} ${text.toFixed(2)}/${glyph.toFixed(2)}`);
        assert.ok(text >= 4.5, `${theme}: 使用豆包语音 is ${text.toFixed(2)}:1 (needs 4.5)`);
        assert.ok(glyph >= 3, `${theme}: the white OpenLess glyph is ${glyph.toFixed(2)}:1 (needs 3)`);
      }
    } finally {
      await page.evaluate((t) => { if (t === null) delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t; }, was);
    }
    console.log(`  contrast text/glyph: ${found.join(', ')}`);
  });

  // 百炼 and 其他语音软件 once used their fill colour for text: the 实验 badge was 2.5:1 in light.
  await check('百炼 and 其他语音软件 card icons and the 实验 badge stay legible in light, dark and glass', async () => {
    await settingsTab(page, '语音');
    const card = (kind) => page.locator(`.engine-card[data-engine="${kind}"]`);
    const was = await page.evaluate(() => document.documentElement.dataset.theme ?? null);
    const found = [];
    try {
      for (const theme of ['light', 'dark', 'glass']) {
        await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
        await page.waitForTimeout(800);
        const badge = await contrastOf(page, card('hotkey').locator('.engine-badge'));
        const icons = [await contrastOf(page, card('dashscope').locator('.engine-ico')), await contrastOf(page, card('hotkey').locator('.engine-ico'))];
        found.push(`${theme} ${badge.toFixed(2)}/${icons.map((r) => r.toFixed(2)).join('/')}`);
        assert.ok(badge >= 4.5, `${theme}: 实验 is ${badge.toFixed(2)}:1 (needs 4.5)`);
        for (const icon of icons) assert.ok(icon >= 3, `${theme}: an engine icon is ${icon.toFixed(2)}:1 (needs 3)`);
      }
    } finally {
      await page.evaluate((t) => { if (t === null) delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t; }, was);
    }
    console.log(`  contrast badge/icons: ${found.join(', ')}`);
  });

  await check('new preferences are wired: 气声识别, 随拿随用, 拦截放映快捷键, 桌面图标状态点, 在线文字与调试录音', async () => {
    await settingsTab(page, '语音');
    const prefs = () => page.evaluate(() => window.__demo.snap.prefs);
    const whisper = page.locator('[role="group"][aria-label="气声识别"]');
    await whisper.getByRole('button', { name: '始终' }).click();
    await page.waitForFunction(() => window.__demo.snap.prefs.voice.whisper === 'on');
    assert.equal(await whisper.getByRole('button', { name: '始终' }).getAttribute('aria-pressed'), 'true');
    assert.equal(await page.getByRole('switch', { name: /显示本机预览文字|原文极速落字/ }).count(), 0, 'retired local recognition controls are absent');
    assert.equal(await page.getByRole('switch', { name: '实时预览文字' }).count(), 0, 'one live-text switch, not two');
    for (const [group, label, read] of [['笔与按键', '随拿随用', (p) => p.devices.coexist], ['笔与按键', '拦截笔的放映快捷键', (p) => p.pen.guard_shortcuts], ['外观', '桌面图标实时状态点', (p) => p.appearance.live_shortcut]]) {
      await settingsTab(page, group);
      const before = read(await prefs());
      await page.getByRole('switch', { name: label }).click();
      await page.waitForTimeout(200);
      assert.equal(read(await prefs()), !before, label);
      assert.equal(await page.getByRole('switch', { name: label }).isChecked(), !before, label + ' (checked state)');
    }
    await settingsTab(page, '语音');
    await whisper.getByRole('button', { name: '自动' }).click();
    // Debug recordings: off by default; on, the folder can be opened (the core never uploads them).
    const diag = page.getByRole('switch', { name: '保存最近 3 段录音用于调试' });
    assert.equal(await diag.isChecked(), false, 'debug recordings are off by default');
    assert.ok((await page.locator('#set-voice').innerText()).includes('仅本机，24 小时后自动删除'));
    assert.equal(await page.locator('#set-voice').getByRole('button', { name: '打开文件夹' }).count(), 0);
    await diag.click();
    await page.waitForFunction(() => window.__demo.snap.prefs.diagnostics.save_audio === true);
    await page.locator('#set-voice').getByRole('button', { name: '打开文件夹' }).click();
    await page.locator('#set-voice').screenshot({ path: resolve(shots, 'settings-voice-diagnostics.png') });
    await diag.click();
    await page.waitForFunction(() => window.__demo.snap.prefs.diagnostics.save_audio === false);
  });

  await check('兼容管理员权限窗口: off by default, explained, and only the switch turns it on (mock UAC + core connection)', async () => {
    await go(page, '设置');
    await settingsTab(page, '通用');
    const section = page.locator('#set-general');
    const toggle = page.getByRole('switch', { name: '兼容管理员权限窗口' });
    const row = section.locator('.setting-row', { has: toggle });
    await section.getByText('普通模式').waitFor({ timeout: 3000 });
    assert.equal(await toggle.isChecked(), false, 'never on by itself');
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.general.run_elevated), false);
    const description = await row.locator('.setting-desc').innerText();
    assert.ok(description.includes('向管理员权限窗口模拟点击、滚动和文字输入'));
    const before = await page.evaluate(() => ({ ...window.__demo.elevation }));
    await row.locator('.info-btn').hover();
    const tip = page.getByRole('tooltip');
    await tip.waitFor({ timeout: 3000 });
    const detail = await tip.innerText();
    for (const want of ['确认一次 Windows 管理员提示', 'Program Files', '管理员组件', '登录 Windows 时启动管理员核心', '界面使用普通权限', '更新组件需再次确认', '关闭时删除管理员任务和组件，并使用普通核心']) assert.ok(detail.includes(want), `missing ${want}`);
    await page.mouse.move(0, 0);
    await tip.waitFor({ state: 'detached', timeout: 3000 });
    assert.deepEqual(await page.evaluate(() => ({ ...window.__demo.elevation })), before, 'reading the explanation never changes elevation');
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.general.run_elevated), false);
    await section.screenshot({ path: resolve(shots, 'settings-general-elevation-off.png') });
    await toggle.click();
    await page.locator('.toast', { hasText: '管理员核心已连接' }).waitFor({ timeout: 3000 });
    await page.waitForFunction(() => window.__demo.snap.prefs.general.run_elevated === true);
    await section.getByText('已加固 · 管理员核心运行中').waitFor({ timeout: 3000 });
    assert.equal(await toggle.isChecked(), true);
    await section.screenshot({ path: resolve(shots, 'settings-general-elevation-on.png') });
    await toggle.click();
    await page.locator('.toast', { hasText: '点声已使用普通核心' }).waitFor({ timeout: 3000 });
    await page.waitForFunction(() => window.__demo.snap.prefs.general.run_elevated === false);
    assert.equal(await toggle.isChecked(), false);
    await page.evaluate(() => { window.__demo.elevation.agent_connected = false; });
  });

  await check('启动时恢复上次的语音启用状态: on by default, explained, and the switch writes general.restore_armed', async () => {
    await go(page, '设置');
    await settingsTab(page, '通用');
    const section = page.locator('#set-general');
    const toggle = page.getByRole('switch', { name: '启动时恢复上次的语音启用状态' });
    assert.equal(await toggle.isChecked(), true, 'on by default');
    assert.ok((await section.innerText()).includes('关闭后，每次启动需要手动点「启用语音」'));
    await toggle.click();
    await page.waitForFunction(() => window.__demo.snap.prefs.general.restore_armed === false);
    assert.equal(await toggle.isChecked(), false);
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.general.run_elevated), false, 'the elevation setting is untouched');
    await toggle.click();
    await page.waitForFunction(() => window.__demo.snap.prefs.general.restore_armed === true);
    // An older core without the preference: shown as on.
    const prefs = await page.evaluate(() => window.__demo.snap.prefs);
    await page.evaluate((p) => window.__demo.emit('prefs', { ...p, general: { run_elevated: false } }), prefs);
    assert.equal(await toggle.isChecked(), true, 'a missing value reads as on');
    await page.evaluate((p) => window.__demo.emit('prefs', p), prefs);
  });

  await check('shortcut fields: Tab moves on, and Shift+Tab or a bare F5 never become global shortcuts', async () => {
    await settingsTab(page, '笔与按键');
    const field = page.getByRole('textbox', { name: '切换模式快捷键' });
    const focused = () => field.evaluate((el) => el === document.activeElement);
    await field.focus();
    await page.keyboard.press('Tab');
    assert.equal(await focused(), false, 'Tab left the field');
    await field.focus();
    await page.keyboard.press('Shift+Tab');
    assert.equal(await focused(), false, 'Shift+Tab left the field');
    await field.focus();
    await page.keyboard.press('F5');
    assert.equal(await focused(), true, 'a bare F5 is not taken: still recording');
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.hotkeys.toggle_mode), '');
    await page.keyboard.press('Control+Shift+M');
    await page.waitForFunction(() => window.__demo.snap.prefs.hotkeys.toggle_mode === 'Ctrl+Shift+M');
    await page.getByRole('button', { name: '清除快捷键' }).first().click();
    await page.waitForFunction(() => window.__demo.snap.prefs.hotkeys.toggle_mode === '');
  });

  await check('the two global shortcuts can never be the same combination (B33)', async () => {
    await settingsTab(page, '笔与按键');
    try {
      await page.getByRole('textbox', { name: '切换模式快捷键' }).focus();
      await page.keyboard.press('Control+Alt+M');
      await page.waitForFunction(() => window.__demo.snap.prefs.hotkeys.toggle_mode === 'Ctrl+Alt+M');
      await page.getByRole('textbox', { name: '启用暂停快捷键' }).focus();
      await page.keyboard.press('Control+Alt+M');
      await page.locator('[data-hotkey-clash]', { hasText: '已用于“切换模式”' }).waitFor({ timeout: 2000 });
      assert.equal(await page.evaluate(() => window.__demo.snap.prefs.hotkeys.arm_toggle), '', 'the duplicate was not saved');
      await page.keyboard.press('Control+Alt+N');
      await page.waitForFunction(() => window.__demo.snap.prefs.hotkeys.arm_toggle === 'Ctrl+Alt+N');
      assert.equal(await page.locator('[data-hotkey-clash]').count(), 0);
    } finally {
      await page.evaluate(() => window.__demo.emit('prefs', { ...window.__demo.snap.prefs, hotkeys: { toggle_mode: '', arm_toggle: '' } }));
      await page.evaluate(() => { window.__demo.snap.prefs = { ...window.__demo.snap.prefs, hotkeys: { toggle_mode: '', arm_toggle: '' } }; });
    }
  });

  await check('slider words follow the thumb while it is dragged (B29)', async () => {
    await settingsTab(page, '声音与胶囊');
    const range = page.getByRole('slider', { name: '保存后停留' });
    await range.scrollIntoViewIfNeeded();
    const box = await range.boundingBox();
    const row = page.locator('.setting-row', { has: range });
    await page.mouse.move(box.x + 4, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width - 4, box.y + box.height / 2, { steps: 6 });
    await row.getByText('30 秒后收起便签').waitFor({ timeout: 2000 });
    assert.equal(await page.evaluate(() => window.__demo.snap.prefs.overlay.linger_seconds), 5, 'not saved while dragging');
    await page.mouse.up();
    await page.waitForFunction(() => window.__demo.snap.prefs.overlay.linger_seconds === 30);
    // Back to 5 seconds (the next check drags from there).
    await range.focus();
    await page.keyboard.press('Home');
    for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowRight');
    await page.waitForFunction(() => window.__demo.snap.prefs.overlay.linger_seconds === 5, null, { timeout: 3000 });
    await page.evaluate(() => document.activeElement?.blur());
  });

  await check('a slider saves once when it is released, not on every step', async () => {
    await settingsTab(page, '声音与胶囊');
    const range = page.getByRole('slider', { name: '保存后停留' });
    await range.scrollIntoViewIfNeeded();
    const box = await range.boundingBox();
    const before = await called(page, 'prefs_set');
    const y = box.y + box.height / 2;
    await page.mouse.move(box.x + 3, y);
    await page.mouse.down();
    for (let i = 1; i <= 12; i++) await page.mouse.move(box.x + 3 + (box.width - 6) * i / 12, y);
    await page.mouse.up();
    await page.waitForFunction(() => window.__demo.snap.prefs.overlay.linger_seconds === 30, null, { timeout: 3000 });
    assert.equal(await called(page, 'prefs_set') - before, 1, 'one save for the whole drag');
    assert.equal(await range.inputValue(), '30');
    // Back to 5 seconds from the keyboard (a key step is a release of its own).
    await range.focus();
    await page.keyboard.press('Home');
    for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowRight');
    await page.waitForFunction(() => window.__demo.snap.prefs.overlay.linger_seconds === 5, null, { timeout: 3000 });
    await page.evaluate(() => document.activeElement?.blur());
  });

  await check('the key recording dialog keeps Ctrl+number from leaving the page; Esc ends the recording', async () => {
    await settingsTab(page, '笔与按键');
    await page.locator('#set-keys').getByRole('button', { name: '录制' }).first().click();
    const dialog = page.getByRole('dialog', { name: '录制按键' });
    await dialog.waitFor();
    await page.keyboard.press('Control+2');
    await page.waitForTimeout(400);
    assert.ok((await page.locator('.nav-item[aria-current="page"]').innerText()).includes('设置'), 'still on settings');
    assert.equal(await dialog.count(), 1);
    const before = await called(page, 'binding_cancel');
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    assert.equal(await called(page, 'binding_cancel'), before + 1);
  });

  await check('leaving settings with the key probe off sends no probe request', async () => {
    const before = await called(page, 'probe');
    await go(page, '语音');
    await go(page, '设置');
    await go(page, '语音');
    assert.equal(await called(page, 'probe'), before);
  });

  await check('a failed app detection says so with a retry and still offers 自定义快捷键', async () => {
    await page.evaluate(() => window.__demo.fail('hotkey_detect'));
    await go(page, '设置');
    await settingsTab(page, '语音');
    await page.locator('.engine-card[data-engine="hotkey"]').click();
    const failed = page.locator('[data-detect-failed]');
    await failed.waitFor({ timeout: 3000 });
    assert.equal(await page.locator('.app-tile[data-profile="custom"]').count(), 1, '自定义快捷键 is offered');
    await failed.getByRole('button', { name: '重试' }).click();
    await page.locator('.app-tile[data-profile="shandianshuo"]').waitFor({ timeout: 3000 });
    assert.equal(await failed.count(), 0);
    await page.locator('.engine-card[data-engine="openless"]').click();
  });

  await check('without a running cycle the battery page says 累计, not 本轮, with the totals (0.14: the voice page shows no usage line)', async () => {
    const usage = await page.evaluate(() => window.__demo.snap.usage);
    try {
      await page.evaluate((u) => window.__demo.emit('usage', { ...u, active: null }), usage);
      await go(page, '续航');
      await page.locator('main', { hasText: '说话（累计）' }).waitFor({ timeout: 3000 });
      assert.match(await page.locator('main').innerText(), /158\s*次完成转写/);
    } finally {
      await page.evaluate((u) => window.__demo.emit('usage', u), usage);
    }
  });

  await check('usage / device-name file warnings are shown on the battery page, and only while there are any', async () => {
    const usage = await page.evaluate(() => window.__demo.snap.usage);
    try {
      await page.evaluate((u) => window.__demo.emit('usage', { ...u, warning: '设备名称未能保存；重启后可能恢复默认名称。' }), usage);
      await go(page, '续航');
      await page.locator('main [data-usage-warning] .banner', { hasText: '设备名称未能保存' }).waitFor({ timeout: 3000 });
    } finally {
      await page.evaluate((u) => window.__demo.emit('usage', u), usage);
    }
    await page.locator('main [data-usage-warning]').waitFor({ state: 'detached', timeout: 3000 });
  });

  await check('an administrator window that drops input says so once, and refused text is kept with a copy action', async () => {
    await page.evaluate(() => window.__demo.blocked());
    await page.locator('.toast', { hasText: '该窗口以管理员权限运行，系统拦截了点声的模拟点击/输入。可在 设置 → 通用 → 兼容管理员权限窗口 开启' }).waitFor({ timeout: 3000 });
    await page.evaluate(() => window.__demo.refused());
    const toast = page.locator('.toast', { hasText: '文字没能输入' });
    await toast.waitFor({ timeout: 3000 });
    assert.ok((await toast.innerText()).includes('已复制到剪贴板，按 Ctrl+V 粘贴'));
    await toast.getByRole('button', { name: '复制' }).waitFor();
    await page.screenshot({ path: resolve(shots, 'elevated-toasts.png') });
    await go(page, '语音');
    await page.locator('main', { hasText: '没能输入到管理员窗口' }).first().waitFor({ timeout: 3000 });
    assert.ok(!(await page.locator('main').innerText()).includes('已输入到光标处'), 'refused text never reads as typed');
    await page.evaluate(() => document.querySelectorAll('.toast button[aria-label="关闭提示"]').forEach((b) => b.click()));
  });

  await check('air-mouse settings: ④ long press and ⑤ + volume come with the measured codes and can be recorded again', async () => {
    await go(page, '设置');
    await settingsTab(page, '飞鼠与演示');
    const section = page.locator('#set-airmouse');
    const text = await section.innerText();
    for (const want of ['单击 ⑤ 左键，长按 ④ 右键，按住 ⑤ + 音量键滚动', '③④ 短按始终翻页', '③ 长按 = 抓起', '④ 长按 = 右键', '6D', '按住 ⑤ + 音量 + = 上滚', '78', '79', '放映时保持原样']) assert.ok(text.includes(want), `missing ${want}`);
    await section.getByRole('button', { name: '飞鼠变成完整的鼠标：说明', exact: true }).hover();
    const tip = page.getByRole('tooltip');
    await tip.waitFor({ timeout: 3000 });
    const detail = await tip.innerText();
    for (const want of ['单击 ⑤ = 左键', '③④ 短按始终翻页', '普通权限运行时点不到管理员权限的窗口']) assert.ok(detail.includes(want), `missing ${want}`);
    for (const gone of ['松开飞鼠键后保持', '保持时间', '确认键 ①', '键码还没有实测', '键盘上的音量键也会滚动']) assert.ok(!(text + '\n' + detail).includes(gone), `still shows ${gone}`);
    await page.mouse.move(0, 0);
    await tip.waitFor({ state: 'detached', timeout: 3000 });
    const row = (slot) => section.locator(`[data-mouse-row="${slot}"]`);
    // Record ⑤ + volume + (the mock answers with 78 after one press); ⑤ may be held meanwhile.
    await row('airmouse_wheel_up').getByRole('button', { name: '录制' }).click();
    const dialog = page.getByRole('dialog', { name: '录制按键' });
    await dialog.getByText('在笔上按一下这个键').waitFor();
    assert.ok((await dialog.innerText()).includes('⑤ 本身不会被录下'));
    await dialog.waitFor({ state: 'detached', timeout: 5000 });
    await row('airmouse_wheel_up').filter({ hasText: '自定义 78' }).waitFor();
    await row('airmouse_wheel_up').getByRole('button', { name: '恢复默认' }).click();
    await row('airmouse_wheel_up').filter({ hasText: '音量 + ⑨' }).waitFor();
    // ④'s long press: record it again, clear it, and bring the default back.
    await row('right_click').getByRole('button', { name: '录制' }).click();
    await dialog.getByText('长按这个键约 1 秒再松开').waitFor();
    await dialog.waitFor({ state: 'detached', timeout: 5000 });
    await row('right_click').filter({ hasText: '自定义 6D' }).waitFor();
    await section.screenshot({ path: resolve(shots, 'settings-airmouse.png') });
    await row('right_click').getByRole('button', { name: '解除绑定' }).click();
    await row('right_click').filter({ hasText: '未绑定' }).waitFor();
    await row('right_click').getByRole('button', { name: '恢复默认' }).click();
    await row('right_click').filter({ hasText: '长按下翻页 ④' }).waitFor();
  });

  await check('key learning dialog shows captured codes and cancels', async () => {
    await go(page, '设置');
    await settingsTab(page, '笔与按键');
    await page.locator('#set-keys').getByRole('button', { name: '录制' }).first().click();
    const dialog = page.getByRole('dialog', { name: '录制按键' });
    await dialog.waitFor();
    await dialog.getByText('7B').waitFor({ timeout: 4000 });
    await dialog.getByRole('button', { name: '取消' }).click();
    await dialog.waitFor({ state: 'detached' });
  });

  await check('the key learning dialog owns the keyboard (B32): focus moves in, Tab stays inside, focus returns to 录制', async () => {
    await go(page, '设置');
    await settingsTab(page, '笔与按键');
    const learn = page.locator('#set-keys').getByRole('button', { name: '录制' }).first();
    await learn.focus();
    await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog', { name: '录制按键' });
    await dialog.waitFor();
    await page.waitForFunction(() => document.querySelector('[role="dialog"][aria-label="录制按键"]')?.contains(document.activeElement), null, { timeout: 2000 });
    for (let i = 0; i < 6; i++) await page.keyboard.press(i % 3 === 2 ? 'Shift+Tab' : 'Tab');
    assert.ok(await page.evaluate(() => document.querySelector('[role="dialog"][aria-label="录制按键"]').contains(document.activeElement)), 'focus left the dialog');
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    await page.waitForFunction(() => document.activeElement?.textContent === '录制', null, { timeout: 2000 });
  });

  await check('a cleared default key (长按 ⑦) can be restored from the keys card', async () => {
    await go(page, '设置');
    await settingsTab(page, '笔与按键');
    const row = page.locator('#set-keys .binding-row').filter({ hasText: '切换模式' });
    await row.getByRole('button', { name: '解除绑定' }).click();
    await row.filter({ hasText: '未绑定' }).waitFor();
    await row.getByRole('button', { name: '恢复默认' }).click();
    await row.filter({ hasText: '长按翻译键 ⑦' }).waitFor();
    assert.equal(await row.getByRole('button', { name: '恢复默认' }).count(), 0, 'a default binding offers no restore');
  });

  await check('a Hanvon PV60 is told to press its voice key, never ⑥ or ⑦', async () => {
    await go(page, '语音');
    const before = await page.evaluate(() => ({ devices: window.__demo.snap.devices, selected: window.__demo.snap.selected, phase: window.__demo.snap.state.phase }));
    const flat = () => page.evaluate(() => document.querySelector('main').textContent.replace(/\s/g, ''));
    try {
      // Only the PV60 receiver plugged in (B25: the pen plugged in is the one named, not a preference).
      await page.evaluate(() => {
        window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => ({ ...d, present: d.id === 'pv60' })), selected: 'pv60' });
        window.__demo.state('disconnected', '');
      });
      await page.waitForFunction(() => document.querySelector('main').textContent.replace(/\s/g, '').includes('按笔上的语音键开始说话'), null, { timeout: 3000 });
      assert.ok(!(await flat()).includes('⑥开始说话'));
      // Ready: the footer names the voice key, and no ⑦ hint is offered (PV60 has no ⑦ bound).
      await page.evaluate(() => window.__demo.state('idle', ''));
      await page.waitForFunction(() => document.querySelector('main').textContent.replace(/\s/g, '').includes('按笔上的语音键说话'), null, { timeout: 3000 });
      const text = await flat();
      assert.ok(!text.includes('循环切换') && !text.includes('闪念笔记') && !text.includes('按⑥'), text);
      // An older preference for BS-OH085 with only the PV60 plugged in: still only the PV60's keys (no ⑥, no ⑦).
      await page.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => ({ ...d, present: d.id === 'pv60' })), selected: 'baseus' }));
      await page.waitForTimeout(300);
      await page.waitForFunction(() => document.querySelector('main').textContent.replace(/\s/g, '').includes('按笔上的语音键说话'), null, { timeout: 3000 });
      const legacy = await flat();
      assert.ok(!legacy.includes('循环切换') && !legacy.includes('闪念笔记') && !legacy.includes('按⑥') && !legacy.includes('⑦切换模式'), legacy);
    } finally {
      await page.evaluate((b) => { window.__demo.emit('devices', { devices: b.devices, selected: b.selected }); window.__demo.state(b.phase, ''); }, before);
    }
    await page.waitForFunction(() => !document.querySelector('main').textContent.includes('语音键'), null, { timeout: 3000 });
  });

  await check('an older single-model choice: both pens still record, 改为自动 is offered, the PV60 battery is an estimate', async () => {
    const before = await page.evaluate(() => ({ devices: window.__demo.snap.devices, selected: window.__demo.snap.selected, preference: window.__demo.snap.preference }));
    try {
      await page.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices, selected: 'pv60', preference: 'pv60' }));
      await go(page, '设备');
      const auto = page.locator('[data-device-auto="false"]');
      await auto.waitFor({ timeout: 3000 });
      const description = await auto.locator('.setting-desc').innerText();
      assert.ok(description.includes('还保留着旧版的首选型号「PV60」') && description.includes('两支笔照样待命'), description);
      assert.ok(!(await page.locator('main').innerText()).includes('此时不录音'));
      assert.equal(await page.locator('.model-row[data-model]').count(), 2);
      await page.getByRole('button', { name: '改为自动' }).waitFor({ timeout: 3000 });
      await go(page, '续航');
      await page.locator('[data-pv60-battery]', { hasText: '估算' }).waitFor({ timeout: 3000 });
      assert.ok(!(await page.locator('main').innerText()).includes('按任意键即可刷新'));
    } finally {
      await page.evaluate((b) => window.__demo.emit('devices', b), before);
    }
  });

  await check('sounds and capsule: three mode cues to preview, and the position grid uses defined tokens', async () => {
    await go(page, '设置');
    await settingsTab(page, '声音与胶囊');
    const section = page.locator('#set-feedback');
    assert.ok((await section.innerText()).includes('三种模式音色不同'));
    await section.getByRole('button', { name: '切到演示' }).waitFor();
    const grid = await page.evaluate(() => {
      const group = document.querySelector('[aria-label="胶囊预设位置"]');
      const off = [...group.querySelectorAll('button')].find((b) => b.getAttribute('aria-pressed') === 'false');
      const probe = Object.assign(document.createElement('span'), { className: 'faint' });
      group.parentElement.append(probe);
      const out = { background: getComputedStyle(group).backgroundColor, inactive: getComputedStyle(off).color, faint: getComputedStyle(probe).color };
      probe.remove();
      return out;
    });
    assert.notEqual(grid.background, 'rgba(0, 0, 0, 0)', 'the grid has its well background');
    assert.equal(grid.inactive, grid.faint, 'unselected positions are faint');
  });

  await check('every visible button has hover/press feedback (pointer + transition)', async () => {
    const bad = [];
    for (const [label] of PAGES) {
      await go(page, label);
      for (const group of label === '设置' ? SETTINGS_TABS.map(([group]) => group) : [null]) {
        if (group) await settingsTab(page, group);
        bad.push(...await page.evaluate((l) => [...document.querySelectorAll('button')].filter((b) => {
          const r = b.getBoundingClientRect();
          if (!r.width || !r.height || b.disabled || b.closest('[aria-hidden="true"]')) return false;
          const s = getComputedStyle(b);
          const moving = s.transitionDuration.split(',').some((d) => parseFloat(d) > 0);
          return s.cursor !== 'pointer' || !moving;
        }).map((b) => `${l}: ${(b.getAttribute('aria-label') || b.textContent || b.className).trim().slice(0, 24)}`), group ? `${label} / ${group}` : label));
      }
    }
    assert.deepEqual(bad, []);
  });

  await check('narrow window has no horizontal overflow', async () => {
    await page.setViewportSize({ width: 880, height: 620 });
    for (const [label] of PAGES) {
      await go(page, label);
      for (const group of label === '设置' ? SETTINGS_TABS.map(([group]) => group) : [null]) {
        if (group) await settingsTab(page, group);
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth || document.querySelector('main').scrollWidth > document.querySelector('main').clientWidth + 1
          || document.querySelector('.titlebar').getBoundingClientRect().right > innerWidth + 1);
        assert.equal(overflow, false, group ? `${label} / ${group}` : label);
      }
    }
    await page.screenshot({ path: resolve(shots, 'narrow-settings.png') });
  });
  // Sample figures are short ("2 天"); a pen in real use showed "1991 小时…" at the default size
  // (2026-12-25). DotVoice's own words are never cut off, unless a tooltip gives them in full (the
  // engine's name at the foot of the sidebar). A name the user typed may be.
  await check('with real, long figures none of DotVoice\'s own words is cut off: every page, engine and wizard step, three window sizes', async () => {
    const cut = [];
    const real = await browser.newPage({ viewport: { width: 1120, height: 760 }, reducedMotion: 'reduce' });
    const scan = async (where, root = '#root') => {
      await real.waitForTimeout(150);
      cut.push(...(await real.evaluate((root) => [...document.querySelectorAll(`${root} *`)].filter((el) => {
        const s = getComputedStyle(el);
        return el.getClientRects().length && s.visibility !== 'hidden' && s.overflowX === 'hidden' && s.whiteSpace === 'nowrap'
          && el.scrollWidth > el.clientWidth + 1 && el.innerText?.trim() && !el.closest('[title]')?.title.includes(el.innerText.trim());
      }).map((el) => `${el.innerText.replace(/\s+/g, ' ').slice(0, 40)} (${el.scrollWidth} in ${el.clientWidth})`), root)).map((text) => `${where}: ${text}`));
    };
    const figures = (hours, sessions, running) => real.evaluate(([hours, sessions, running]) => {
      const { snap, emit } = window.__demo, now = Date.now() / 1000, t = hours * 3600;
      const active = { ...(snap.usage.active ?? {}), started: now - t, ended: 0, complete: false, sessions, audio_seconds: t, speech_seconds: t };
      emit('usage', { ...snap.usage, now, active: running ? active : null, totals: { ...snap.usage.totals, sessions, audio_seconds: t, speech_seconds: t },
        cycles: [0, 1, 2].map((i) => ({ started: now - 86400 * (300 - i * 90), ended: now - 86400 * (217 - i * 90), complete: true, sessions: 1399, endpoint: '10_percent' })) });
    }, [hours, sessions, running]);
    try {
      await real.goto(base);
      await real.waitForFunction(() => window.__demo);
      // Every pen key recorded again: the longest wording of the rows.
      await real.evaluate(() => {
        const { snap, emit } = window.__demo, own = snap.bindings.devices.baseus;
        for (const slot of Object.keys(own)) own[slot] = { ...own[slot], label: '自定义 ' + own[slot].fire.join('/').toUpperCase(), default: false };
        emit('bindings', snap.bindings);
      });
      for (const [width, height] of [[880, 620], [1120, 760], [1700, 1000]]) {
        await real.setViewportSize({ width, height });
        await figures(1991.5, 1399, true);
        for (const [label] of PAGES) {
          await go(real, label);
          for (const group of label === '设置' ? SETTINGS_TABS.map(([group]) => group) : [null]) {
            if (group) await settingsTab(real, group);
            await scan(`${width} ${group ? `${label} / ${group}` : label}`);
          }
        }
        for (const [kind, names] of [['volc', ['豆包语音']], ['dashscope', ['阿里云百炼']], ['openless', ['OpenLess']],
          ['hotkey', ['微信语音（免手持）', 'Windows 语音输入', '自定义快捷键', '闪电说']]]) {
          for (const name of names) {
            await real.evaluate(([kind, name]) => {
              const { snap, emit } = window.__demo;
              snap.engine = { kind, label: name, external: kind === 'hotkey' };
              emit('prefs', { ...snap.prefs, engine: { ...snap.prefs.engine, kind } });
              emit('engine', snap.engine);
            }, [kind, name]);
            await go(real, '语音');
            await scan(`${width} 语音 (${name})`);
          }
          await go(real, '设置');
          await settingsTab(real, '语音');
          await scan(`${width} 设置 / 语音 (${kind})`);
        }
      }
      // The three figures of 本轮使用记录, over the widths at which their tiles change.
      await go(real, '续航');
      for (const [hours, sessions, running] of [[62.4, 999, true], [99.98, 9999, true], [1991.5, 13990, true], [357.4, 13990, false]]) {
        await figures(hours, sessions, running);
        for (let width = 880; width <= 1400; width += 20) {
          await real.setViewportSize({ width, height: 760 });
          await real.waitForTimeout(20);
          cut.push(...await real.evaluate(([width, hours]) => [...document.querySelectorAll('main .stat-label')].flatMap((label) => [
            ...[...label.parentElement.children].filter((e) => e.scrollWidth > e.clientWidth).map((e) => `${width} 续航 ${hours} h: ${e.innerText.replace(/\s+/g, ' ')} (${e.scrollWidth} in ${e.clientWidth})`),
            ...(label.getBoundingClientRect().height > 24 ? [`${width} 续航: "${label.innerText}" takes two lines`] : []),
          ]), [width, hours]));
        }
      }
      // The setup wizard's four steps.
      for (const [width, height] of [[880, 620], [1120, 760]]) {
        await real.setViewportSize({ width, height });
        await real.goto(base + '/?wizard=1');
        const dialog = real.getByRole('dialog', { name: '配置向导' });
        await dialog.waitFor();
        for (let step = 1; step <= 4; step++) {
          if (step === 2) await real.locator('.choice[data-choice="hotkey"]').first().waitFor();
          await real.waitForTimeout(400);
          await scan(`${width} wizard step ${step}`, '.wizard');
          if (step === 2) await dialog.getByRole('button', { name: '跳过这一步' }).click();
          else if (step < 4) await dialog.getByRole('button', { name: /下一步/ }).click();
        }
      }
    } finally {
      await real.close();
    }
    assert.deepEqual([...new Set(cut)], []);
  });
  await check('a PV60 whose receiver handshake keeps failing never reads 待命 (B22): amber with an icon, and its chips stay inside the card at 880 px (B30)', async () => {
    const before = await page.evaluate(() => ({ devices: window.__demo.snap.devices, selected: window.__demo.snap.selected, instances: window.__demo.snap.instances }));
    try {
      await page.evaluate(() => {
        const d = window.__demo;
        d.state('idle', '');
        d.setInstances([...d.snap.instances, { id: 'pv60:c85418a1', model: 'pv60', label: 'PV60', present: true, battery: { percent: 94, reported_at: Date.now() / 1000 - 60, estimate: true }, last_used: null, active: false }]);
        d.emit('devices', { devices: d.snap.devices.map((x) => x.id === 'pv60' ? { ...x, present: true, standby: { state: 'retrying', ready: false, message: 'PV60 接收器无法打开（可能被其他程序占用）' } } : x), selected: 'baseus', preference: 'auto' });
      });
      await go(page, '设备');
      const pen = page.locator('[data-instance="pv60:c85418a1"] .state-chip');
      await pen.waitFor({ timeout: 3000 });
      assert.equal(await pen.getAttribute('data-state'), 'attention');
      assert.ok(!(await pen.innerText()).includes('待命'), await pen.innerText());
      assert.equal(await pen.locator('.state-attention').count(), 1, 'amber comes with its icon');
      // The PV60's battery is an estimate on its card: 约.
      assert.ok((await page.locator('[data-instance="pv60:c85418a1"]').innerText()).includes('约 94%'));
      const card = page.locator('.model-row[data-model="pv60"]');
      await card.locator('[data-standby="pv60"][data-state="attention"]').waitFor({ timeout: 3000 });
      await card.locator('[data-pv60-problem]', { hasText: 'PV60 接收器无法打开' }).waitFor({ timeout: 3000 });
      const inside = await card.evaluate((el) => {
        const box = el.closest('.glass').getBoundingClientRect();
        const chips = [...el.querySelectorAll('.chip')];
        return chips.length > 0 && chips.every((chip) => {
          const rect = chip.getBoundingClientRect();
          return rect.left >= box.left + 1 && rect.right <= box.right - 1;
        });
      });
      assert.ok(inside, 'a chip runs past the card');
      await card.screenshot({ path: resolve(shots, 'devices-pv60-retrying-880.png') });
    } finally {
      await page.evaluate((b) => { window.__demo.setInstances(b.instances); window.__demo.emit('devices', b); }, before);
    }
  });
  await page.close();

  // Settings → 语音引擎, each engine's form (tall window so the whole section is in one shot).
  for (const scheme of ['light', 'dark']) {
    const tall = await browser.newPage({ viewport: { width: 1200, height: 1500 }, colorScheme: scheme, reducedMotion: 'reduce' });
    await tall.goto(base + '/');
    await tall.getByRole('button', { name: '启用语音' }).waitFor();
    await go(tall, '设置');
    await check(`${scheme}: engine section screenshots`, async () => {
      await settingsTab(tall, '语音');
      for (const kind of ['volc', 'dashscope', 'openless', 'hotkey']) {
        await tall.locator(`.engine-card[data-engine="${kind}"]`).click();
        await tall.waitForTimeout(500);
        if (kind === 'dashscope') await tall.locator('[role="group"][aria-label="润色方式"]').getByRole('button', { name: '轻度润色' }).click();
        if (kind === 'hotkey') await tall.locator('.app-tile').first().waitFor();
        await tall.evaluate(() => { const main = document.getElementById('main'); main.scrollTop = document.getElementById('set-engine').offsetTop - 60; });
        await tall.waitForTimeout(250);
        await tall.screenshot({ path: resolve(shots, `settings-engine-${kind}-${scheme}.png`) });
      }
    });
    await tall.close();
  }

  // First-run setup wizard (a fresh install: ?wizard=1 leaves prefs.setup.done false).
  for (const scheme of ['light', 'dark']) {
    const wiz = await browser.newPage({ viewport: { width: 1200, height: 800 }, colorScheme: scheme, reducedMotion: 'reduce' });
    const errors = [];
    wiz.on('pageerror', (e) => errors.push(e.message));
    wiz.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
    await wiz.goto(base + '/?wizard=1');
    const dialog = wiz.getByRole('dialog', { name: '配置向导' });
    await check(`${scheme}: a fresh install opens the wizard with four step dots`, async () => {
      await dialog.waitFor({ timeout: 5000 });
      assert.equal(await wiz.locator('.wizard .step').count(), 4);
      assert.equal(await wiz.locator('.wizard .step[data-state="current"]').innerText(), '设备');
      assert.equal(await dialog.getByRole('button', { name: '稍后再说' }).getAttribute('title'), '关闭向导；下次启动点声时还会出现');
    });
    await check(`${scheme}: step 1 设备 — receiver, a live microphone level and the ⑥ key test tick`, async () => {
      await wiz.locator('.check-row', { hasText: '接收器' }).locator('.check-ico[data-ok="true"]').waitFor();
      assert.match(await wiz.locator('.check-row', { hasText: '接收器' }).innerText(), /BS-OH085 · 2 支笔在线/);
      await wiz.waitForFunction(() => {
        const bar = document.querySelector('.meter > i');
        return bar && new DOMMatrix(getComputedStyle(bar).transform).a > 0.15;
      }, null, { timeout: 5000 });
      await wiz.locator('.check-row', { hasText: '麦克风' }).locator('.check-ico[data-ok="true"]').waitFor({ timeout: 5000 });
      assert.equal(await wiz.locator('.check-row', { hasText: '录音键' }).locator('.check-ico[data-ok="true"]').count(), 0);
      await wiz.evaluate(() => window.__demo.key('start'));
      await wiz.locator('.check-row', { hasText: '录音键' }).locator('.check-ico[data-ok="true"]').waitFor();
      await wiz.waitForTimeout(350);
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-1-device-${scheme}.png`) });
    });
    if (scheme === 'light') {
      await check(`${scheme}: hidden or in the background, the wizard hands back test mode and the microphone`, async () => {
        await wiz.waitForFunction(() => window.__demo.leases().testing && window.__demo.leases().meter);
        await wiz.evaluate(() => { document.hasFocus = () => false; window.dispatchEvent(new Event('blur')); });
        await wiz.waitForFunction(() => !window.__demo.leases().testing && !window.__demo.leases().meter, null, { timeout: 2000 });
        await wiz.evaluate(() => { delete document.hasFocus; window.dispatchEvent(new Event('focus')); });
        await wiz.waitForFunction(() => window.__demo.leases().testing && window.__demo.leases().meter, null, { timeout: 2000 });
      });
    }
    await check(`${scheme}: step 2 语音引擎 — Doubao recommended with inline key and test; alternatives listed`, async () => {
      await dialog.getByRole('button', { name: /下一步/ }).click();
      await wiz.locator('.wizard .step[data-state="current"]', { hasText: '语音引擎' }).waitFor();
      const volc = wiz.locator('.choice[data-choice="volc"]');
      assert.equal(await volc.getAttribute('data-on'), 'true', 'Doubao preselected');
      await wiz.locator('.choice[data-choice="hotkey"]').first().waitFor(); // detected apps arrive a moment later
      const text = await wiz.locator('.wizard').innerText();
      for (const want of ['推荐', '阿里云百炼', 'OpenLess', '闪电说', '跳过这一步']) assert.ok(text.includes(want), `missing ${want}`);
      const use = dialog.getByRole('button', { name: /使用豆包语音/ });
      assert.equal(await use.isDisabled(), true);
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-2-engine-${scheme}.png`) });
      await wiz.getByLabel('豆包 API Key').fill('vk-wizard-0123456789abcd');
      await volc.getByRole('button', { name: '保存' }).click();
      await volc.locator('.secret-mask', { hasText: 'abcd' }).waitFor();
      assert.ok(!(await wiz.content()).includes('vk-wizard-0123456789abcd'), 'only the masked key stays on the page');
      await volc.locator('[data-test="volc"] .btn').click();
      await volc.locator('.test-result[data-tone="ok"]').waitFor({ timeout: 4000 });
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-2-engine-ready-${scheme}.png`) });
      await use.click();
      await wiz.locator('.wizard .step[data-state="current"]', { hasText: '试一句' }).waitFor();
      assert.equal(await wiz.evaluate(() => window.__demo.snap.prefs.engine.kind), 'volc');
    });
    await check(`${scheme}: step 3 试一句 — the test result shows in the wizard only`, async () => {
      await wiz.locator('.try-stage', { hasText: '语音输入已暂停' }).waitFor();
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-3-paused-${scheme}.png`) });
      await dialog.getByRole('button', { name: '启用语音' }).click();
      await wiz.locator('.try-stage', { hasText: '按住 ⑥ 说一句话' }).waitFor();
      await wiz.evaluate(() => window.__demo.speak('今天下午三点在三楼会议室开会。'));
      await wiz.locator('.try-stage', { hasText: '正在听' }).waitFor({ timeout: 4000 });
      await wiz.waitForTimeout(600);
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-3-listening-${scheme}.png`) });
      await wiz.locator('[data-wizard-result]', { hasText: '三楼会议室' }).waitFor({ timeout: 6000 });
      assert.match(await wiz.locator('[data-wizard-result]').innerText(), /豆包语音识别成功/);
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-3-result-${scheme}.png`) });
    });
    await check(`${scheme}: step 4 完成 — the key cheat sheet, then 开始使用 closes it for good`, async () => {
      await dialog.getByRole('button', { name: /下一步/ }).click();
      await wiz.locator('[data-cheat]').waitFor();
      const text = await wiz.locator('[data-cheat]').innerText();
      for (const want of ['⑥', '⑦', '⑤', '③', '④', '演示模式', '右键', '闪念笔记']) assert.ok(text.includes(want), `missing ${want}`);
      await wiz.waitForTimeout(500);
      await wiz.waitForTimeout(500); // let the step's blur-in finish
      await wiz.screenshot({ path: resolve(shots, `wizard-4-done-${scheme}.png`) });
      await dialog.getByRole('button', { name: '开始使用' }).click();
      await dialog.waitFor({ state: 'detached' });
      assert.equal(await wiz.evaluate(() => window.__demo.snap.prefs.setup.done), true);
      assert.ok(!(await wiz.locator('main').innerText()).includes('三楼会议室'), 'the test sentence never reached the voice page');
    });
    await check(`${scheme}: the wizard can be run again from settings, and every button there has feedback`, async () => {
      await go(wiz, '设置');
      await settingsTab(wiz, '语音');
      await wiz.getByRole('button', { name: '重新运行配置向导' }).click();
      await dialog.waitFor();
      const bad = await wiz.evaluate(() => [...document.querySelectorAll('.wizard button')].filter((b) => {
        const r = b.getBoundingClientRect();
        if (!r.width || !r.height || b.disabled) return false;
        const s = getComputedStyle(b);
        return s.cursor !== 'pointer' || !s.transitionDuration.split(',').some((d) => parseFloat(d) > 0);
      }).map((b) => (b.getAttribute('aria-label') || b.textContent || '').trim().slice(0, 20)));
      assert.deepEqual(bad, []);
      // Setup is done: closing it now never promises a return at the next launch.
      assert.equal(await dialog.getByRole('button', { name: '稍后再说' }).getAttribute('title'), '关闭向导');
      await dialog.getByRole('button', { name: '稍后再说' }).click();
      await dialog.waitFor({ state: 'detached' });
      assert.deepEqual(errors, []);
    });
    if (scheme === 'light') {
      await check(`${scheme}: Tab stays inside the wizard and Esc never throws away a pasted key without asking`, async () => {
        await wiz.getByRole('button', { name: '重新运行配置向导' }).click();
        await dialog.waitFor();
        for (let i = 0; i < 24; i++) await wiz.keyboard.press(i % 5 === 4 ? 'Shift+Tab' : 'Tab');
        assert.ok(await wiz.evaluate(() => document.querySelector('.wizard').contains(document.activeElement)), 'focus left the dialog');
        await dialog.getByRole('button', { name: /下一步/ }).click();
        const volc = wiz.locator('.choice[data-choice="volc"]');
        await volc.getByRole('button', { name: '更换' }).click();
        await dialog.getByLabel('豆包 API Key').fill('vk-unsaved-0123456789');
        await dialog.locator('.wizard-head h2').click();   // focus out of the field
        await wiz.keyboard.press('Escape');
        await dialog.locator('.wizard-confirm').waitFor();
        assert.equal(await dialog.getByLabel('豆包 API Key').inputValue(), 'vk-unsaved-0123456789', 'the pasted key is still there');
        await wiz.waitForTimeout(400);
        await wiz.screenshot({ path: resolve(shots, `wizard-unsaved-key-${scheme}.png`) });
        await dialog.getByRole('button', { name: '继续填写' }).click();
        await dialog.locator('.wizard-confirm').waitFor({ state: 'detached' });
        await dialog.getByRole('button', { name: '稍后再说' }).click();
        await dialog.getByRole('button', { name: '丢弃并关闭' }).click();
        await dialog.waitFor({ state: 'detached' });
        assert.deepEqual(errors, []);
      });

      await check(`${scheme}: another engine card or step with a pasted, unsaved key asks before throwing it away`, async () => {
        await wiz.getByRole('button', { name: '重新运行配置向导' }).click();
        await dialog.waitFor();
        await dialog.getByRole('button', { name: /下一步/ }).click();
        const volc = wiz.locator('.choice[data-choice="volc"]');
        await volc.getByRole('button', { name: '更换' }).click();
        await dialog.getByLabel('豆包 API Key').fill('vk-unsaved-0123456789');
        await wiz.locator('.choice[data-choice="dashscope"] .choice-head').click();
        await dialog.locator('.wizard-confirm', { hasText: '继续会丢弃它' }).waitFor();
        assert.equal(await volc.getAttribute('data-on'), 'true', 'still on 豆包');
        await dialog.getByRole('button', { name: '继续填写' }).click();
        assert.equal(await dialog.getByLabel('豆包 API Key').inputValue(), 'vk-unsaved-0123456789', 'the pasted key is still there');
        await dialog.getByRole('button', { name: '上一步' }).click();
        await dialog.locator('.wizard-confirm', { hasText: '继续会丢弃它' }).waitFor();
        await dialog.getByRole('button', { name: '丢弃并继续' }).click();
        await wiz.locator('.wizard .step[data-state="current"]', { hasText: '设备' }).waitFor();
        await dialog.locator('.secret').waitFor({ state: 'detached' });  // the engine step has faded out
        await dialog.getByRole('button', { name: '稍后再说' }).click();
        await dialog.waitFor({ state: 'detached' });
        assert.deepEqual(errors, []);
      });
    }
    await wiz.close();
  }
  const narrowWizard = await browser.newPage({ viewport: { width: 880, height: 620 }, reducedMotion: 'reduce' });
  await narrowWizard.goto(base + '/?wizard=1');
  await check('narrow window: the wizard fits without horizontal overflow', async () => {
    await narrowWizard.getByRole('dialog', { name: '配置向导' }).waitFor();
    for (let i = 0; i < 4; i++) {
      const overflow = await narrowWizard.evaluate(() => {
        const box = document.querySelector('.wizard').getBoundingClientRect();
        const body = document.querySelector('.wizard-body');
        return box.right > innerWidth + 1 || box.bottom > innerHeight + 1 || body.scrollWidth > body.clientWidth + 1;
      });
      assert.equal(overflow, false, `step ${i + 1}`);
      if (i === 1) await narrowWizard.screenshot({ path: resolve(shots, 'wizard-2-engine-880.png') });
      if (i === 1) await narrowWizard.getByRole('button', { name: '跳过这一步' }).click();
      else if (i < 3) await narrowWizard.getByRole('dialog').getByRole('button', { name: /下一步/ }).click();
      await narrowWizard.waitForTimeout(400);
    }
  });
  await narrowWizard.close();

  const pvWizard = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await pvWizard.goto(base + '/?wizard=1');
  await check('a PV60 wizard says 语音键 in 试一句 and ends on its own keys (no ⑤ ⑥ ⑦ ⑧)', async () => {
    const dialog = pvWizard.getByRole('dialog', { name: '配置向导' });
    await dialog.waitFor({ timeout: 5000 });
    // Only the PV60 receiver plugged in, while an older saved preference still says BS-OH085 (B25: the
    // pen plugged in is the one described, every pen stands by whatever the preference).
    await pvWizard.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => ({ ...d, present: d.id === 'pv60' })),
      selected: 'baseus', preference: 'baseus', mode: 'toggle' }));
    await dialog.locator('.check-row', { hasText: '按一下笔上的 语音键 试试' }).waitFor({ timeout: 3000 });
    assert.ok((await dialog.locator('.check-row', { hasText: '接收器' }).innerText()).includes('PV60'), 'the PV60 receiver is the one found');
    await dialog.getByRole('button', { name: /下一步/ }).click();
    await dialog.getByRole('button', { name: '跳过这一步' }).click();
    await pvWizard.locator('.try-stage', { hasText: '语音键' }).waitFor({ timeout: 3000 });
    const tryText = await pvWizard.locator('.wizard-body').innerText();
    assert.ok(!tryText.includes('⑥'));
    assert.ok(tryText.includes('按一下 语音键') && !tryText.includes('按住'), '单击切换 is pressed, not held: ' + tryText);
    await dialog.getByRole('button', { name: /下一步/ }).click();
    const text = await pvWizard.locator('[data-cheat]').innerText();
    assert.ok(text.includes('语音键') && !/[⑤⑥⑦⑧]/.test(text), text);
  });
  await pvWizard.close();

  const bothWizard = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await bothWizard.goto(base + '/?wizard=1');
  await check('both receivers plugged in: the wizard names both keys, says 开麦中… while a PV60 microphone opens, and lists both pens\' keys (B25)', async () => {
    const dialog = bothWizard.getByRole('dialog', { name: '配置向导' });
    await dialog.waitFor({ timeout: 5000 });
    // The user's own setup: both receivers, preference auto, so the core describes BS-OH085.
    await bothWizard.evaluate(() => window.__demo.emit('devices', { devices: window.__demo.snap.devices.map((d) => ({ ...d, present: true })),
      selected: 'baseus', preference: 'auto', mode: 'toggle' }));
    await dialog.locator('.check-row', { hasText: '按一下笔上的 ⑥ 或语音键 试试' }).waitFor({ timeout: 3000 });
    await dialog.getByRole('button', { name: /下一步/ }).click();
    await dialog.getByRole('button', { name: '跳过这一步' }).click();
    const stage = bothWizard.locator('.try-stage');
    await stage.filter({ hasText: '启用后按 ⑥ 或语音键 说一句话' }).waitFor({ timeout: 3000 });
    // A PV60 press: not "正在听" before its microphone is live (words said now would be lost).
    await bothWizard.evaluate(() => window.__demo.pv60('input', { slow: true, hold: 'slow' }));
    await bothWizard.locator('.try-stage[data-mic="warming"]', { hasText: '开麦中…' }).waitFor({ timeout: 3000 });
    await without(bothWizard, '.try-stage', /正在听/);
    await bothWizard.locator('.try-stage[data-mic="slow"]', { hasText: '麦克风还在打开' }).waitFor({ timeout: 3000 });
    await bothWizard.evaluate(() => { const d = window.__demo; d.snap.state = { ...d.snap.state, tail: true }; d.emit('state', d.snap.state); });
    await bothWizard.locator('.try-stage[data-mic="unheard"]', { hasText: '正在收尾…' }).waitFor({ timeout: 3000 });
    await without(bothWizard, '.try-stage', /再按一次语音键|麦克风还在打开/);  // no "press again" after the stop
    await bothWizard.evaluate(() => window.__demo.state('idle', ''));
    // Live: the PV60's own wording, though BS-OH085 is the model the pages describe.
    await bothWizard.evaluate(() => window.__demo.pv60('input', { hold: 'live' }));
    await stage.filter({ hasText: '说完再按一下 语音键。' }).waitFor({ timeout: 3000 });
    await without(bothWizard, '.try-stage', /⑥|松开/);
    await bothWizard.evaluate(() => window.__demo.state('idle', ''));
    await dialog.getByRole('button', { name: /下一步/ }).click();
    const text = await bothWizard.locator('[data-cheat]').innerText();
    for (const want of ['⑥', '语音键', '说话 · PV60', '⑦', '自定义 · PV60']) assert.ok(text.includes(want), `missing ${want}: ${text}`);
  });
  await bothWizard.close();

  const standard = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await standard.goto(base + '/?admin=0');
  await standard.getByRole('button', { name: '启用语音' }).waitFor();
  await check('a standard Windows account cannot turn 兼容管理员权限窗口 on, and is told why', async () => {
    await go(standard, '设置');
    await settingsTab(standard, '通用');
    const toggle = standard.getByRole('switch', { name: '兼容管理员权限窗口' });
    await standard.locator('#set-general [data-elevation-note]', { hasText: '当前 Windows 账户不是管理员，无法开启。' }).waitFor({ timeout: 3000 });
    assert.equal(await toggle.isDisabled(), true);
    assert.equal(await toggle.isChecked(), false);
  });
  await standard.close();

  const broken = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await broken.goto(base + '/?prefs=broken');
  await broken.getByRole('button', { name: '启用语音' }).waitFor();
  await check('unreadable settings are said in settings, not silently replaced by defaults', async () => {
    await go(broken, '设置');
    await broken.locator('[data-settings-warnings] .banner', { hasText: 'prefs.json 已损坏' }).waitFor({ timeout: 3000 });
    await broken.screenshot({ path: resolve(shots, 'settings-prefs-warning.png') });
  });
  await broken.close();

  const reconnecting = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await reconnecting.goto(base + '/');
  await reconnecting.waitForFunction(() => !!window.__demo?.snap);
  const reconnectSnapshot = await reconnecting.evaluate(() => ({ ...window.__demo.snap,
    state: { phase: 'recording', message: '', armed: true }, destination: 'input',
    live_text: '重新连接后仍在录音', live_source: 'cloud', result: null }));
  await reconnecting.addInitScript((snapshot) => {
    const qa = window.__qaConnection = { up: false, calls: [], subscriptions: 0, shell: [] };
    // Accelerate only the retry delay; no native core, microphone or device is involved.
    const timeout = window.setTimeout.bind(window);
    window.setTimeout = (fn, ms, ...args) => timeout(fn, ms === 1000 ? 5 : ms, ...args);
    window.__DOTVOICE_MOCK__ = {
      on() { qa.subscriptions++; return () => {}; },
      async call(method) {
        qa.calls.push(method);
        if (method === 'snapshot') {
          if (!qa.up) throw new Error('点声核心响应超时（预览）');
          return snapshot;
        }
        if (method === 'notes') return { items: [], tags: [], warning: '' };
        return { ok: true };
      },
      async shell(name) {
        qa.shell.push(name);
        if (name === 'core_ready') return null;
        if (name === 'core_status') return { running: true, ready: false, down: null };
      },
    };
  }, reconnectSnapshot);
  await reconnecting.goto(base + '/');
  await check('exhausted startup retries offer reconnect, which restores a live recording without restarting it', async () => {
    const retry = reconnecting.getByRole('button', { name: '重新连接', exact: true });
    await retry.waitFor({ timeout: 8000 });
    assert.equal(await reconnecting.getByText('正在连接点声核心…', { exact: true }).count(), 0);
    // The accelerated retry loop finishes before the original retry toast expires.
    await reconnecting.evaluate(() => document.querySelectorAll('.toast button[aria-label="关闭提示"]').forEach(button => button.click()));
    await reconnecting.locator('.toast').waitFor({ state: 'detached' });
    await reconnecting.screenshot({ path: resolve(shots, 'startup-connection-exhausted.png') });
    await reconnecting.evaluate(() => { window.__qaConnection.up = true; });
    await retry.click();
    await reconnecting.locator('.stage[data-listening="true"]').waitFor();
    await reconnecting.getByText('重新连接后仍在录音', { exact: false }).first().waitFor();
    const qa = await reconnecting.evaluate(() => window.__qaConnection);
    assert.equal(qa.subscriptions, 1, 'reuses the registered listener');
    assert.equal(qa.calls.filter(method => method === 'snapshot').length, 61);
    assert.equal(qa.shell.includes('core_restart'), false, 'a live recording is not restarted');
    await reconnecting.locator('.banner[role="alert"]').waitFor({ state: 'detached' });
    await reconnecting.screenshot({ path: resolve(shots, 'startup-connection-restored.png') });
  });
  await reconnecting.close();

  const empty = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  await empty.goto(base + '/?devices=none');
  await empty.getByRole('button', { name: '启用语音' }).waitFor();
  await check('no receiver: sidebar has no devices, Tidepool is 未连接 and the devices page explains how to add pens', async () => {
    assert.equal(await empty.locator('.dock [data-dock-row]').count(), 0);
    await empty.locator('.dock-empty', { hasText: '插入接收器后显示' }).waitFor();
    await go(empty, '设备');
    assert.equal(await empty.locator('.pen-card[data-instance]').count(), 0);
    await empty.getByText('插入接收器后，每支笔会单独出现在这里').waitFor();
    const tidepool = empty.locator('article').filter({ has: empty.getByRole('heading', { name: 'Tidepool OS', exact: true }) });
    const link = tidepool.locator('.tp-metrics > div').filter({ has: empty.locator('dt', { hasText: '设备链路' }) });
    assert.equal(await link.locator('dd').innerText(), '未连接');
    await empty.screenshot({ path: resolve(shots, 'devices-empty.png') });
  });
  await check('no receiver: the voice switched on waits for a pen, and nothing is called an error', async () => {
    await go(empty, '语音');
    await empty.getByRole('button', { name: '启用语音' }).click();
    await empty.locator('.status-pill', { hasText: '等待插笔' }).waitFor({ timeout: 3000 });
    await empty.locator('main', { hasText: '等待插入翻页笔' }).waitFor();
    await empty.getByRole('button', { name: '暂停语音' }).waitFor();
    await empty.waitForTimeout(700);
    const words = await empty.locator('#root').innerText();
    for (const wrong of ['异常', '没有接通', '重试']) assert.ok(!words.includes(wrong), wrong);
    const spoken = (await empty.locator('main').innerText()).replace(/\s/g, '');
    for (const want of ['还没有插入翻页笔', '插上接收器']) assert.ok(spoken.includes(want), spoken);
    await empty.screenshot({ path: resolve(shots, 'voice-waiting-for-pen.png') });
    await empty.getByRole('button', { name: '暂停语音' }).click();
    await empty.locator('.status-pill', { hasText: '已暂停' }).waitFor({ timeout: 3000 });
    await go(empty, '设备');
  });
  await check('no receiver with a paired pen: the card stays dimmed and 未连接, with no empty guidance or sidebar row', async () => {
    await empty.evaluate(() => window.__demo.setInstances([
      { id: 'baseus:3f9a12c0', model: 'baseus', label: '会议室', present: false, battery: { percent: 76, reported_at: Date.now() / 1000 - 3600 }, last_used: null, active: false },
    ]));
    const pen = empty.locator('.pen-card[data-instance="baseus:3f9a12c0"].is-away');
    await pen.waitFor();
    assert.equal(await pen.locator('.state-chip[data-state="offline"]').innerText(), '未连接');
    assert.equal(await empty.locator('.pen-card[data-instance]').count(), 1);
    assert.equal(await empty.locator('.dock [data-dock-row]').count(), 0);
    assert.equal(await empty.getByText('插入接收器后，每支笔会单独出现在这里').count(), 0);
  });
  await empty.close();

  const overlay = await browser.newPage({ viewport: { width: 500, height: 580 }, reducedMotion: 'reduce' });
  await overlay.goto(base + '/overlay.html');
  await overlay.evaluate(`window.__demo.emit('prefs', ${reducedPrefs})`);
  await check('capsule shows the target mode on every switch', async () => {
    for (const [mode, label] of [['notes', '笔记'], ['present', '演示'], ['input', '输入']]) {
      await overlay.evaluate((m) => (window).__demo.setMode(m, 'key'), mode);
      await overlay.locator('.capsule', { hasText: label }).waitFor();
      await overlay.waitForTimeout(300);
      await overlay.screenshot({ path: resolve(shots, `capsule-chip-${mode}.png`) });
    }
    await overlay.evaluate(() => (window).__demo.setTool('magnifier'));
    await overlay.locator('.capsule', { hasText: '放大镜' }).waitFor();
  });
  await check('capsule: an administrator window that dropped a click, then text it refused (kept on the clipboard)', async () => {
    const fits = () => overlay.evaluate(() => [...document.querySelectorAll('.capsule .lg-hint, .capsule .lg-title')]
      .every((el) => el.scrollWidth <= el.clientWidth + 1));
    await overlay.evaluate(() => (window).__demo.blocked());
    const chip = overlay.locator('.capsule', { hasText: '该窗口以管理员权限运行' });
    await chip.waitFor({ timeout: 3000 });
    await overlay.waitForTimeout(600);
    const text = await chip.innerText();
    for (const want of ['系统拦截了点声的模拟点击/输入', '可在 设置 → 通用 → 兼容管理员权限窗口 开启']) assert.ok(text.includes(want), `missing ${want}`);
    assert.equal(await fits(), true, 'the whole sentence is readable (no truncation)');
    const box = await chip.boundingBox();
    assert.ok(box.width <= 440 && box.height < 90, `chip ${box.width}×${box.height}`);
    await overlay.screenshot({ path: resolve(shots, 'capsule-elevated.png'), clip: { x: 0, y: 0, width: 500, height: 110 } });
    await overlay.evaluate(() => (window).__demo.refused());
    const kept = overlay.locator('.capsule', { hasText: '文字没能输入到管理员窗口' });
    await kept.waitFor({ timeout: 3000 });
    await overlay.waitForTimeout(600);
    assert.ok((await kept.innerText()).includes('已复制到剪贴板，按 Ctrl+V 粘贴'));
    assert.ok(!(await kept.innerText()).includes('已输入到光标处'));
    assert.equal(await fits(), true);
    await overlay.screenshot({ path: resolve(shots, 'capsule-kept.png'), clip: { x: 0, y: 0, width: 500, height: 110 } });
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 9000 });
  });
  await check('note session: a waveform-only note without streaming words, then the saved text', async () => {
    await overlay.evaluate(() => (window).__demo.play('notes'));  // no streaming source configured
    await overlay.locator('.capsule.view-note [data-wave-only]').waitFor({ timeout: 8000 });
    await overlay.waitForTimeout(MID_RECORDING_MS - 1800);
    const text = await overlay.locator('.capsule').innerText();
    assert.ok(text.includes('说完显示文字'), 'says the words come at the end');
    assert.ok(!text.includes('今天想把点声'), 'local guesses are not shown');
    await overlay.screenshot({ path: resolve(shots, 'capsule-note-wave.png') });
    await overlay.locator('.capsule', { hasText: '已保存' }).waitFor({ timeout: 10000 });
    assert.ok((await overlay.locator('.capsule').innerText()).includes('今天想把点声的切换'), 'the saved text shows');
    await overlay.screenshot({ path: resolve(shots, 'capsule-note-saved.png') });
  });
  await check('input session: a compact waveform-only pill that springs wider for the result', async () => {
    await overlay.evaluate(() => (window).__demo.play('input'));
    // The saved note yields to the "输入" chip, then the session is a compact pill with the voice line only.
    await overlay.locator('.capsule.view-live [data-wave-only]').waitFor({ timeout: 8000 });
    await overlay.waitForTimeout(MID_RECORDING_MS - 1800);
    const box = await overlay.locator('.capsule').boundingBox();
    assert.ok(box.height < 80 && box.width < 330, `waveform-only capsule ${box.width}×${box.height}`);
    const text = await overlay.locator('.capsule').innerText();
    assert.ok(text.includes('正在听') && !text.includes('读取配置'), text);
    await overlay.screenshot({ path: resolve(shots, 'capsule-input-wave.png') });
    await overlay.locator('.capsule', { hasText: '已输入到光标处' }).waitFor({ timeout: 10000 });
    await overlay.waitForTimeout(700);
    const done = await overlay.locator('.capsule').boundingBox();
    assert.ok(done.width > 340 && done.height < 80, `result capsule ${done.width}×${done.height}`);
    await overlay.screenshot({ path: resolve(shots, 'capsule-input-done.png') });
  });
  await check('online input and note streams show in the capsule', async () => {
    await overlay.evaluate(() => (window).__demo.play('input', { source: 'remote' }));
    await overlay.waitForFunction(() => document.querySelector('.capsule .live-tail')?.textContent?.includes('读取'), null, { timeout: 12000 });
    assert.equal(await overlay.locator('.capsule [data-wave-only]').count(), 0);
    await overlay.screenshot({ path: resolve(shots, 'capsule-input-live.png') });
    await overlay.locator('.capsule', { hasText: '已输入到光标处' }).waitFor({ timeout: 10000 });
    await overlay.evaluate(() => (window).__demo.play('notes', { source: 'cloud' }));
    await overlay.waitForFunction(() => document.querySelector('.capsule')?.textContent?.includes('今天想把点声'), null, { timeout: 12000 });
    assert.ok((await overlay.locator('.capsule').innerText()).includes('实时文字 · 结束后定稿'));
    await overlay.screenshot({ path: resolve(shots, 'capsule-note-cloud.png') });
    await overlay.evaluate(`window.__demo.emit('prefs', ${reducedPrefs})`);
    await overlay.locator('.capsule', { hasText: '已保存' }).waitFor({ timeout: 12000 });
  });

  await check('a pinned note whose recording was cancelled says 已中断, never 正在整理', async () => {
    await overlay.evaluate(() => { const d = window.__demo; d.setMode('notes', 'key'); d.state('recording'); });
    await overlay.getByRole('button', { name: '固定便签', exact: true }).click();
    await overlay.evaluate(() => window.__demo.state('disconnected', '本段已取消'));
    await overlay.locator('.capsule', { hasText: '已中断' }).waitFor({ timeout: 3000 });
    // Older status words roll out for a moment; then only the interrupted state remains.
    await overlay.waitForFunction(() => {
      const text = document.querySelector('.capsule')?.innerText ?? '';
      return text.includes('本段没有完成，未保存') && !text.includes('正在整理');
    }, null, { timeout: 3000 });
    await overlay.getByRole('button', { name: '收起', exact: true }).click();
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 3000 });
  });
  await check('a core that exits mid-recording ends on a chip saying the recording did not finish', async () => {
    await overlay.evaluate(() => { const d = window.__demo; d.setMode('input', 'key'); d.state('recording'); d.emit('core_exit', { code: 1, restarting: true }); });
    await overlay.locator('.capsule', { hasText: '本段未完成，正在自动重启' }).waitFor({ timeout: 3000 });
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 6000 });
  });
  await check('a refused press with nothing on screen: a wait chip with the core\'s words, ×2 on a repeat, gone by itself', async () => {
    await overlay.evaluate(() => window.__demo.state('idle', ''));
    await overlay.evaluate(() => window.__demo.refuse('processing', { quiet: false }));
    const chip = overlay.locator('.capsule.view-chip', { hasText: '上一段还在识别' });
    await chip.waitFor({ timeout: 3000 });
    assert.ok((await chip.innerText()).includes('稍等几秒，识别完再按 ⑥'));
    await overlay.evaluate(() => window.__demo.refuse('processing', { quiet: false }));
    await overlay.locator('.capsule .lg-count', { hasText: '×2' }).waitFor({ timeout: 2000 });
    await overlay.waitForTimeout(300);
    await overlay.screenshot({ path: resolve(shots, 'capsule-wait.png'), clip: { x: 0, y: 0, width: 500, height: 110 } });
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 5000 });
    // The pen reported its microphone off: confirmed briefly.
    await overlay.evaluate(() => window.__demo.latch('off'));
    await overlay.locator('.capsule.view-chip', { hasText: 'BS-OH085 笔麦已关闭' }).waitFor({ timeout: 3000 });
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 5000 });
  });
  await check('a pen\'s mic switched off with no hint from the core (voice not ready): the title only, nothing said about its light', async () => {
    await overlay.evaluate(() => window.__demo.emit('latch', { kind: 'off', title: 'BS-OH085 笔麦已关闭', hint: '', pen_label: 'BS-OH085 #1' }));
    const chip = overlay.locator('.capsule.view-chip', { hasText: 'BS-OH085 笔麦已关闭' });
    await chip.waitFor({ timeout: 3000 });
    const text = await chip.innerText();
    assert.ok(!/笔灯|熄灭|熄灯/.test(text), `the pen only reported its microphone off: ${text}`);
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 5000 });
  });
  await check('OpenLess busy on every press (starting → refusal → idle): the wait chip counts ×2, ×3', async () => {
    const press = () => overlay.evaluate(() => {
      const d = window.__demo;
      d.state('starting', '正在连接'); d.refuse('engine_busy', { quiet: false }); d.state('idle', '');
    });
    await press();
    await overlay.locator('.capsule.view-chip', { hasText: '另一台设备正在说话' }).waitFor({ timeout: 3000 });
    assert.equal(await overlay.locator('.capsule .lg-count').count(), 0);
    await overlay.waitForTimeout(500);
    await press();
    await overlay.locator('.capsule.view-chip .lg-count', { hasText: '×2' }).waitFor({ timeout: 2000 });
    await overlay.waitForTimeout(500);
    await press();
    await overlay.locator('.capsule.view-chip .lg-count', { hasText: '×3' }).waitFor({ timeout: 2000 });
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 6000 });
  });
  await check('a refused press while someone records: a pill beside the card; the card keeps its words and width (×2 merges)', async () => {
    await overlay.evaluate(() => window.__demo.pv60('input', { hold: 'live' }));
    const card = overlay.locator('.capsule.view-live');
    await overlay.locator('.capsule.view-live [data-mic="live"]').waitFor({ timeout: 4000 });
    await overlay.waitForTimeout(700);
    const before = await card.boundingBox();
    await overlay.evaluate(() => window.__demo.refuse('other_pen', { quiet: true }));
    const pill = overlay.locator('.satellite');
    await pill.waitFor({ timeout: 2000 });
    assert.ok((await pill.innerText()).includes('BS-OH085 #1 · 请稍候'), await pill.innerText());
    assert.equal(await overlay.locator('.capsule .satellite').count(), 0, 'the pill sits outside the card');
    await overlay.waitForTimeout(500);
    const during = await card.boundingBox();
    assert.ok((await card.innerText()).includes('正在听'), 'the card still listens');
    assert.equal(Math.round(during.width), Math.round(before.width), 'the card keeps its width');
    const box = await pill.boundingBox();
    assert.ok(box.y >= during.y + during.height, 'below the card (top anchor)');
    await overlay.evaluate(() => window.__demo.refuse('other_pen', { quiet: true }));
    await overlay.locator('.satellite .lg-count', { hasText: '×2' }).waitFor({ timeout: 2000 });
    await overlay.screenshot({ path: resolve(shots, 'capsule-satellite.png'), clip: { x: 0, y: 0, width: 500, height: 150 } });
    await pill.waitFor({ state: 'detached', timeout: 4000 });
    assert.ok((await card.innerText()).includes('正在听'), 'the card outlives its pill');
    await overlay.evaluate(() => window.__demo.state('disconnected', '本段已取消'));
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 4000 });
  });
  await check('a PV60 microphone in the capsule: 开麦中… without a timer, an honest slow message, then 正在听; 正在收尾… freezes the timer', async () => {
    await overlay.evaluate(() => window.__demo.pv60('input', { slow: true, hold: 'slow' }));
    const card = overlay.locator('.capsule.view-live');
    await overlay.locator('.capsule [data-mic="warming"]', { hasText: '开麦中…' }).waitFor({ timeout: 3000 });
    assert.ok(!/\d:\d{2}/.test(await card.innerText()), 'no timer before the microphone is live');
    await overlay.locator('.capsule [data-mic="slow"]', { hasText: '麦克风还在打开' }).waitFor({ timeout: 3000 });
    assert.ok((await card.innerText()).includes('没反应就按语音键结束再重来'));
    await overlay.screenshot({ path: resolve(shots, 'capsule-mic-slow.png'), clip: { x: 0, y: 0, width: 500, height: 110 } });
    await overlay.evaluate(() => window.__demo.state('disconnected', ''));
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 4000 });
    await overlay.evaluate(() => window.__demo.pv60('input', { hold: 'tail' }));
    await overlay.locator('.capsule [data-mic="live"]', { hasText: '正在听' }).waitFor({ timeout: 3000 });
    // Two or more pens online: the recording pen's name on the card.
    await overlay.locator('.capsule [data-owner]', { hasText: 'PV60' }).waitFor({ timeout: 2000 });
    await overlay.locator('.capsule', { hasText: '正在收尾…' }).waitFor({ timeout: 5000 });
    const first = /\d:\d{2}/.exec(await card.innerText())?.[0];
    await overlay.waitForTimeout(1300);
    const later = /\d:\d{2}/.exec(await card.innerText())?.[0];
    assert.ok(first && first === later, `the timer freezes once the stop is pressed: ${first} → ${later}`);
    await overlay.evaluate(() => window.__demo.state('disconnected', ''));
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 4000 });
  });
  await check('a stop pressed while the PV60 microphone was still opening: 正在收尾…, never "press again", and never "声音已收到"', async () => {
    const tail = (mic) => overlay.evaluate((mic) => { const d = window.__demo; d.snap.state = { ...d.snap.state, mic, tail: true }; d.emit('state', d.snap.state); }, mic);
    try {
      await overlay.evaluate(() => window.__demo.pv60('input', { hold: 'warming' }));
      await overlay.locator('.capsule [data-mic="warming"]', { hasText: '开麦中…' }).waitFor({ timeout: 3000 });
      // The stop at once, then the core still turns the microphone 'slow' during the tail.
      for (const mic of ['warming', 'slow']) {
        await tail(mic);
        const live = overlay.locator(`.capsule [data-mic="${mic}"][data-tail]`, { hasText: '正在收尾…' });
        await live.waitFor({ timeout: 2000 });
        // No opening words or timer after the stop.
        await without(overlay, '.capsule', /按语音键|开麦中|麦克风还在打开|响提示音|\d:\d{2}/);
        assert.ok((await live.innerText()).includes('还没收到笔的声音'), await live.innerText());
      }
      await overlay.evaluate(() => window.__demo.state('processing', ''));
      await overlay.locator('.capsule.view-live', { hasText: '没有收到笔的声音' }).waitFor({ timeout: 2000 });
      assert.ok(!(await overlay.locator('.capsule').innerText()).includes('声音已收到'));
      await overlay.evaluate(() => window.__demo.state('idle', ''));
      // A note card says the same.
      await overlay.evaluate(() => window.__demo.pv60('notes', { hold: 'warming' }));
      await overlay.locator('.capsule.view-note', { hasText: '开麦中…' }).waitFor({ timeout: 3000 });
      await tail('slow');
      const note = overlay.locator('.capsule.view-note', { hasText: '还没收到笔的声音' });
      await note.waitFor({ timeout: 2000 });
      await without(overlay, '.capsule.view-note', /按语音键|麦克风还在打开|开麦中/);
      assert.ok((await note.innerText()).includes('正在收尾…'), await note.innerText());
    } finally {
      await overlay.evaluate(() => { const d = window.__demo; d.state('disconnected', ''); d.setMode('input', 'key'); });
    }
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 6000 });
  });
  await check('a Baseus light still on while a note is pinned: said at once in a pill beside it, not only once the note is closed', async () => {
    await overlay.evaluate(() => { const d = window.__demo; d.setMode('notes', 'key'); d.state('recording'); });
    await overlay.getByRole('button', { name: '固定便签', exact: true }).click();
    await overlay.evaluate(() => {
      const d = window.__demo;
      d.emit('result', { destination: 'notes', text: '固定的便签。', envelope: [] }); d.state('idle'); d.latch('reminder');
    });
    const pill = overlay.locator('.satellite[data-satellite="latch"]', { hasText: 'BS-OH085 笔灯还亮着' });
    await pill.waitFor({ timeout: 3000 });
    assert.equal(await overlay.locator('.capsule.view-note').count(), 1, 'the pinned note stays');
    await pill.waitFor({ state: 'detached', timeout: 7000 });
    await overlay.getByRole('button', { name: '收起', exact: true }).click();
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 4000 });
    await overlay.evaluate(() => window.__demo.setMode('input', 'key'));
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 4000 });
  });
  await check('a note copied a moment ago never shows "已复制" on the next note', async () => {
    await overlay.evaluate(() => {
      const d = window.__demo;
      d.setMode('notes', 'key'); d.state('recording');
      d.emit('result', { destination: 'notes', text: '第一条笔记。', envelope: [] }); d.state('idle');
    });
    await overlay.locator('.capsule', { hasText: '第一条笔记' }).waitFor({ timeout: 3000 });
    await overlay.getByRole('button', { name: '复制', exact: true }).click();
    await overlay.locator('.capsule button', { hasText: '已复制' }).waitFor({ timeout: 2000 });
    await overlay.evaluate(() => window.__demo.state('recording'));
    await overlay.waitForTimeout(250);
    assert.equal(await overlay.locator('.capsule button', { hasText: '已复制' }).count(), 0);
    await overlay.evaluate(() => window.__demo.state('disconnected', '本段已取消'));
    await overlay.locator('.capsule').waitFor({ state: 'detached', timeout: 3000 });
  });
  // The capsule window takes clicks only inside the region the page reports; once the card is
  // gone the last report must be "none" (0.11.7: the exit's end re-registered a 65×31 pill).
  const hitAfterHide = async (p) => {
    await p.evaluate(() => window.__demo.setMode('present', 'key'));
    await p.locator('.capsule').waitFor();
    await p.locator('.capsule').waitFor({ state: 'detached', timeout: 6000 });
    await p.waitForTimeout(700);
    return p.evaluate(() => window.__demo.hits.at(-1)?.rect ?? null);
  };
  await check('a hidden capsule leaves no click region behind (reduced motion)', async () => {
    assert.equal(JSON.stringify(await hitAfterHide(overlay)), 'null');
  });

  // Full motion: a hidden card fades out for ~.34 s, and a switch landing inside that brings
  // the same card back. 0.10.6 left its content at opacity 0 then: an empty glass pill.
  const lively = await browser.newPage({ viewport: { width: 500, height: 580 } });
  await lively.goto(base + '/overlay.html');
  await lively.evaluate(`window.__demo.emit('prefs', ${reducedPrefs.replace('reduced_motion:true', 'reduced_motion:false')})`);
  await check('a switch landing while the last chip fades out still shows its orb and title', async () => {
    for (const late of [140, 200, 260]) {
      // The present chip times out after 1.8 s; the next switch lands `late` ms into its fade-out.
      await lively.evaluate((ms) => { const demo = (window).__demo; demo.setMode('present', 'key'); setTimeout(() => demo.setMode('input', 'key'), 1800 + ms); }, late);
      await lively.waitForTimeout(1800 + late + 900);
      const seen = await lively.evaluate(() => {
        const shown = (el) => { let o = 1; for (let e = el; e && e !== document.documentElement; e = e.parentElement) o *= parseFloat(getComputedStyle(e).opacity); return +o.toFixed(2); };
        const best = (sel) => Math.max(0, ...[...document.querySelectorAll(sel)].map(shown));
        const title = [...document.querySelectorAll('.capsule .lg-title')].sort((a, b) => shown(b) - shown(a))[0];
        return { pill: best('.capsule'), orb: best('.capsule .orb'), title: title ? shown(title) : 0, text: title?.textContent };
      });
      if (late === 200) await lively.screenshot({ path: resolve(shots, 'capsule-chip-reshow.png'), clip: { x: 0, y: 0, width: 500, height: 110 } });
      assert.ok(seen.pill > .95 && seen.orb > .95 && seen.title > .95 && seen.text === '输入', `+${late} ms: ${JSON.stringify(seen)}`);
      await lively.waitForTimeout(1400); // let this chip time out and fade before the next round
    }
  });
  await check('a hidden capsule leaves no click region behind (full motion)', async () => {
    assert.equal(JSON.stringify(await hitAfterHide(lively)), 'null');
  });
  await check('the capsule follows the system reduced-motion setting while it runs', async () => {
    await lively.emulateMedia({ reducedMotion: 'reduce' });
    await lively.waitForFunction(() => document.documentElement.classList.contains('reduced'), null, { timeout: 3000 });
    await lively.emulateMedia({ reducedMotion: 'no-preference' });
    await lively.waitForFunction(() => !document.documentElement.classList.contains('reduced'), null, { timeout: 3000 });
  });
  await check('the voice line never blanks when recording turns into recognition', async () => {
    await lively.evaluate(() => {
      const frames = window.__qaWave = [];
      const started = performance.now();
      const sample = () => {
        const c = document.querySelector('.capsule .lg-content canvas');
        let ink = -1;
        if (c && c.width) {
          const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
          ink = 0;
          for (let i = 3; i < d.length; i += 4) if (d[i] > 30) ink++;
        }
        frames.push({ thinking: !!document.querySelector('.capsule .live-tail.shimmer'), ink });
        // A 240 Hz display can spend 1500 frames before recognition even starts.
        if (performance.now() - started < 15000) requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
      window.__demo.play('input', { source: 'remote' });
    });
    await lively.locator('.capsule', { hasText: '已输入到光标处' }).waitFor({ timeout: 15000 });
    const frames = await lively.evaluate(() => window.__qaWave);
    const first = frames.findIndex((f) => f.thinking);
    assert.ok(first > 0, 'saw the recognition phase');
    const next = frames.slice(first, first + 8);
    assert.ok(next.length === 8 && next.every((f) => f.ink > 0), JSON.stringify(frames.slice(Math.max(0, first - 2), first + 8)));
    await lively.locator('.capsule').waitFor({ state: 'detached', timeout: 6000 });
  });
  await lively.close();

  // 0.14.12: keys, long note libraries, a recognition that broke off, the note that was clicked.
  const recent = await browser.newPage({ viewport: { width: 1200, height: 800 }, reducedMotion: 'reduce' });
  const recentErrors = [];
  recent.on('pageerror', (e) => recentErrors.push(e.message));
  await recent.goto(base);
  await recent.locator('.nav-item').first().waitFor();
  const key = (name) => recent.evaluate((n) => window.__demo.secrets[n] ?? '', name);
  const engineCard = async (kind) => { await recent.locator(`.engine-card[data-engine="${kind}"]`).click(); await recent.waitForTimeout(250); };
  const bailian = recent.locator('[data-secret="dashscope.api_key"]');
  await check('a first API key survives the eye button and another card; a replacement typed half way changes nothing', async () => {
    await go(recent, '设置');
    await settingsTab(recent, '语音');
    await engineCard('dashscope');
    await recent.getByLabel('百炼 API Key').fill('sk-first-000000001234');
    await bailian.getByRole('button', { name: '显示输入' }).click();
    await engineCard('volc');
    await recent.waitForFunction(() => window.__demo.secrets['dashscope.api_key'] === '••••1234', null, { timeout: 3000 });
    await engineCard('dashscope');
    await bailian.getByRole('button', { name: '更换' }).click();
    await recent.getByLabel('百炼 API Key').fill('sk-half-typed-999999');
    await engineCard('volc');
    await recent.waitForTimeout(300);
    assert.equal(await key('dashscope.api_key'), '••••1234', 'the working key is still there');
  });
  await check('a key the core refuses stays in its field, and 测试连接 does not answer for the old one', async () => {
    await engineCard('dashscope');
    const tests = await called(recent, 'engine_test');
    await bailian.getByRole('button', { name: '更换' }).click();
    await recent.getByLabel('百炼 API Key').fill('sk with spaces');
    await recent.locator('[data-test="dashscope"] .btn').click();
    await recent.locator('.toast, [role="status"]', { hasText: '密钥格式不正确' }).first().waitFor({ timeout: 3000 });
    await recent.waitForTimeout(900);
    assert.equal(await called(recent, 'engine_test'), tests, 'nothing was tested');
    assert.equal(await recent.locator('[data-test="dashscope"] .test-result').count(), 0);
    assert.equal(await recent.getByLabel('百炼 API Key').inputValue(), 'sk with spaces', 'there to be corrected');
    assert.equal(await key('dashscope.api_key'), '••••1234');
  });
  await check('a test answer goes with the key it was for, also when the new one looks the same', async () => {
    await recent.getByLabel('百炼 API Key').fill('sk-second-11111111234');
    await recent.locator('[data-test="dashscope"] .btn').click();   // saves what is typed, then tests it
    const ok = recent.locator('[data-test="dashscope"] .test-result[data-tone="ok"]');
    await ok.waitFor({ timeout: 4000 });
    await bailian.getByRole('button', { name: '更换' }).click();
    await recent.getByLabel('百炼 API Key').fill('sk-third-222222221234');
    await bailian.getByRole('button', { name: '保存' }).click();
    await bailian.locator('.secret-mask', { hasText: '1234' }).waitFor();
    await ok.waitFor({ state: 'detached', timeout: 2000 });
  });
  await check('the wizard tests its own fields, never a draft left in the settings page behind it; a restarted core is told at once', async () => {
    await bailian.getByRole('button', { name: '更换' }).click();
    await recent.getByLabel('百炼 API Key').fill('sk-left-behind-777777');
    await recent.getByRole('button', { name: '重新运行配置向导' }).click();
    const dialog = recent.locator('.wizard');
    await dialog.waitFor();
    await dialog.getByRole('button', { name: /下一步/ }).click();
    await dialog.locator('.choice[data-choice="dashscope"] .choice-head').click();
    await dialog.locator('[data-test="dashscope"] .btn').click();
    await dialog.locator('[data-test="dashscope"] .test-result').waitFor({ timeout: 4000 });
    assert.equal(await key('dashscope.api_key'), '••••1234');
    await recent.evaluate(() => { window.__demo.forget(); window.__demo.emit('ready', structuredClone(window.__demo.snap)); });
    await recent.waitForFunction(() => window.__demo.leases().testing, null, { timeout: 2000 });
    await recent.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached', timeout: 4000 });
  });
  await check('the note clicked in 最近笔记 opens, not the newest', async () => {
    await go(recent, '语音');
    const rows = recent.locator('[data-recent-note]');
    const id = await rows.nth(2).getAttribute('data-recent-note');
    await rows.nth(2).click();
    await recent.locator(`[data-note-detail="${id}"]`).waitFor({ timeout: 3000 });
    assert.equal(await recent.locator('[data-note-id][aria-current="true"]').getAttribute('data-note-id'), id);
    await go(recent, '语音');
    await go(recent, '笔记');   // by the sidebar: the newest, as always
    const newest = await recent.locator('[data-note-id]').first().getAttribute('data-note-id');
    await recent.locator(`[data-note-detail="${newest}"]`).waitFor({ timeout: 3000 });
  });
  await check('a library that comes in several replies is listed and searched whole; a second tag keeps the first', async () => {
    const oldest = await recent.evaluate(() => {
      const text = '前面的话。'.repeat(30);
      const made = Array.from({ length: 9 }, (_, i) => ({ id: String(i).repeat(32), created: 1000 - i, tags: [], title: `很早的笔记 ${i}`, source: text, text: i === 8 ? text + '独一无二的词' : text }));
      window.__demo.library([...window.__demo.library(), ...made], 4);
      return made[8].id;
    });
    await go(recent, '语音');
    await go(recent, '笔记');
    const total = await recent.evaluate(() => window.__demo.library().length);
    await recent.waitForFunction((n) => document.querySelectorAll('[data-note-id]').length === n, total, { timeout: 4000 });
    const box = recent.getByRole('textbox', { name: '搜索笔记' });
    await box.fill('独一无二的词');
    await recent.waitForFunction(() => document.querySelectorAll('[data-note-id]').length === 1, null, { timeout: 3000 });
    const detail = recent.locator(`[data-note-detail="${oldest}"]`);
    await detail.waitFor();
    for (const tag of ['甲', '乙']) {
      await detail.getByRole('button', { name: '标签', exact: true }).click();
      await detail.getByLabel('新标签').fill(tag);
      await recent.keyboard.press('Enter');
      await detail.locator('.chip', { hasText: '#' + tag }).waitFor({ timeout: 3000 });
      await recent.waitForTimeout(300);
    }
    assert.deepEqual(await recent.evaluate((id) => window.__demo.library().find((n) => n.id === id).tags, oldest), ['甲', '乙']);
    await box.fill('');
  });
  await check('a note whose recognition broke off says so in the list, in the note and on the voice page', async () => {
    const id = 'f'.repeat(32);
    await recent.evaluate((id) => {
      const now = Date.now() / 1000;
      window.__demo.library([{ id, created: now, tags: [], title: '说到一半的想法', source: '说到一半的想法', text: '说到一半的想法', duration: 42, interrupted: true }, ...window.__demo.library()]);
      window.__demo.state('processing');
      window.__demo.emit('result', { text: '说到一半的想法', seconds: 0.4, envelope: [], destination: 'notes', note_id: id, interrupted: '与豆包语音的连接中断，本段未完成' });
      window.__demo.emit('note_saved', { id });
      window.__demo.state('idle');
    }, id);
    await go(recent, '语音');
    await recent.locator('.floating', { hasText: '识别中断，只保存了已识别的部分' }).waitFor({ timeout: 4000 });
    await recent.waitForTimeout(400);
    await recent.screenshot({ path: resolve(shots, 'note-interrupted-voice.png') });
    await recent.locator(`[data-recent-note="${id}"]`).click();
    await recent.locator(`[data-note-detail="${id}"] [data-note-interrupted]`).waitFor({ timeout: 3000 });
    assert.equal(await recent.locator(`[data-note-id="${id}"] [title*="识别中断"]`).count(), 1);
    await recent.waitForTimeout(300);
    await recent.screenshot({ path: resolve(shots, 'note-interrupted-notes.png') });
  });
  await check('text typed only in part, and a dictation that broke off, say what is on the clipboard', async () => {
    await go(recent, '语音');
    for (const [reason, title, detail] of [['switched', '只输入了一部分', '先删掉已输入的部分'], ['interrupted', '识别中断，没有输入', 'Ctrl+V'], ['moved', '没有输入 · 窗口已切走', 'Ctrl+V']]) {
      await recent.evaluate((reason) => {
        window.__demo.state('processing');
        window.__demo.emit('result', { text: '一段话', seconds: 0.4, envelope: [], destination: 'input', not_typed: reason, copied: true, not_typed_message: '核心的原话' });
        window.__demo.state('idle');
      }, reason);
      const card = recent.locator('.floating', { hasText: title });
      await card.waitFor({ timeout: 4000 });
      assert.ok((await card.innerText()).includes(detail), await card.innerText());
    }
  });
  await check('an app that cannot throw a dictation away is never offered 取消本段', async () => {
    const label = async (profile) => {
      await recent.evaluate((profile) => window.__demo.bridge(profile), profile);
      await recent.evaluate(() => window.__demo.state('recording'));
      const button = recent.locator('footer button.btn-ghost');
      await button.waitFor({ timeout: 3000 });
      const text = await button.innerText();
      await recent.evaluate(() => window.__demo.state('idle'));
      return text.trim();
    };
    assert.equal(await label('shandianshuo'), '取消本段');
    assert.equal(await label('wechat'), '结束本段');
    assert.deepEqual(recentErrors, []);
  });
  await recent.close();

  const cutCapsule = await browser.newPage({ viewport: { width: 500, height: 580 }, reducedMotion: 'reduce' });
  await cutCapsule.goto(base + '/overlay.html');
  await cutCapsule.waitForFunction(() => window.__demo);
  await check('the capsule tells a note cut short, and text typed in part, from a finished one', async () => {
    const note = (extra) => cutCapsule.evaluate((extra) => {
      const d = window.__demo;
      d.setMode('notes'); d.state('idle'); d.state('recording'); d.state('processing');
      d.emit('result', { destination: 'notes', text: '说到一半的想法', envelope: [], ...extra }); d.state('idle');
    }, extra);
    await note({ interrupted: '连接中断' });
    const capsule = cutCapsule.locator('.capsule');
    await cutCapsule.locator('.capsule', { hasText: '只保存了一部分' }).waitFor({ timeout: 3000 });
    assert.ok(!/已保存于/.test(await capsule.innerText()), await capsule.innerText());
    await cutCapsule.waitForTimeout(400);
    await cutCapsule.screenshot({ path: resolve(shots, 'capsule-note-interrupted.png') });
    for (const colorScheme of ['dark', 'light']) {
      await cutCapsule.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      const ratio = await contrastOf(cutCapsule, capsule.locator('[data-cut-short]'));
      assert.ok(ratio >= 4.5, `${colorScheme}: 只保存了一部分 is ${ratio.toFixed(2)}:1`);
    }
    await note({});
    await cutCapsule.locator('.capsule', { hasText: '已保存于' }).waitFor({ timeout: 3000 });
    await cutCapsule.evaluate(() => {
      const d = window.__demo;
      d.setMode('input'); d.state('recording'); d.state('processing');
      d.emit('result', { destination: 'input', text: '一段话', envelope: [], not_typed: 'switched', copied: true }); d.state('idle');
    });
    await cutCapsule.locator('.capsule', { hasText: '只输入了一部分' }).waitFor({ timeout: 3000 });
    assert.ok(/先删掉已输入的部分/.test(await capsule.innerText()), await capsule.innerText());
  });
  await cutCapsule.close();

  // Present-mode stage (browser preview: the mouse stands in for the pen's cursor stream).
  const stage = await browser.newPage({ viewport: { width: 800, height: 600 } });
  await stage.addInitScript(() => {
    window.__frames = 0;
    const raf = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (callback) => { window.__frames++; return raf(callback); };
  });
  await stage.goto(base + '/stage.html');
  await stage.waitForFunction(() => window.__demo);
  await check('stage: a core exit forgets the latched laser, and an idle stage stops drawing under a moving pointer', async () => {
    const alpha = () => stage.evaluate(() => document.querySelector('canvas').getContext('2d').getImageData(400, 300, 1, 1).data[3]);
    const wiggle = async () => { for (let i = 0; i < 6; i++) { await stage.mouse.move(400 + (i % 2), 300); await stage.waitForTimeout(60); } };
    await stage.mouse.move(400, 300);
    await stage.evaluate(() => window.__demo.emit('pointer', { tool: 'laser', active: true, latched: true }));
    await wiggle();
    assert.ok(await alpha() > 0, 'the latched laser shows');
    // The core dies while ② is latched; the restarted one never sends latched:false.
    await stage.evaluate(() => window.__demo.emit('core_exit', { code: 1, restarting: true }));
    await stage.evaluate(() => window.__demo.emit('pointer', { tool: 'spotlight', active: true }));
    await stage.waitForTimeout(200);
    await stage.evaluate(() => window.__demo.emit('pointer', { tool: 'spotlight', active: false }));
    await stage.waitForTimeout(900);
    await wiggle();
    assert.equal(await alpha(), 0, 'no laser left at the pointer');
    const before = await stage.evaluate(() => window.__frames);
    for (let i = 0; i < 20; i++) { await stage.mouse.move(300 + i * 10, 250); await stage.waitForTimeout(30); }
    const drawn = (await stage.evaluate(() => window.__frames)) - before;
    assert.ok(drawn <= 2, `${drawn} frames drawn for an idle stage`);
  });
  await stage.close();

  // The waveform-only listening states with full motion, light and dark (screenshots for review).
  for (const scheme of ['light', 'dark']) {
    const cap = await browser.newPage({ viewport: { width: 500, height: 580 }, colorScheme: scheme });
    await cap.goto(base + '/overlay.html');
    await cap.evaluate(`window.__demo.emit('prefs', ${reducedPrefs.replace('reduced_motion:true', 'reduced_motion:false')})`);
    await check(`${scheme}: waveform-only capsule while listening (input pill and note card)`, async () => {
      for (const [kind, words, done, height] of [['input', '读取配置', '已输入到光标处', 110], ['notes', '今天想把点声', '已保存', 270]]) {
        await cap.evaluate((k) => (window).__demo.play(k), kind);
        await cap.locator('.capsule [data-wave-only]').waitFor({ timeout: 8000 });
        await cap.waitForTimeout(MID_RECORDING_MS - 1800);
        assert.ok(!(await cap.locator('.capsule').innerText()).includes(words), `${kind}: no local guesses`);
        await cap.screenshot({ path: resolve(shots, `capsule-${kind === 'input' ? 'input' : 'note'}-wave-${scheme}.png`), clip: { x: 0, y: 0, width: 500, height } });
        await cap.locator('.capsule', { hasText: done }).waitFor({ timeout: 12000 });
      }
    });
    await cap.close();
    const win = await browser.newPage({ viewport: { width: 1200, height: 800 }, colorScheme: scheme });
    await win.goto(base + '/');
    await win.getByRole('button', { name: '启用语音' }).click();
    await win.getByRole('button', { name: '暂停语音' }).waitFor({ timeout: 3000 });
    await check(`${scheme}: waveform-only voice page while listening`, async () => {
      await win.evaluate(() => (window).__demo.play('input'));
      await win.locator('main [data-wave-only]').waitFor({ timeout: 8000 });
      await win.waitForTimeout(MID_RECORDING_MS - 1800);
      assert.ok(!(await win.locator('main').innerText()).includes('读取配置'));
      await win.screenshot({ path: resolve(shots, `voice-wave-${scheme}.png`) });
      await win.waitForFunction(() => document.querySelector('main')?.textContent?.includes('读取配置文件，'), null, { timeout: 12000 });
    });
    await win.close();
  }
} finally {
  await browser.close();
  await new Promise((done) => server.httpServer.close(done));
}

for (const [status, name, detail] of results) console.log(`${status}  ${name}${detail ? ' — ' + detail : ''}`);
const failed = results.filter((r) => r[0] === 'FAIL').length;
console.log(`\n${results.length - failed}/${results.length} checks passed; build ${dist}; screenshots in ${shots}`);
process.exit(failed ? 1 : 0);
