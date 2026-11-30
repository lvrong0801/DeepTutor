export interface AIChatLayout {
  dock: "overlay" | "split";
  panelWidth: number;
  contentMargin: number;
}

export const MIN_CHAT_WIDTH = 360;
export const MAX_CHAT_WIDTH = 640;
export const MIN_WORK_WIDTH = 640;
const MIN_SPLIT_WIDTH = MIN_WORK_WIDTH + MIN_CHAT_WIDTH;

/** Measure embedded work area, not the monitor: all values are CSS pixels. */
export function resolveAIChatLayout(
  containerWidth: number,
  layout: "overlay" | "split",
  requestedWidth: number,
  viewportWidth: number,
): AIChatLayout {
  const preferredWidth = Number.isFinite(requestedWidth)
    ? Math.max(MIN_CHAT_WIDTH, requestedWidth)
    : MAX_CHAT_WIDTH;
  if (layout === "split" && containerWidth >= MIN_SPLIT_WIDTH) {
    const panelWidth = Math.min(
      preferredWidth,
      MAX_CHAT_WIDTH,
      containerWidth - MIN_WORK_WIDTH,
    );
    return { dock: "split", panelWidth, contentMargin: panelWidth };
  }
  // At laptop widths the assistant must not collapse the folder/list column.
  // It floats over a bounded right-side area; the content itself is never resized.
  const panelWidth = Math.min(
    preferredWidth,
    MAX_CHAT_WIDTH,
    Math.max(240, containerWidth * 0.55),
    Math.max(240, viewportWidth - 24),
  );
  return { dock: "overlay", panelWidth: Math.round(panelWidth), contentMargin: 0 };
}
