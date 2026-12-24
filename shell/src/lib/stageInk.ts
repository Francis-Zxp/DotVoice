export type Point = { x: number; y: number };
export type Ink = Point & { w: number };
type Stroke = { screen?: string; points: Ink[] };

export class StageInk {
  private screen?: string;
  // One entry per press of the drawing key: its segments, one per screen it crossed. Undo takes the
  // whole press back (until 0.14.12 it took one segment, and the stroke's part on the other screen stayed).
  private strokes: Stroke[][] = [];
  // A short press becomes undo on release, so none of its segments are final yet.
  private draft: Stroke[] = [];
  private lastInkAt = 0;

  get drawing() { return this.draft.length > 0; }
  get hasInk() { return this.strokes.length > 0; }

  selectScreen(screen?: string) {
    if (screen === this.screen) return false;
    this.screen = screen;
    if (this.drawing) this.draft.push({ screen, points: [] });
    return true;
  }

  private onScreen(strokes: Stroke[]) {
    return strokes.filter(s => s.screen === this.screen && s.points.length).map(s => s.points);
  }

  visible() { return this.onScreen(this.strokes.flat()); }
  visibleDraft() { return this.onScreen(this.draft); }

  start(point: Point | null, now: number) {
    if (this.drawing) return;
    this.draft.push({ screen: this.screen, points: [] });
    if (point) this.add(point, now);
  }

  add({ x, y }: Point, now: number) {
    const points = this.draft.at(-1)?.points;
    if (!points) return;
    const prev = points[points.length - 1];
    let w = 4.6;
    if (prev) {
      const d = Math.hypot(x - prev.x, y - prev.y);
      if (d < 1.2) return;
      const speed = d / Math.max(4, now - this.lastInkAt);
      const goal = Math.max(2.4, Math.min(6.4, 6.4 - speed * 1.7));
      w = prev.w + (goal - prev.w) * .32;
    }
    points.push({ x, y, w });
    this.lastInkAt = now;
  }

  end() {
    const visible = this.visibleDraft();
    const press = this.draft.filter(stroke => stroke.points.length);
    if (press.length) this.strokes.push(press);
    this.draft.length = 0;
    return visible;
  }

  /** Takes back the last press; true when part of it was on this screen (repaint it). */
  undo() {
    this.draft.length = 0;
    const removed = this.strokes.pop();
    return !!removed && removed.some(s => s.screen === this.screen);
  }

  clear() {
    const visible = this.strokes.some(press => press.some(s => s.screen === this.screen));
    this.draft.length = 0;
    this.strokes.length = 0;
    return visible;
  }
}
