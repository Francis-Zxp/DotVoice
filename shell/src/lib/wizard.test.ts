import { describe, expect, it } from 'vitest';
import { cheatSheet, closeStep, escapeInField, hotkeyChoice, renewWhileActive, trapTab, tryWords, typedThisRound, volcResourceChoice, type Timers, type WindowPresence } from './wizard';
import { VOLC_RESOURCES } from './engine';

/* A window that can be shown / hidden / focused by the test, and timers it can advance. */
function fakeWindow(active = true) {
  let state = active;
  const listeners = new Set<() => void>();
  const presence: WindowPresence = {
    active: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
  return {
    presence,
    set(next: boolean) {
      state = next;
      listeners.forEach((l) => l());
    },
    listeners,
  };
}

function fakeTimers() {
  let next = 1;
  const intervals = new Map<number, { handler: () => void; ms: number; left: number }>();
  const timers: Timers = {
    setInterval(handler, ms) {
      intervals.set(next, { handler, ms, left: ms });
      return next++;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
  };
  return {
    timers,
    intervals,
    advance(ms: number) {
      for (let t = 0; t < ms; t += 1000) {
        for (const entry of [...intervals.values()]) {
          entry.left -= 1000;
          if (entry.left <= 0) {
            entry.left += entry.ms;
            entry.handler();
          }
        }
      }
    },
  };
}

describe('wizard leases (test mode, microphone meter)', () => {
  it('renews only while the window is shown and focused, and gives the lease back at once', () => {
    const win = fakeWindow(true);
    const clock = fakeTimers();
    const calls: string[] = [];
    const stop = renewWhileActive(win.presence, () => calls.push('on'), () => calls.push('off'), 30000, clock.timers);
    expect(calls).toEqual(['on']);
    clock.advance(60000);
    expect(calls).toEqual(['on', 'on', 'on']);
    // Hidden to the tray, or another app in front: no more renewals, test mode off now.
    win.set(false);
    expect(calls.at(-1)).toBe('off');
    const count = calls.length;
    clock.advance(300000);
    expect(calls.length).toBe(count);
    expect(clock.intervals.size).toBe(0);
    win.set(false); // a second blur says nothing new
    expect(calls.length).toBe(count);
    // Back in front: renewed at once.
    win.set(true);
    expect(calls.at(-1)).toBe('on');
    stop();
    expect(calls.at(-1)).toBe('off');
    expect(win.listeners.size).toBe(0);
    expect(clock.intervals.size).toBe(0);
  });

  it('a wizard opened in a hidden window never takes the lease', () => {
    const win = fakeWindow(false);
    const clock = fakeTimers();
    const calls: string[] = [];
    const stop = renewWhileActive(win.presence, () => calls.push('on'), () => calls.push('off'), 8000, clock.timers);
    clock.advance(60000);
    expect(calls).toEqual([]);
    stop();
    expect(calls).toEqual(['off']); // unmount always hands it back (harmless when not held)
  });
});

describe('wizard dialog keys', () => {
  it('keeps Tab inside the dialog', () => {
    expect(trapTab(4, 5, false)).toBe(0);
    expect(trapTab(0, 5, true)).toBe(4);
    expect(trapTab(-1, 5, false)).toBe(0);
    expect(trapTab(-1, 5, true)).toBe(4);
    expect(trapTab(2, 5, false)).toBe(-1);
    expect(trapTab(2, 5, true)).toBe(-1);
    expect(trapTab(-1, 0, false)).toBe(-1);
  });

  it('asks before Esc throws away a pasted key that was not saved', () => {
    expect(closeStep({ typing: false, unsaved: false, confirming: false })).toBe('close');
    expect(closeStep({ typing: false, unsaved: true, confirming: false })).toBe('confirm');
    expect(closeStep({ typing: false, unsaved: true, confirming: true })).toBe('close');
    expect(closeStep({ typing: true, unsaved: true, confirming: false })).toBe('ignore');
  });
});

describe('wizard engine choice', () => {
  it('shows an unknown Doubao resource as the selected custom option', () => {
    const custom = 'volc.custom.resource';
    const choice = volcResourceChoice(custom);
    expect(choice.value).toBe(custom);
    expect(choice.options.find((option) => option.value === choice.value)?.label).toBe('当前：自定义资源 ID');
    expect(choice.options.filter((option) => option.value === custom)).toHaveLength(1);
  });

  it('keeps each Doubao preset selectable after a custom resource', () => {
    const custom = volcResourceChoice('volc.custom.resource');
    for (const preset of VOLC_RESOURCES) {
      expect(custom.options.find((option) => option.value === preset.id)?.label).toBe(preset.label);
      const choice = volcResourceChoice(preset.id);
      expect(choice.value).toBe(preset.id);
      expect(choice.options).toHaveLength(VOLC_RESOURCES.length);
    }
  });

  it('keeps a shortcut re-recorded in settings when the same dictation app is picked again', () => {
    // 闪电说 with Ctrl + Alt + Space while Doubao is the engine: the profile and keys stay saved.
    const current = { profile: 'shandianshuo', keys: 'ctrl+alt+space' };
    expect(hotkeyChoice(current, 'shandianshuo')).toEqual({ profile: 'shandianshuo' });
    // Another app: its own default shortcut, never the previous app's combo.
    expect(hotkeyChoice(current, 'typeless')).toEqual({ profile: 'typeless', keys: '' });
  });
});

describe('wizard 试一句 with another dictation app', () => {
  it('counts only text that appeared during this round as typed by the app', () => {
    expect(typedThisRound('', '')).toBe(false);
    expect(typedThisRound('今天下午开会', '')).toBe(true);
    // The first round's text left in the box, or words typed by hand before speaking: no proof.
    expect(typedThisRound('今天下午开会', '今天下午开会')).toBe(false);
    expect(typedThisRound('今天下午开会。明天见', '今天下午开会')).toBe(true);
    expect(typedThisRound('   ', '')).toBe(false);
  });
});

describe('wizard 试一句 wording', () => {
  it('keeps the Baseus wording and never says 按住 for the PV60 in 单击切换', () => {
    const baseus = tryWords('baseus', 'hold', '豆包语音');
    expect([baseus.begin, baseus.paused, baseus.listening, baseus.local]).toEqual([
      '按住 ⑥ 说一句话', '启用后按住 ⑥ 说一句话。', '说完松开 ⑥（短按开始的话，再按一下）。', '松开后结果显示在这里，不会输入到别的窗口。']);
    expect(tryWords('baseus', 'toggle', 'X').begin).toBe('按住 ⑥ 说一句话');  // the Baseus pen takes both
    const tap = tryWords('pv60', 'toggle', '闪电说');
    expect([tap.begin, tap.listening, tap.external, tap.ended]).toEqual([
      '按一下 语音键 说一句话', '说完再按一下 语音键。', '再按一下结束，闪电说 会把文字输入到下面的框里。', '结束后']);
    for (const text of Object.values(tap)) expect(text).not.toMatch(/按住|松开/);
    const hold = tryWords('pv60', 'hold', '豆包语音');
    expect([hold.begin, hold.listening]).toEqual(['按住 语音键 说一句话', '说完松开 语音键。']);
  });

  it('the cheat sheet lists the keys of the pens plugged in, both pens\' with both receivers (B25)', () => {
    const baseus = [{ key: '⑥', title: '说话' }, { key: '⑦', title: '模式 · 闪念笔记' }, { key: '⑤', title: '鼠标' }];
    const pv60 = [{ key: '语音键', title: '说话' }, { key: '其他键', title: '自定义' }];
    expect(cheatSheet('baseus', baseus, pv60)).toBe(baseus);
    expect(cheatSheet('pv60', baseus, pv60)).toBe(pv60);
    expect(cheatSheet('both', baseus, pv60)).toEqual([{ key: '⑥', title: '说话' }, { key: '语音键', title: '说话 · PV60' },
      { key: '⑦', title: '模式 · 闪念笔记' }, { key: '⑤', title: '鼠标' }, { key: '其他键', title: '自定义 · PV60' }]);
  });

  it('both pens plugged in: names both keys and says only "结束" for how either one ends (B25)', () => {
    const both = tryWords('both', 'toggle', '豆包语音');
    expect([both.key, both.begin, both.paused, both.local, both.ended]).toEqual([
      '⑥ 或语音键', '按 ⑥ 或语音键 说一句话', '启用后按 ⑥ 或语音键 说一句话。', '结束后结果显示在这里，不会输入到别的窗口。', '结束后']);
    expect(both.external).toBe('结束后，豆包语音 会把文字输入到下面的框里。');
    // Neither pen's gesture is promised for both: no 按住 / 按一下 alone, and both keys are named.
    for (const text of [both.begin, both.paused, both.listening]) expect(text).toMatch(/⑥.*语音键/);
    for (const text of [both.begin, both.local, both.external, both.ended]) expect(text).not.toMatch(/按住|松开后|按一下 语音键 说/);
  });
});

describe('Esc in the wizard (B28)', () => {
  // A stand-in for an element: the selectors it sits inside.
  const at = (...inside: string[]) => ({ closest: (selector: string) => (selector.split(',').some((s) => inside.includes(s.trim())) ? {} : null) });
  it('an empty or unsaved API-key field does not keep Esc to itself; other text fields do', () => {
    expect(escapeInField(at('input', '.secret'))).toBe(false);
    expect(escapeInField(at('textarea'))).toBe(true);
    expect(escapeInField(at('input'))).toBe(true);
    expect(escapeInField(at('button'))).toBe(false);
    expect(escapeInField(null)).toBe(false);
    // So an empty key field closes, and a typed but unsaved key asks first.
    expect(closeStep({ typing: escapeInField(at('input', '.secret')), unsaved: false, confirming: false })).toBe('close');
    expect(closeStep({ typing: escapeInField(at('input', '.secret')), unsaved: true, confirming: false })).toBe('confirm');
  });
});
