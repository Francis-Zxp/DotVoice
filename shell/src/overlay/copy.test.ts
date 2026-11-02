import { describe, expect, it } from 'vitest';
import { coreExitChip, splitHint } from './copy';

// 11.5 px CJK text is about one em per character: 11.5 px each (ASCII counts the same here).
const width = (s: string) => Array.from(s).length * 11.5;

describe('long chip hints (B15)', () => {
  it('keep a short hint on one line', () => {
    expect(splitHint('本段已取消，没有输入也没有保存', width)).toEqual({ hint: '本段已取消，没有输入也没有保存' });
    expect(splitHint('', width)).toEqual({ hint: '' });
  });

  it('give the outcome after the last break a line of its own instead of cutting it off', () => {
    expect(splitHint('网络太慢，豆包语音在 90 秒内没能完成识别，本段已取消', width))
      .toEqual({ hint: '网络太慢，豆包语音在 90 秒内没能完成识别', detail: '本段已取消' });
    expect(splitHint('OpenLess 识别服务未能完成本段，请查看其识别设置或历史记录', width))
      .toEqual({ hint: 'OpenLess 识别服务未能完成本段', detail: '请查看其识别设置或历史记录' });
  });

  it('without a usable break, split where the line is full', () => {
    const text = '一'.repeat(40);
    const out = splitHint(text, width);
    expect(width(out.hint)).toBeLessThanOrEqual(342);
    expect(out.hint + (out.detail ?? '')).toBe(text);
  });
});

describe('a core that exited mid-session', () => {
  it('says the core\'s own reason when the shell passes one on, and that the recording did not finish', () => {
    expect(coreExitChip({ code: 3, restarting: false, message: '另一个点声核心正在运行' })).toBe('另一个点声核心正在运行，本段未完成');
    expect(coreExitChip({ code: 1, restarting: true, message: '点声核心意外退出，正在自动重启…' })).toBe('点声核心意外退出，本段未完成，正在自动重启');
    expect(coreExitChip({ code: 1, restarting: false, message: '点声核心已退出' })).toBe('点声核心已退出，本段未完成');
    // An older shell sends no message.
    expect(coreExitChip({ code: 1, restarting: true })).toBe('点声核心意外退出，本段未完成，正在自动重启');
    expect(coreExitChip(null)).toBe('点声核心已退出，本段未完成');
  });
});
