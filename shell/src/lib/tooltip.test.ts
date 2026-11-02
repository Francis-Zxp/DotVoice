import { describe, expect, it } from 'vitest';
import { tipPosition } from './tooltip';

describe('tooltip placement', () => {
  const viewport = { width: 880, height: 620 };
  const size = { width: 300, height: 160 };

  it('uses the measured height and flips below a trigger near the top', () => {
    expect(tipPosition({ left: 300, top: 18, bottom: 34, width: 16 }, size, viewport, 'top'))
      .toEqual({ left: 158, top: 42, side: 'bottom' });
  });

  it('keeps the preferred side when the measured tooltip fits', () => {
    expect(tipPosition({ left: 300, top: 210, bottom: 226, width: 16 }, size, viewport, 'top'))
      .toEqual({ left: 158, top: 42, side: 'top' });
  });

  it('flips an overflowing bottom tooltip above its trigger', () => {
    expect(tipPosition({ left: 300, top: 560, bottom: 576, width: 16 }, size, viewport, 'bottom'))
      .toEqual({ left: 158, top: 392, side: 'top' });
  });

  it.each([0, 860])('clamps a full-width tooltip at horizontal edge %s', (left) => {
    const position = tipPosition({ left, top: 210, bottom: 226, width: 16 }, size, viewport, 'top');
    expect(position.left).toBeGreaterThanOrEqual(8);
    expect(position.left + size.width).toBeLessThanOrEqual(viewport.width - 8);
  });

  it('keeps a viewport-height tooltip inside when neither side has enough room', () => {
    const tall = { width: 300, height: viewport.height - 16 };
    const position = tipPosition({ left: 300, top: 300, bottom: 316, width: 16 }, tall, viewport, 'top');
    expect(position.top).toBe(8);
    expect(position.top + tall.height).toBe(viewport.height - 8);
  });
});
