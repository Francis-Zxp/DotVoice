import type { OverlayAnchor } from '../lib/types';

export const ANCHORS: { value: OverlayAnchor; label: string; x: number; y: number }[] = [
  { value: 'top-left', label: '左上角', x: 0, y: 0 },
  { value: 'top-center', label: '顶部居中', x: .5, y: 0 },
  { value: 'top-right', label: '右上角', x: 1, y: 0 },
  { value: 'center-left', label: '左侧居中', x: 0, y: .5 },
  { value: 'center', label: '屏幕中央', x: .5, y: .5 },
  { value: 'center-right', label: '右侧居中', x: 1, y: .5 },
  { value: 'bottom-left', label: '左下角', x: 0, y: 1 },
  { value: 'bottom-center', label: '底部居中', x: .5, y: 1 },
  { value: 'bottom-right', label: '右下角', x: 1, y: 1 },
];

export function alignment(anchor: OverlayAnchor) {
  return ANCHORS.find(item => item.value === anchor) ?? ANCHORS[1];
}

/** Card and copied desktop pixels share the same untransformed CSS coordinates. */
export function cardPosition(anchor: OverlayAnchor, width: number, height: number, viewportWidth: number, viewportHeight: number) {
  const { x, y } = alignment(anchor);
  return { x: 12 + Math.max(0, viewportWidth - 24 - width) * x, y: 12 + Math.max(0, viewportHeight - 24 - height) * y };
}

/** Where a card at `point` samples the copied desktop once the window has `moved` (CSS px) since
    the copy was taken (a drag): the same spot on the screen - the desktop stayed, the window moved -
    kept inside the copy (`view`: its size), so the glass stays glass instead of an opaque pill. */
export function glassPoint(point: { x: number; y: number }, moved: { x: number; y: number }, card: { w: number; h: number }, view: { w: number; h: number }) {
  const within = (value: number, max: number) => Math.min(Math.max(0, max), Math.max(0, value));
  return { x: within(point.x + moved.x, view.w - card.w), y: within(point.y + moved.y, view.h - card.h) };
}

/** How far (CSS px) the window has moved since the desktop behind it was copied at `origin`
    (physical px, like the window's moves); nothing known: not moved. */
export function movedSince(origin: { x: number; y: number } | null | undefined, now: { x: number; y: number } | null, scale: number) {
  if (!origin || !now || !(scale > 0)) return { x: 0, y: 0 };
  return { x: (now.x - origin.x) / scale, y: (now.y - origin.y) / scale };
}
