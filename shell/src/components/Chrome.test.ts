import { expect, it, vi } from 'vitest';

const resize = vi.hoisted(() => ({
  effect: () => () => {},
  listen: vi.fn<() => Promise<() => void>>(),
}));
vi.mock('react', async (original) => ({
  ...await original<typeof import('react')>(),
  useEffect: (effect: typeof resize.effect) => { resize.effect = effect; },
  useState: (value: unknown) => [value, vi.fn()],
}));
vi.mock('@tauri-apps/api/window', () => ({
  getCurrentWindow: () => ({ isMaximized: async () => false, onResized: resize.listen }),
}));
vi.mock('../lib/bridge', () => ({ inTauri: true, isMock: false, shell: {} }));
import { TitleBar } from './Chrome';

it.each([true, false])('unsubscribes once when unmount precedes registration: %s', async (unmountFirst) => {
  let register!: (stop: () => void) => void;
  const stop = vi.fn();
  resize.listen.mockReturnValue(new Promise(resolve => { register = resolve; }));
  TitleBar();
  const cleanup = resize.effect();
  if (unmountFirst) cleanup();
  register(stop);
  await Promise.resolve();
  if (!unmountFirst) {
    expect(stop).not.toHaveBeenCalled();
    cleanup();
  }
  expect(stop).toHaveBeenCalledTimes(1);
});
