import { afterEach, describe, expect, it, vi } from 'vitest';
import { initial, reduce, type Event, type Model } from './overlay/machine';
import { createMock } from './lib/mock';

// Load only the actual browser callbacks, without starting the QA server or Edge.
const fs = await import(/* @vite-ignore */ ['node', 'fs'].join(':'));
const assert = await import(/* @vite-ignore */ ['node', 'assert/strict'].join(':'));
const source: string = fs.readFileSync(new URL('../tools/ui-qa.mjs', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
function callback(name: string, results: string[][] = []) {
  const declaration = `const ${name} = `, start = source.indexOf(declaration);
  if (start < 0) throw new Error(`missing QA callback ${name}`);
  const end = source.indexOf('\n};', start);
  return new Function('results', `return (${source.slice(start + declaration.length, end + 2)});`)(results);
}
function checkCallback(prefix: string, context: Record<string, unknown>) {
  const start = source.indexOf(`await check('${prefix}`);
  if (start < 0) throw new Error(`missing QA check ${prefix}`);
  const body = source.indexOf('async () => {', start), end = source.indexOf('\n  });', body);
  return new Function(...Object.keys(context), `return (${source.slice(body, end)}\n});`)(...Object.values(context));
}

afterEach(() => vi.unstubAllGlobals());

describe('settings QA navigation', () => {
  it('clicks the exact tab label and waits for its panel after the click completes', async () => {
    let finishClick!: () => void, showPanel!: () => void;
    const click = vi.fn(() => new Promise<void>((resolve) => { finishClick = resolve; }));
    const waitFor = vi.fn(() => new Promise<void>((resolve) => { showPanel = resolve; }));
    const page = { getByRole: vi.fn((role: string) => role === 'tab' ? { click } : { waitFor }) };
    const pending = callback('settingsTab')(page, '笔与按键');
    expect(page.getByRole.mock.calls).toEqual([['tab', { name: '笔与按键', exact: true }]]);
    expect(click).toHaveBeenCalledOnce();
    expect(waitFor).not.toHaveBeenCalled();
    finishClick();
    await Promise.resolve();
    expect(page.getByRole.mock.calls).toEqual([
      ['tab', { name: '笔与按键', exact: true }], ['tabpanel', { name: '笔与按键', exact: true }],
    ]);
    expect(waitFor).toHaveBeenCalledOnce();
    let done = false;
    pending.then(() => { done = true; });
    await Promise.resolve();
    expect(done).toBe(false);
    showPanel();
    await pending;
    expect(done).toBe(true);
  });
});

describe('no-receiver QA coverage', () => {
  function fixture({ penRows = 0, penCards = 0, link = '未连接' } = {}) {
    const heading = {}, label = {};
    const value = { innerText: async () => link };
    const metric = { locator: (selector: string) => { expect(selector).toBe('dd'); return value; } };
    const tidepool = { locator: (selector: string) => {
      expect(selector).toBe('.tp-metrics > div');
      return { filter: ({ has }: { has: unknown }) => { expect(has).toBe(label); return metric; } };
    } };
    const waitFor = vi.fn(), screenshot = vi.fn(), go = vi.fn();
    const empty = {
      locator: (selector: string, options?: unknown) => {
        if (selector === '.dock [data-dock-row]') return { count: async () => penRows };
        if (selector === '.dock-empty') {
          expect(options).toEqual({ hasText: '插入接收器后显示' });
          return { waitFor };
        }
        if (selector === '.pen-card[data-instance]') return { count: async () => penCards };
        if (selector === 'article') return { filter: ({ has }: { has: unknown }) => { expect(has).toBe(heading); return tidepool; } };
        if (selector === 'dt') {
          expect(options).toEqual({ hasText: '设备链路' });
          return label;
        }
        throw new Error(`unexpected no-receiver selector: ${selector}`);
      },
      getByRole: (role: string, options: unknown) => {
        expect([role, options]).toEqual(['heading', { name: 'Tidepool OS', exact: true }]);
        return heading;
      },
      getByText: (text: string) => {
        expect(text).toBe('插入接收器后，每支笔会单独出现在这里');
        return { waitFor };
      },
      screenshot,
    };
    return { empty, go, waitFor, screenshot, context: { assert, empty, go, resolve: (...parts: string[]) => parts.join('/'), shots: '/qa' } };
  }

  it('matches the mock scenario: no paired pens or connected Tidepool', () => {
    vi.stubGlobal('location', { search: '?devices=none' });
    const win = {} as any;
    vi.stubGlobal('window', win);
    createMock();
    const snap = win.__demo.snap;
    expect(snap.instances).toEqual([]);
    expect(snap.devices.every((device: { present: boolean }) => !device.present)).toBe(true);
    expect(snap.tidepool).toMatchObject({ device_online: false, usb_connected: false });
  });

  it('checks the empty tray, devices guidance and the Tidepool link metric', async () => {
    const f = fixture();
    await checkCallback('no receiver:', f.context)();
    expect(f.go).toHaveBeenCalledWith(f.empty, '设备');
    expect(f.waitFor).toHaveBeenCalledTimes(2);
    expect(f.screenshot).toHaveBeenCalledOnce();
  });

  it.each([
    ['a present tray device', { penRows: 1 }, 1, 0],
    ['a paired pen card', { penCards: 1 }, 1, 0],
    ['a connected Tidepool link', { link: '无线在线' }, '无线在线', '未连接'],
  ] as const)('rejects %s in the no-receiver scenario', async (_name, state, actual, expected) => {
    const f = fixture(state);
    await expect(checkCallback('no receiver:', f.context)()).rejects.toMatchObject({ code: 'ERR_ASSERTION', actual, expected });
    expect(f.screenshot).not.toHaveBeenCalled();
  });
});

describe('glass QA fixture lifecycle', () => {
  const fixture = callback('capsuleFixture') as (kind: string) => void;
  function controller() {
    let model: Model = { ...initial, linger: 30 };
    let at = 0;
    const dispatch = (event: Event) => { model = reduce(model, event); };
    vi.stubGlobal('window', { __demo: {
      state: (phase: Model['phase']) => dispatch({ type: 'state', phase, at: ++at }),
      setMode: (value: Model['mode']) => dispatch({ type: 'mode', value, pending: null, armed: true, source: 'key' }),
      emit: (_name: string, data: { destination: 'input' | 'notes'; text: string }) => dispatch({ type: 'result', ...data, at: ++at }),
      refuse: (reason: string) => dispatch({ type: 'refusal', reason, title: '语音输入已暂停', hint: '启用语音后再按', quiet: false }),
    } });
    return () => model;
  }

  it('ends the live input session before showing the saved note fixture', () => {
    const model = controller();
    fixture('input');
    expect(model()).toMatchObject({ view: 'live', phase: 'recording', sessionMode: 'input' });
    const session = model().session;
    fixture('note');
    expect(model()).toMatchObject({ view: 'note', phase: 'idle', sessionMode: 'notes', final: true, done: true, satellite: null });
    expect(model().session).toBeGreaterThan(session);
    expect(model().text).toContain('玻璃里的文字清晰可读');
  });

  it('shows refusal as its own chip after live input and saved note cards', () => {
    const model = controller();
    for (const kind of ['input', 'note']) {
      fixture(kind);
      fixture('refusal');
      expect(model()).toMatchObject({ view: 'chip', phase: 'disconnected', chip: { kind: 'wait', title: '语音输入已暂停' }, satellite: null });
    }
  });
});

describe('QA screenshot coverage', () => {
  it('finishes the voice transcript fixture in the idle result state before scrolling', () => {
    vi.stubGlobal('location', { search: '' });
    const win = {} as any;
    vi.stubGlobal('window', win);
    const mock = createMock();
    let phase = win.__demo.snap.state.phase, text = '';
    mock.on((event, data) => {
      if (event === 'state') phase = data.phase;
      if (event === 'result') text = data.text;
    });
    callback('voiceScrollFixture')();
    expect(text.length).toBeGreaterThan(1000);
    expect(phase).toBe('idle');
  });

  it('checks the visible protected-copy summary and tooltip details against the product wording', () => {
    const settings: string = fs.readFileSync(new URL('./pages/SettingsPage.tsx', import.meta.url), 'utf8');
    const start = settings.indexOf('title="兼容管理员权限窗口"');
    const row = settings.slice(start, settings.indexOf('</SettingRow>', start));
    const description = /description=\{<>([^<{]+)/.exec(row)![1];
    const detail = /detail="([^"]+)"/.exec(row)![1];
    const checkStart = source.indexOf("await check('兼容管理员权限窗口:");
    const check = source.slice(checkStart, source.indexOf('\n  await check(', checkStart + 1));
    const summary = /assert.ok\(description.includes\('([^']+)'\)/.exec(check)![1];
    expect(description).toContain(summary);
    const phrases = /for \(const want of (\[[^\n]+\])\) assert.ok\(detail.includes\(want\)/.exec(check)!;
    for (const phrase of new Function(`return ${phrases[1]}`)() as string[]) {
      expect(detail, phrase).toContain(phrase);
    }
  });

  it('captures the current state after an assertion fails and continues to the next state', async () => {
    const results: string[][] = [], check = callback('check', results);
    const capture = vi.fn();
    await check('first state', () => { throw new Error('missing filter'); }, capture);
    await check('next state', () => {}, capture);
    expect(results).toEqual([['FAIL', 'first state', 'missing filter'], ['PASS', 'next state']]);
    expect(capture).toHaveBeenCalledTimes(2);
  });

  it('keeps the assertion failure and reports a failed screenshot separately', async () => {
    const results: string[][] = [], check = callback('check', results);
    await check('state', () => { throw new Error('low contrast'); }, () => { throw new Error('capture failed'); });
    expect(results).toEqual([['FAIL', 'state', 'low contrast'], ['FAIL', 'state: screenshot', 'capture failed']]);
  });
});
