import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { ProbeEvent } from '../lib/types';
import { openSettingsGroup, SettingsPage, type SettingsGroup } from './SettingsPage';

const hooks = vi.hoisted(() => ({ slots: [] as any[], cursor: 0 }));
const core = vi.hoisted(() => ({
  state: { prefs: {}, engine: {}, coreStarts: 1, learn: null as null | { status: string }, probe: [] as ProbeEvent[] },
  act: vi.fn(async (_method: string) => true),
  call: vi.fn(async (_method: string) => true),
}));
vi.mock('../lib/store', () => ({
  act: core.act,
  useStore: Object.assign((select: (state: typeof core.state) => unknown) => select(core.state), {
    setState: (patch: Partial<typeof core.state>) => Object.assign(core.state, patch),
  }),
}));
vi.mock('../lib/bridge', () => ({ call: core.call, shell: {}, onCore: vi.fn() }));
vi.mock('../components/ui', async (original) => ({
  ...await original<typeof import('../components/ui')>(), useReducedMotion: () => false, useModalFocus: () => {},
}));
vi.mock('react', async (original) => ({
  ...await original<typeof import('react')>(),
  useState: (initial: unknown) => {
    const slots = hooks.slots, index = hooks.cursor++;
    if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
    return [slots[index], (value: unknown) => { slots[index] = value; }];
  },
  useRef: (value: unknown) => hooks.slots[hooks.cursor++] ??= { current: value },
  useEffect: (effect: () => void | (() => void), deps: unknown[]) => {
    const index = hooks.cursor++, previous = hooks.slots[index];
    if (!previous || deps.some((dep, i) => !Object.is(dep, previous.deps[i]))) {
      previous?.cleanup?.();
      hooks.slots[index] = { deps, cleanup: effect() };
    }
  },
}));

function mount(render: (props: any) => ReactNode) {
  const slots: any[] = [];
  return (props = {}) => { hooks.slots = slots; hooks.cursor = 0; return render(props); };
}

function elements(node: ReactNode): ReactElement<any>[] {
  if (Array.isArray(node)) return node.flatMap(elements);
  if (!isValidElement<{ children?: ReactNode }>(node)) return [];
  return [node, ...elements(node.props.children)];
}

function child(node: ReactNode, name: string) {
  const element = elements(node).find(e => typeof e.type === 'function' && e.type.name === name);
  if (!element) throw new Error(`Missing ${name}`);
  return { render: element.type as (props: any) => ReactNode, props: element.props };
}

function card(group: SettingsGroup, name: string) {
  openSettingsGroup(group);
  return mount(child(mount(SettingsPage)(), name).render);
}

async function openDialog() {
  const bindings = card('pen', 'BindingsCard');
  const record = elements(bindings()).find(e => e.props.children === '录制')!;
  await record.props.onClick();
  const dialog = mount(child(bindings(), 'LearnDialog').render);
  const render = () => dialog(child(bindings(), 'LearnDialog').props);
  render();
  return render;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('window', Object.assign(new EventTarget(), { setTimeout, clearTimeout }));
  core.state.learn = null;
  core.state.probe = [];
  core.act.mockClear(); core.call.mockClear();
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

it('closes at the original 900 ms deadline across parent renders', async () => {
  const render = await openDialog();
  core.state.learn = { status: 'done' };
  render();
  vi.advanceTimersByTime(600);
  render();
  vi.advanceTimersByTime(299);
  expect(elements(render()).some(e => e.props.role === 'dialog')).toBe(true);
  vi.advanceTimersByTime(1);
  expect(elements(render()).some(e => e.props.role === 'dialog')).toBe(false);
});

it.each(['button', 'Escape'])('closes a saved binding via %s without cancelling it', async (source) => {
  const render = await openDialog();
  core.state.learn = { status: 'done' };
  const saved = render();
  if (source === 'button') {
    await elements(saved).find(e => e.props.children === '关闭')!.props.onClick();
  } else {
    window.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }));
    await Promise.resolve();
  }
  expect(core.act).not.toHaveBeenCalledWith('binding_cancel');
  expect(elements(render()).some(e => e.props.role === 'dialog')).toBe(false);
});

it('still cancels a binding while waiting for a pen press', async () => {
  const render = await openDialog();
  await elements(render()).find(e => e.props.children === '取消')!.props.onClick();
  expect(core.act).toHaveBeenCalledWith('binding_cancel');
  expect(elements(render()).some(e => e.props.role === 'dialog')).toBe(false);
});

it.each([['waiting', 1], ['done', 0]] as const)('leaves the page with a %s binding', async (status, calls) => {
  const render = await openDialog();
  core.state.learn = { status };
  render();
  for (const slot of hooks.slots) slot?.cleanup?.();
  expect(core.call.mock.calls).toEqual(calls ? [['binding_cancel']] : []);
});

it('gives identical probe packets distinct keys that survive prepending and truncating', async () => {
  const probe = card('general', 'ProbeCard');
  await elements(probe()).find(e => e.props.label === '按键探测')!.props.onChange(true);
  const packet = { interface: 'vendor', code: '7A', at: 500 };
  core.state.probe = Array.from({ length: 40 }, () => ({ ...packet }));
  const keys = () => elements(probe()).filter(e => e.props.className === 'flex gap-3').map(e => e.key);
  const before = keys();
  expect(new Set(before).size).toBe(40);
  core.state.probe = [{ ...packet }, ...core.state.probe.slice(0, 39)];
  const after = keys();
  expect(after.slice(1)).toEqual(before.slice(0, 39));
  expect(before).not.toContain(after[0]);
});

it('a restarted core is not waiting for the key: the dialog closes', async () => {
  const bindings = card('pen', 'BindingsCard');
  await elements(bindings()).find(e => e.props.children === '录制')!.props.onClick();
  expect(child(bindings(), 'LearnDialog').props.open).toBeTruthy();
  core.state.coreStarts++;
  bindings();
  expect(child(bindings(), 'LearnDialog').props.open).toBeNull();
});
