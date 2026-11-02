type Side = 'top' | 'bottom';

export function tipPosition(trigger: { left: number; top: number; bottom: number; width: number },
  size: { width: number; height: number }, viewport: { width: number; height: number }, side: Side) {
  const above = trigger.top - 8 - size.height, below = trigger.bottom + 8;
  const placedSide = side === 'top' ? (above < 8 ? 'bottom' : 'top') : (below + size.height > viewport.height - 8 ? 'top' : 'bottom');
  return {
    left: Math.max(8, Math.min(viewport.width - size.width - 8, trigger.left + trigger.width / 2 - size.width / 2)),
    top: Math.max(8, Math.min(viewport.height - size.height - 8, placedSide === 'top' ? above : below)),
    side: placedSide,
  };
}
