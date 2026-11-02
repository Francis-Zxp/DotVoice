import { describe, expect, it } from 'vitest';
import { cardPosition, glassPoint, movedSince } from './layout';

describe('copied desktop under a dragged card (B12)', () => {
  const view = { w: 500, h: 580 }, card = { w: 360, h: 54 };
  const point = cardPosition('top-center', card.w, card.h, view.w, view.h);

  it('samples the same screen spot after the window moved, instead of dropping the glass', () => {
    expect(point).toEqual({ x: 70, y: 12 });
    // Not moved: where the card is.
    expect(glassPoint(point, { x: 0, y: 0 }, card, view)).toEqual(point);
    // Dragged 40 px right and 100 px down: the copy's pixels 40 / 100 px further on.
    expect(glassPoint(point, { x: 40, y: 100 }, card, view)).toEqual({ x: 110, y: 112 });
    // Dragged further than the copy reaches: kept inside it (stale glass, never past its edge).
    expect(glassPoint(point, { x: -300, y: -40 }, card, view)).toEqual({ x: 0, y: 0 });
    expect(glassPoint(point, { x: 900, y: 900 }, card, view)).toEqual({ x: 140, y: 526 });
  });

  it('measures the move in CSS px from where the window was when its desktop was copied', () => {
    // Physical px at 150 %: 60 physical = 40 CSS px.
    expect(movedSince({ x: 1000, y: 200 }, { x: 1060, y: 50 }, 1.5)).toEqual({ x: 40, y: -100 });
    // Nothing known yet (no move since, or a copy without its window position): not moved.
    expect(movedSince({ x: 1000, y: 200 }, null, 1.5)).toEqual({ x: 0, y: 0 });
    expect(movedSince(null, { x: 1060, y: 50 }, 1.5)).toEqual({ x: 0, y: 0 });
    expect(movedSince({ x: 1, y: 1 }, { x: 2, y: 2 }, 0)).toEqual({ x: 0, y: 0 });
  });
});
