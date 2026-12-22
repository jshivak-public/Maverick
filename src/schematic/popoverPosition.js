export function computeAnchoredPopoverPosition(
  anchorRect,
  {
    viewportWidth,
    viewportHeight,
    preferredWidth = 220,
    minWidth = 176,
    menuHeight = 92,
    padding = 10,
    gap = 6,
  } = {},
) {
  const safeViewportWidth = Math.max(1, Number(viewportWidth) || 1);
  const safeViewportHeight = Math.max(1, Number(viewportHeight) || 1);
  const rect = anchorRect && typeof anchorRect === "object" ? anchorRect : {};
  const leftEdge = Number(rect.left) || 0;
  const rightEdge = Number(rect.right) || leftEdge;
  const topEdge = Number(rect.top) || 0;
  const bottomEdge = Number(rect.bottom) || topEdge;
  const availableWidth = Math.max(1, safeViewportWidth - padding * 2);
  const width = availableWidth < minWidth ? availableWidth : Math.min(preferredWidth, availableWidth);
  const clampedHeight = Math.min(Math.max(1, menuHeight), Math.max(1, safeViewportHeight - padding * 2));
  const roomBelow = safeViewportHeight - bottomEdge - padding;
  const roomAbove = topEdge - padding;
  const placeAbove = roomBelow < clampedHeight && roomAbove > roomBelow;
  const preferredTop = placeAbove ? topEdge - clampedHeight - gap : bottomEdge + gap;
  const top = Math.min(
    Math.max(padding, preferredTop),
    Math.max(padding, safeViewportHeight - clampedHeight - padding),
  );
  const preferredLeft = rightEdge - width;
  const left = Math.min(
    Math.max(padding, preferredLeft),
    Math.max(padding, safeViewportWidth - width - padding),
  );
  return { left, top, width, placement: placeAbove ? "top" : "bottom" };
}
