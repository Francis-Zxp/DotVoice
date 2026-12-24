import { MotionGlobalConfig } from 'motion/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { installRest } from './rest';

/* A page the test can hide and change, and frames it hands out one at a time. */
function setup(animations: () => unknown[] = () => []) {
  const listeners = new Set<() => void>(), watchers = new Set<() => void>(), frames: (() => void)[] = [], drawn = vi.fn();
  const painting: (() => void)[] = [];
  const page = {
    hidden: false,
    addEventListener: (_: string, listener: () => void) => { listeners.add(listener); },
    removeEventListener: (_: string, listener: () => void) => { listeners.delete(listener); },
    getAnimations: () => animations() as Animation[],
  };
  const stop = installRest(drawn, page, (step) => frames.push(step), (on) => { watchers.add(on); return () => watchers.delete(on); },
    (then) => painting.push(then));
  return {
    drawn, frames, listeners, watchers, painting, stop,
    set(hidden: boolean) { page.hidden = hidden; listeners.forEach((l) => l()); },
    change() { watchers.forEach((w) => w()); },
    /** One frame: everything asked for before it, painted at once unless the test is slow. */
    frame(slow = false) { frames.splice(0).forEach((step) => step()); if (!slow) painting.splice(0).forEach((then) => then()); },
  };
}
const animation = (endTime: number, finish = vi.fn()) => ({ effect: { getComputedTiming: () => ({ endTime }) }, finish });

afterEach(() => { MotionGlobalConfig.skipAnimations = false; });

describe('a page whose window rests in the tray', () => {
  it('skips animations until it has drawn, then says so once', () => {
    const page = setup();
    page.set(true);
    expect(MotionGlobalConfig.skipAnimations).toBe(true);
    expect(page.frames).toHaveLength(0);
    page.set(false);
    page.frame();   // draws what is true now
    expect(page.drawn).not.toHaveBeenCalled();
    expect(MotionGlobalConfig.skipAnimations).toBe(true);
    page.frame();   // and nothing moved since
    expect(page.drawn).toHaveBeenCalledTimes(1);
    expect(MotionGlobalConfig.skipAnimations).toBe(false);
    expect(page.watchers.size).toBe(0);
    page.frame();
    expect(page.drawn).toHaveBeenCalledTimes(1);
  });

  it('answers only when that picture is painted, and not at all once the window closed again', () => {
    const page = setup();
    page.set(true); page.set(false);
    page.frame(true); page.frame(true);
    expect(page.painting).toHaveLength(1);
    expect(page.drawn).not.toHaveBeenCalled();
    expect(MotionGlobalConfig.skipAnimations).toBe(true);   // what comes now is not seen moving either
    page.set(true);
    page.painting.splice(0).forEach((then) => then());
    expect(page.drawn).not.toHaveBeenCalled();
    page.set(false); page.frame(true); page.frame(true);
    page.painting.splice(0).forEach((then) => then());
    expect(page.drawn).toHaveBeenCalledTimes(1);
    expect(MotionGlobalConfig.skipAnimations).toBe(false);
  });

  it('waits for a frame without a change, but not for ever', () => {
    const page = setup();
    page.set(true); page.set(false);
    page.frame(); page.change(); page.frame(); page.change(); page.frame();
    expect(page.drawn).not.toHaveBeenCalled();
    page.frame();
    expect(page.drawn).toHaveBeenCalledTimes(1);
    // A page that changes all the time (a meter): the fifth frame is as good as any.
    page.set(true); page.set(false);
    for (let i = 0; i < 4; i++) { page.change(); page.frame(); }
    expect(page.drawn).toHaveBeenCalledTimes(1);
    page.change(); page.frame();
    expect(page.drawn).toHaveBeenCalledTimes(2);
  });

  it('ends what only starts now, and leaves an endless spinner alone', () => {
    const entrance = animation(300), spinner = animation(Infinity);
    const gone = animation(300, vi.fn(() => { throw new Error('InvalidStateError'); }));
    let running: unknown[] = [gone, entrance, spinner];
    const page = setup(() => running);
    page.set(true); page.set(false); page.frame(); page.frame();
    expect(entrance.finish).toHaveBeenCalled();
    expect(spinner.finish).not.toHaveBeenCalled();
    expect(page.drawn).not.toHaveBeenCalled();   // its last frame is still to be drawn
    running = [spinner];
    page.frame();
    expect(page.drawn).toHaveBeenCalledTimes(1);
  });

  it('does not answer for a window closed again, only for the last opening', () => {
    const page = setup();
    page.set(true); page.set(false); page.frame();
    page.set(true);
    expect(page.watchers.size).toBe(0);
    page.frame(); page.frame();
    expect(page.drawn).not.toHaveBeenCalled();
    expect(MotionGlobalConfig.skipAnimations).toBe(true);
    page.set(false);
    page.frame(); page.frame();
    expect(page.drawn).toHaveBeenCalledTimes(1);
  });

  it('is undone completely', () => {
    const page = setup();
    page.set(true); page.set(false); page.stop();
    expect(MotionGlobalConfig.skipAnimations).toBe(false);
    expect(page.listeners.size + page.watchers.size).toBe(0);
    page.frame();
    expect(page.drawn).not.toHaveBeenCalled();
  });
});
