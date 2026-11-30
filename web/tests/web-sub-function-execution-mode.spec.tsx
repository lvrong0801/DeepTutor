import * as React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WebSubFunctionList } from "@/features/testlab/legacy/components/web-tests/web-sub-function-list";
import { generateTestsForSubFunction, type WebSubFunction } from "@/features/testlab/legacy/lib/api/web-functions";

vi.mock("@/features/testlab/legacy/lib/api/web-functions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/features/testlab/legacy/lib/api/web-functions")>();
  return { ...actual, generateTestsForSubFunction: vi.fn() };
});

vi.mock("sonner", () => ({
  toast: { loading: vi.fn(() => "loading"), success: vi.fn(), error: vi.fn() },
}));

const subFunction: WebSubFunction = {
  id: "scene-1", identifier: "WSF-1", function_id: "function-1",
  display_name: "登录测试", name: "login", description: null,
  test_type: "functional", target_pages: [], test_scenario: null,
  test_data: {}, expected_results: {}, priority: "high", tags: [],
  custom_config: {}, folder_id: null, total_test_cases: 2,
  total_test_runs: 1, last_run_status: "completed", sort_order: 1,
  created_at: "2026-11-16T00:00:00Z", updated_at: null,
};

function renderList(webExecutionMode?: "headful" | "headless") {
  return render(
    <WebSubFunctionList
      projectIdentifier="PR-1"
      subFunctions={[subFunction]}
      loading={false}
      onSelectSubFunction={vi.fn()}
      webExecutionMode={webExecutionMode}
    />,
  );
}

describe("场景生成浏览器模式", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });
  it.each([undefined, "headless"] as const)("缺省或无头选择时不启动有头浏览器: %s", async (mode) => {
    vi.mocked(generateTestsForSubFunction).mockResolvedValue({
      sub_function_id: subFunction.id, thread_id: "thread-1",
      total_test_cases_added: 2, artifact_attachment_ids: [], message: "已生成",
    });
    renderList(mode);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "场景操作：登录测试", expanded: false }));
    await user.click(await screen.findByText("AI 生成测试"));
    expect(generateTestsForSubFunction).toHaveBeenCalledWith("PR-1", "scene-1", { web_execution_mode: "headless" });
  });

  it("仅显式选择可见 Chrome 时传 headful", async () => {
    vi.mocked(generateTestsForSubFunction).mockResolvedValue({
      sub_function_id: subFunction.id, thread_id: "thread-1",
      total_test_cases_added: 2, artifact_attachment_ids: [], message: "已生成",
    });
    renderList("headful");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "场景操作：登录测试", expanded: false }));
    await user.click(await screen.findByText("AI 生成测试"));
    expect(generateTestsForSubFunction).toHaveBeenCalledWith("PR-1", "scene-1", { web_execution_mode: "headful" });
  });
});
