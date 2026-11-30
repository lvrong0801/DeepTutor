import { describe, expect, it } from "vitest";
import { resolveAIChatLayout } from "@/features/testlab/legacy/providers/ai-chat-layout";

describe("Testlab embedded AI layout", () => {
  it("keeps a full-size work area beside the assistant on wide screens", () => {
    expect(resolveAIChatLayout(1440, "split", 560, 1770)).toEqual({
      dock: "split", panelWidth: 560, contentMargin: 560,
    });
    expect(resolveAIChatLayout(1200, "split", 880, 1499)).toEqual({
      dock: "split", panelWidth: 560, contentMargin: 560,
    });
  });

  it("retains a bounded desktop split without collapsing the work area", () => {
    const layout = resolveAIChatLayout(1000, "split", 480, 1299);
    expect(layout.dock).toBe("split");
    expect(layout.panelWidth).toBe(360);
    expect(1000 - layout.contentMargin).toBe(640);
  });

  it("does not shrink the business area on a narrow laptop", () => {
    expect(resolveAIChatLayout(740, "split", 560, 1039)).toEqual({
      dock: "overlay", panelWidth: 407, contentMargin: 0,
    });
  });

  it("limits panels under phone-sized viewports and respects explicit overlay", () => {
    const phone = resolveAIChatLayout(360, "split", 560, 360);
    expect(phone.dock).toBe("overlay");
    expect(phone.contentMargin).toBe(0);
    expect(phone.panelWidth).toBe(240);
    expect(phone.panelWidth).toBeLessThan(360);
    expect(resolveAIChatLayout(1440, "overlay", 560, 1770).contentMargin).toBe(0);
  });
});
