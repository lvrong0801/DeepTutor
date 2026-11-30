import { useCallback, useEffect, useRef, useState } from "react";

export interface AIChatViewport {
  width: number;
  height: number;
}

export function resolveAIChatWidth(saved: number, viewportWidth: number) {
  const max = Math.min(880, viewportWidth - 16);
  return Math.max(280, Math.min(Number.isFinite(saved) ? saved : 560, max));
}

/** Opt into docked mode only when the workbench retains a useful desktop column. */
export function useAIChatViewport(ref: { current: HTMLElement | null }, window: Window) {
  const [width, setWidth] = useState(() => resolveAIChatWidth(Number(localStorage.getItem("ai-chat:panel-width")) || 560, window.innerWidth));
  const [canSplit, setCanSplit] = useState(false);
  const frame = useRef(0);
  const update = useCallback(() => {
    if (frame.current) cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      setWidth(current => resolveAIChatWidth(current, window.innerWidth));
      setCanSplit((ref.current?.getBoundingClientRect().width ?? 0) >= 780);
    });
  }, [ref, window]);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(update);
    observer.observe(ref.current);
    window.addEventListener("resize", update);
    update();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", update);
      if (frame.current) cancelAnimationFrame(frame.current);
    };
  }, [ref, update, window]);
  return { width, canSplit };
}
