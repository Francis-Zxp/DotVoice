import { MotionGlobalConfig } from 'motion/react';

/** The most frames a page just awake is given: what leaves, what follows it, its entrance, the result. */
const FRAMES = 5;
/** ms: no word about the picture until then - the window need not wait any longer. */
const PRESENTED_WITHIN = 250;

interface Page {
  readonly hidden: boolean;
  addEventListener(type: 'visibilitychange', listener: () => void): void;
  removeEventListener(type: 'visibilitychange', listener: () => void): void;
  getAnimations?(): Animation[];
}

/** To its end, unless it has none (a spinner). Whether there was anything to end. */
function finish(animation: Animation): boolean {
  try {
    if (animation.effect?.getComputedTiming().endTime === Infinity) return false;
    animation.finish();
    return true;
  } catch { return false; /* It ended, or its element went, in between. */ }
}

/** `on` with every change of the page's content. */
function watchDocument(on: () => void): () => void {
  const observer = new MutationObserver(on);
  observer.observe(document, { subtree: true, childList: true, characterData: true, attributes: true });
  return () => observer.disconnect();
}

/** `then` once the page as it is now is on the screen (were the window shown). Frames do not tell:
    after a rest the graphics side paints everything anew, and shows the picture from before for up
    to 150 ms more. Element timing does: its entry for a new piece of text - here a point in the
    window's rounded-off corner - comes when the picture that holds it has been presented. */
function whenPresented(then: () => void) {
  const mark = document.createElement('i');
  mark.textContent = '.';
  mark.style.cssText = 'position:fixed;left:0;top:0;font-size:2px;line-height:1;opacity:.01;pointer-events:none';
  mark.setAttribute('elementtiming', 'rest');
  mark.setAttribute('aria-hidden', 'true');
  let limit = 0;
  const done = () => { observer.disconnect(); clearTimeout(limit); mark.remove(); then(); };
  const observer = new PerformanceObserver(done);
  observer.observe({ type: 'element' });
  limit = window.setTimeout(done, PRESENTED_WITHIN);
  document.body.append(mark);
}

/* In the tray the window's web view draws nothing (rest.rs), while the page goes on hearing every
   event. Awake again it is still unseen: what changed meanwhile takes its final look here, without
   the animations it would only start now. A whole frame without a change says that it has; once that
   is presented the shell shows the window - complete at once, as when nothing rested. */
export function installRest(drawn: () => void, page: Page = document,
  frame: (step: () => void) => unknown = requestAnimationFrame, watch = watchDocument, presented = whenPresented): () => void {
  let turn = 0;
  let unwatch = () => {};
  const change = () => {
    const mine = ++turn;
    unwatch(); unwatch = () => {};
    MotionGlobalConfig.skipAnimations = true;
    if (page.hidden) return;
    let frames = 0, changed = false;
    unwatch = watch(() => { changed = true; });
    const step = () => {
      if (mine !== turn) return;
      const ended = (page.getAnimations?.() ?? []).map(finish).some(Boolean);
      const still = !changed && !ended;
      changed = false;
      if (++frames < 2 || (!still && frames < FRAMES)) { frame(step); return; }
      unwatch(); unwatch = () => {};
      presented(() => {
        if (mine !== turn) return;
        MotionGlobalConfig.skipAnimations = false;
        drawn();
      });
    };
    frame(step);
  };
  page.addEventListener('visibilitychange', change);
  return () => {
    turn++;
    unwatch();
    MotionGlobalConfig.skipAnimations = false;
    page.removeEventListener('visibilitychange', change);
  };
}
