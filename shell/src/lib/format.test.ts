import { describe, expect, it } from 'vitest';
import { ago, bindingDetail, duration, longDuration, when } from './format';

const at = (y: number, m: number, d: number, h = 9, min = 5) => new Date(y, m - 1, d, h, min).getTime();

describe('when', () => {
  const now = at(2026, 10, 8, 12, 0);
  it('names today and yesterday with the time', () => {
    expect(when(at(2026, 10, 8, 8, 3) / 1000, now)).toBe('今天 08:03');
    expect(when(at(2026, 10, 7, 23, 12) / 1000, now)).toBe('昨天 23:12');
  });
  it('uses month and day within the year, the full date before it', () => {
    expect(when(at(2026, 10, 5, 23, 19) / 1000, now)).toBe('10月5日 23:19');
    expect(when(at(2025, 3, 1) / 1000, now)).toBe('2025年3月1日');
  });
});

describe('duration', () => {
  it('never shows 60 seconds after rounding', () => {
    expect(duration(59.4)).toBe('59 秒');
    expect(duration(59.6)).toBe('1 分 0 秒');
    expect(duration(119.6)).toBe('2 分 0 秒');
    expect(duration(3599.5)).toBe('1 小时 0 分');
  });
  it('keeps the other ranges unchanged', () => {
    expect(duration(4.26)).toBe('4.3 秒');
    expect(duration(75.2)).toBe('1 分 15 秒');
    expect(duration(3725)).toBe('1 小时 2 分');
    expect(duration(null)).toBe('—');
  });
});

/* Real figures (2026-12-25): a pen unused for weeks showed "1991 小时…" in a tile 96 px wide. */
describe('longDuration', () => {
  const H = 3600;
  it('reads as before up to 100 hours', () => {
    for (const seconds of [4.26, 75.2, 3725, 62.4 * H, 99.99 * H]) {
      expect(longDuration(seconds)).toBe(duration(seconds));
      expect(longDuration(seconds, true)).toBe(duration(seconds));
    }
  });
  it('turns to days, written as the past cycles are, or to whole hours', () => {
    expect(longDuration(1991.5 * H, true)).toBe('83.0 天');
    expect(longDuration(100 * H, true)).toBe('4.2 天');
    expect(longDuration(1234.5 * H)).toBe('1234 小时');
    expect(longDuration(359999.6)).toBe('100 小时');
  });
});

/* A learned key is named by its code: "自定义 72 · 72" said it twice. */
describe('bindingDetail', () => {
  const vendor = (label: string, ...fire: string[]) => ({ source: 'vendor', fire, label });
  it('names a shipped key and its code', () => {
    expect(bindingDetail(vendor('音量 + ⑨', '78'))).toBe('音量 + ⑨ · 78');
    expect(bindingDetail(vendor('短按翻译键 ⑦', '7a', '7b'))).toBe('短按翻译键 ⑦ · 7A · 7B');
  });
  it('says the code of a learned key once', () => {
    expect(bindingDetail(vendor('自定义 72', '72'))).toBe('自定义 72');
    expect(bindingDetail(vendor('自定义 7A/7B', '7a', '7b'))).toBe('自定义 7A/7B');
    expect(bindingDetail({ source: 'keyboard', vk: [0x42], label: '键盘 VK 42' })).toBe('键盘 VK 42');
  });
  it('falls back to the code alone, or to 未绑定', () => {
    expect(bindingDetail(vendor('', '72'))).toBe('72');
    expect(bindingDetail(undefined)).toBe('未绑定');
  });
});

describe('ago', () => {
  it('never rounds up into the next unit (60 分钟前, 24 小时前)', () => {
    const said = (s: number) => ago(0, s);
    expect([44, 45, 119, 3599, 3600, 86399, 86400, 2 * 86400 - 1].map(said))
      .toEqual(['刚刚', '1 分钟前', '1 分钟前', '59 分钟前', '1 小时前', '23 小时前', '1 天前', '1 天前']);
  });
});
