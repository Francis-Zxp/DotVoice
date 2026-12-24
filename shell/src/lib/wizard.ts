/* Setup wizard plumbing kept free of React, so it can be tested on its own.

   While the wizard is open every ⑥ press is a test and step 1 keeps the pen's microphone
   open for its level meter. Both are leases the core lets lapse (90 s / 20 s) unless the
   page renews them. A wizard left open behind other windows, or in a main window hidden to
   the tray (the page stays mounted), must not keep renewing them: every dictation would
   become a test and the microphone would stay open. So a lease is renewed only while the
   window is shown and focused, and given back the moment that stops. */
import type { DeviceId } from './types';
import { VOLC_RESOURCES } from './engine';

export interface WindowPresence {
  /** The window is shown and has the focus. */
  active(): boolean;
  /** Call `listener` whenever that may have changed; returns the unsubscribe. */
  subscribe(listener: () => void): () => void;
}

export interface Timers {
  setInterval(handler: () => void, ms: number): number;
  clearInterval(id: number): void;
}

/** The real window: visible (not minimised / hidden to the tray) and focused. */
export function windowPresence(doc: Document = document, win: Window = window): WindowPresence {
  return {
    active: () => !doc.hidden && doc.hasFocus(),
    subscribe(listener) {
      doc.addEventListener('visibilitychange', listener);
      win.addEventListener('focus', listener);
      win.addEventListener('blur', listener);
      return () => {
        doc.removeEventListener('visibilitychange', listener);
        win.removeEventListener('focus', listener);
        win.removeEventListener('blur', listener);
      };
    },
  };
}

/** Calls `on` at once and every `every` ms while the window is active, and `off` as soon as
    it is hidden or loses focus - and when the returned stop function runs (unmount). */
export function renewWhileActive(presence: WindowPresence, on: () => void, off: () => void, every: number,
  timers: Timers = window): () => void {
  let timer: number | null = null;
  let leased = false;
  const sync = () => {
    if (presence.active()) {
      if (timer === null) {
        leased = true;
        on();
        timer = timers.setInterval(on, every);
      }
    } else if (timer !== null || leased) {
      if (timer !== null) timers.clearInterval(timer);
      timer = null;
      leased = false;
      off();
    }
  };
  const unsubscribe = presence.subscribe(sync);
  sync();
  return () => {
    unsubscribe();
    if (timer !== null) timers.clearInterval(timer);
    timer = null;
    leased = false;
    off();
  };
}

/** Tab inside the dialog: the index to move the focus to (wrapping at both ends, pulling it
    back in from outside), or -1 to leave the browser's own move alone. */
export function trapTab(current: number, count: number, back: boolean): number {
  if (count === 0) return -1;
  if (current < 0) return back ? count - 1 : 0;
  if (back && current === 0) return count - 1;
  if (!back && current === count - 1) return 0;
  return -1;
}

export type CloseStep = 'close' | 'confirm' | 'ignore';

/** Esc pressed inside a text field that keeps it (the 试一句 box, a typed setting). An API-key
    field is not one: empty, Esc closes the wizard; holding an unsaved key, closing asks first
    (closeStep's `unsaved`); a field that used Esc itself prevents its default (B28). */
export function escapeInField(target: { closest?: (selector: string) => unknown } | null | undefined): boolean {
  return !!target?.closest?.('input, textarea') && !target.closest!('.secret');
}

/** What Esc (or 稍后再说) does. `typing`: Esc pressed inside a text field (the field handles it);
    `unsaved`: an API key was typed or pasted but not saved - closing would throw it away, so
    the first attempt only asks; `confirming`: that question is on screen already. */
export function closeStep({ typing, unsaved, confirming }: { typing: boolean; unsaved: boolean; confirming: boolean }): CloseStep {
  if (typing) return 'ignore';
  if (unsaved && !confirming) return 'confirm';
  return 'close';
}

/** The hotkey patch for picking dictation app `profile`. A shortcut re-recorded in settings
    belongs to its app: kept when the same app is picked again, cleared (the app's default) on
    a change - the same rule as the app picker in settings. */
export function hotkeyChoice(current: { profile: string }, profile: string): { profile: string; keys?: string } {
  return profile === current.profile ? { profile } : { profile, keys: '' };
}

export function volcResourceChoice(resourceId: string) {
  const options = VOLC_RESOURCES.map((r) => ({ value: r.id as string, label: r.label as string }));
  if (!options.some((option) => option.value === resourceId)) options.push({ value: resourceId, label: '当前：自定义资源 ID' });
  return {
    value: resourceId,
    options,
  };
}

/** Any secret field in `root` holding text that was never saved. */
export function hasUnsavedSecret(root: ParentNode | null | undefined): boolean {
  if (!root) return false;
  // A field saving its key (left for 测试连接 or another step: SecretField saves on blur) loses nothing.
  return [...root.querySelectorAll<HTMLInputElement>('.secret:not([data-saving]) input')].some((input) => input.value.trim() !== '');
}

/** The test box in 试一句 (another dictation app types into it): did this round add text?
    `before` is the box as the round began; text typed or left over from an earlier round
    is no proof that the app typed. */
export function typedThisRound(typed: string, before: string): boolean {
  return typed.trim() !== '' && typed !== before;
}

/** The key cheat sheet (完成) for the pens plugged in (B25): one model's own keys, or with both
    receivers both pens' keys - the PV60's voice key right after ⑥, its items named after it. */
export function cheatSheet<T extends { title: string }>(pen: DeviceId | 'both', baseus: T[], pv60: T[]): T[] {
  if (pen !== 'both') return pen === 'pv60' ? pv60 : baseus;
  const [talk, ...rest] = pv60.map((item) => ({ ...item, title: `${item.title} · PV60` }));
  return [...baseus.slice(0, 1), ...(talk ? [talk] : []), ...baseus.slice(1), ...rest];
}

/** 试一句's wording by how a recording ends: the PV60 in 单击切换 is pressed once more; held
    keys are let go (the Baseus ⑥ also takes a short press). `pen`: the pen that records, or the
    pens plugged in ('both': both keys are named, and only "结束" for how either one ends).
    `label`: the engine's name. */
export function tryWords(pen: DeviceId | 'both', mode: 'hold' | 'toggle', label: string) {
  if (pen === 'both') {
    return {
      key: '⑥ 或语音键',
      begin: '按 ⑥ 或语音键 说一句话',
      paused: '启用后按 ⑥ 或语音键 说一句话。',
      listening: '说完松开 ⑥，或再按一下语音键。',
      external: `结束后，${label} 会把文字输入到下面的框里。`,
      local: '结束后结果显示在这里，不会输入到别的窗口。',
      ended: '结束后',
    };
  }
  const pv60 = pen === 'pv60';
  const key = pv60 ? '语音键' : '⑥';
  const tap = pv60 && mode === 'toggle';
  const begin = `${tap ? '按一下' : '按住'} ${key} 说一句话`;
  return {
    key,
    begin,
    paused: `启用后${begin}。`,
    listening: tap ? `说完再按一下 ${key}。` : pv60 ? `说完松开 ${key}。` : `说完松开 ${key}（短按开始的话，再按一下）。`,
    external: tap ? `再按一下结束，${label} 会把文字输入到下面的框里。` : `松开后，${label} 会把文字输入到下面的框里。`,
    local: tap ? '再按一下结束，结果显示在这里，不会输入到别的窗口。' : '松开后结果显示在这里，不会输入到别的窗口。',
    ended: tap ? '结束后' : '松开后',
  };
}
