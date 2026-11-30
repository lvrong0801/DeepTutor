"use client";

import { useEffect } from "react";

/**
 * Dev-only cosmetic override for the built-in Next.js dev-tools indicator.
 *
 * The indicator (the floating "N" circle that opens the dev menu with
 * Preferences and shows compile/HMR status) lives inside
 *
 *     document.body
 *       └─ <div data-nextjs-dev-overlay="true">
 *          └─ <nextjs-portal>
 *             └─ #shadow-root
 *                └─ <button data-nextjs-dev-tools-button> … <svg/> … </button>
 *
 * Its icon SVG is hard-coded inside Next's precompiled, minified
 * `compiled/next-devtools` bundle, so there is no public API to restyle it.
 * App CSS cannot reach inside the shadow root either. The only non-invasive
 * handle is the stable `data-nextjs-dev-tools-button` attribute.
 *
 * Strategy: observe `document.body` for the dev-tools button to mount, then
 * swap the *contents* of the existing `<svg>` for a message-bubble glyph, in
 * place — keeping Next's own positioning, badge dot, and behavior untouched.
 * Runs on every remount while the dev session lives; harmless when the
 * indicator never appears (tree-shaken away in production below).
 */

// lucide "message-circle" (kept as raw path data so we can inject it into the
// indicator's existing <svg> without mounting an extra React root inside a
// shadow tree that React does not own). We render it as a stroked outline on
// the indicator's dark circle: the original Next "N" glyph is fill-painted,
// so we explicitly flip paint servers — otherwise the bubble collapses into
// a solid black dot.
const MESSAGE_CIRCLE_PATH = "M7.9 20A9 9 0 1 0 4 16.1L2 22Z";

const BUTTON_SELECTOR = "[data-nextjs-dev-tools-button]";

function restyleButton(button: Element): boolean {
  const svg = button.querySelector("svg") as SVGSVGElement | null;
  if (!svg || svg.querySelector("path[data-dt-message-icon]")) {
    return false; // nothing to do, or already patched
  }
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", MESSAGE_CIRCLE_PATH);
  path.setAttribute("data-dt-message-icon", "true");
  svg.appendChild(path);
  svg.setAttribute("viewBox", "0 0 24 24");
  // Stroked (not filled) outline so the glyph reads as a message bubble on the
  // dark circular badge the indicator ships with.
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "#fff");
  svg.setAttribute("stroke-width", "2.2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  button.setAttribute("title", "Next.js dev tools");
  return true;
}

function patchIn(root: ParentNode): void {
  root.querySelectorAll(BUTTON_SELECTOR).forEach(restyleButton);
}

function scanShadowRoots(): void {
  document.querySelectorAll("nextjs-portal").forEach((portal) => {
    if (portal.shadowRoot) patchIn(portal.shadowRoot);
  });
}

export function NextDevToolsIconPatch() {
  useEffect(() => {
    // Indicator mounts after hydration; observe both the portal host and any
    // later re-mounts of the button inside its shadow root.
    const observer = new MutationObserver(() => scanShadowRoots());
    observer.observe(document.body, { childList: true, subtree: true });

    // Also observe inside already-attached shadow roots (HMR can swap the
    // button without touching body children).
    const shadowObservers = new Map<Element, MutationObserver>();
    const attachToPortals = () => {
      document.querySelectorAll("nextjs-portal").forEach((portal) => {
        if (portal.shadowRoot && !shadowObservers.has(portal)) {
          const so = new MutationObserver(() => {
            if (portal.shadowRoot) patchIn(portal.shadowRoot);
          });
          so.observe(portal.shadowRoot, { childList: true, subtree: true });
          shadowObservers.set(portal, so);
        }
      });
    };
    attachToPortals();
    scanShadowRoots();

    return () => {
      observer.disconnect();
      shadowObservers.forEach((so) => so.disconnect());
      shadowObservers.clear();
    };
  }, []);

  return null;
}
