import { afterEach, describe, expect, it, vi } from "vitest";
import { getDefaultAgentContext } from "@/features/testlab/legacy/lib/agentContext";

describe("Agent project write boundary", () => {
  afterEach(() => vi.unstubAllEnvs());
  it("does not fall back to the demo project when no project is selected", () => {
    vi.stubEnv("NEXT_PUBLIC_DEFAULT_PROJECT_IDENTIFIER", "");
    expect(getDefaultAgentContext().project_identifier).toBe("");
  });
});
