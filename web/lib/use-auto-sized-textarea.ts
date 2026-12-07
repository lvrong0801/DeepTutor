/**
 * Auto-grow a controlled textarea so it fits its content from a single
 * line up to a fixed maximum, after which it scrolls. Sharing one hook
 * across composers keeps their sizing behavior identical — divergent
 * imperative implementations have previously caused subtle keystroke
 * bugs (e.g. height not shrinking after Backspace on a Shift+Enter
 * line).
 *
 * The reset uses ``height: auto`` (not a fixed minimum) so the browser
 * recomputes ``scrollHeight`` from the actual content rather than from
 * a stale clipped value — that was the source of the prior shrink bug.
 */

import { useCallback, useLayoutEffect, useRef, type RefObject } from "react";

export interface AutoSizedTextareaOptions {
  /** Minimum height in pixels (clamps ``scrollHeight`` from below). */
  min?: number;
  /** Maximum height in pixels; beyond this the textarea scrolls. */
  max?: number;
  /** Preserve a height chosen through the browser's native resize grip. */
  resizable?: boolean;
  /** Store only the chosen height, never the message text, when supplied. */
  storageKey?: string;
}

function storedHeight(storageKey: string): number | null {
  try {
    const height = Number(window.localStorage.getItem(storageKey));
    return Number.isFinite(height) && height > 0 ? height : null;
  } catch {
    // Private browsing or blocked Web Storage must not disable text input.
    return null;
  }
}

export function useAutoSizedTextarea(
  ref: RefObject<HTMLTextAreaElement | null>,
  value: string,
  {
    min = 0,
    max = Number.POSITIVE_INFINITY,
    resizable = false,
    storageKey,
  }: AutoSizedTextareaOptions = {},
): void {
  const manualHeight = useRef<number | null>(null);
  const appliedClientHeight = useRef<number | null>(null);
  const setHeightRef = useRef<(height: number) => void>(() => {});

  const setHeight = useCallback((requested: number) => {
    if (!resizable || !Number.isFinite(requested)) return;
    // The browser, not this hook, applies min/max constraints to the native
    // grip. Automatic max (200px) must not prevent manual enlargement.
    manualHeight.current = Math.max(min, Math.round(requested));
    if (!storageKey) return;
    try {
      // Only a number is persisted; message text never enters localStorage.
      window.localStorage.setItem(storageKey, String(manualHeight.current));
    } catch {
      // Native resizing still works for this visit when storage is blocked.
    }
  }, [min, resizable, storageKey]);

  const resize = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const placeholder = el.placeholder;
    if (!el.value) el.placeholder = "";
    if (resizable && manualHeight.current !== null) {
      const next = Math.max(min, manualHeight.current);
      el.style.height = "auto";
      const natural = el.scrollHeight;
      el.style.height = `${next}px`;
      // Compare with the actual CSS-constrained height, not the requested one.
      const actualHeight = el.clientHeight || next;
      el.style.overflowY = natural > actualHeight ? "auto" : "hidden";
      if (!el.value) el.placeholder = placeholder;
      appliedClientHeight.current = el.clientHeight;
      return;
    }
    // Do not let a wrapping placeholder inflate an empty composer.
    el.style.height = "auto";
    const natural = el.scrollHeight;
    if (!el.value) el.placeholder = placeholder;
    const bounded = Math.min(Math.max(natural, min), max);
    el.style.height = `${bounded}px`;
    el.style.overflowY = natural > max ? "auto" : "hidden";
    appliedClientHeight.current = el.clientHeight;
  }, [ref, min, max, resizable]);

  setHeightRef.current = setHeight;

  useLayoutEffect(() => {
    if (resizable && storageKey) manualHeight.current = storedHeight(storageKey);
    resize();
    // Restoring is a mount-only operation; option/content changes resize below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useLayoutEffect(resize, [resize, value]);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let previousWidth: number | undefined;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return;
      if (resizable && appliedClientHeight.current !== null &&
          el.clientHeight !== appliedClientHeight.current) {
        // Our measurements update appliedClientHeight first. A changed actual
        // height here is the browser's native lower-right resize grip.
        const next = el.clientHeight;
        if (Number.isFinite(next) && next > 0) setHeightRef.current(next);
        // Do not reset the native grip's pixels while the drag is active.
        return;
      }
      const width = entry.contentRect.width;
      if (width === previousWidth) return;
      previousWidth = width;
      if (width > 0) resize();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, resize, resizable]);
}
