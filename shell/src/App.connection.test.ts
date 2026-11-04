import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const ui = vi.hoisted(() => ({ initial: {} as any, state: {} as any }));
vi.mock('./lib/bridge', () => ({ inTauri: false, isMock: false, call: vi.fn(), onCore: vi.fn(), shell: {} }));
// Server rendering reads a controlled current state; the real components and their copy remain.
vi.mock('./lib/store', async (original) => {
  const store = await original<typeof import('./lib/store')>();
  ui.initial = store.useStore.getState();
  return { ...store, useStore: Object.assign((selector: (state: any) => unknown) => selector(ui.state), store.useStore) };
});
import { App } from './App';

beforeEach(() => { ui.state = { ...ui.initial }; });

describe('startup connection feedback', () => {
  it('offers a real reconnect after automatic retries run out and stops claiming it is connecting', () => {
    ui.state = { ...ui.state, connectionFailed: true, state: { phase: 'error', message: '点声核心连接异常，请稍后重试' } };
    const html = renderToStaticMarkup(createElement(App));
    expect(html).toContain('自动重试已结束');
    expect(html).toContain('重新连接</button>');
    expect(html).toContain('请从系统托盘退出点声后重新打开');
    expect(html).not.toContain('正在连接点声核心…');
  });

  it('keeps waiting during automatic retries and offers restart only for a known exited core', () => {
    ui.state = { ...ui.state, state: { phase: 'error', message: '点声核心连接异常，正在重试…' } };
    let html = renderToStaticMarkup(createElement(App));
    expect(html).toContain('正在连接点声核心…');
    expect(html).not.toContain('重新连接</button>');
    ui.state = { ...ui.state, coreDown: '点声核心已退出', coreRestarting: false };
    html = renderToStaticMarkup(createElement(App));
    expect(html).toContain('重新启动核心</button>');
    expect(html).not.toContain('正在连接点声核心…');
  });
});
