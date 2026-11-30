import * as React from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EnhancedTestArtifactsPanel } from "@/features/testlab/legacy/components/web-tests/test-artifacts-panel-enhanced";
import {
  getWebTestRunDetail,
  getWebTestScript,
  listWebTests,
  runWebTest,
  updateWebTestScript,
  type WebTest,
  type WebTestRunDetail,
} from "@/features/testlab/legacy/lib/api/web-tests";

vi.mock("@/features/testlab/legacy/lib/api/web-tests", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/features/testlab/legacy/lib/api/web-tests")>();
  return {
    ...actual,
    listWebTests: vi.fn(),
    getWebTestScript: vi.fn(),
    updateWebTestScript: vi.fn(),
    runWebTest: vi.fn(),
    getWebTestRunDetail: vi.fn(),
  };
});

vi.mock("@/features/testlab/legacy/components/editor/MonacoCodeEditor", () => ({
  MonacoCodeEditor: ({ value, onChange }: { value: string; onChange: (value: string) => void }) => (
    <textarea aria-label="脚本编辑器" value={value} onChange={(event) => onChange(event.target.value)} />
  ),
}));

const suite: WebTest = {
  id: "web-test-1", identifier: "WT-1", name: "登录场景",
  script_language: "python", script_format: "playwright",
  total_pages: 1, total_flows: 1, created_at: "2026-11-15T00:00:00Z",
};

const runDetail: WebTestRunDetail = {
  id: "run-1", identifier: "WTR-20261115-REAL", status: "failed",
  total: 2, passed: 1, failed: 1, skipped: 0, duration_ms: 1250,
  error_message: "定位器未找到",
  execution_config: {
    headless: false,
    cases: [
      { name: "打开登录页面", status: "passed", duration_ms: 100 },
      { name: "提交登录", status: "failed", duration_ms: 800, trace: "locator timeout" },
    ],
  },
  has_report: true, has_junit: true,
};

function mockArtifactResponse() {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    if (url.includes("/artifacts")) {
      return Response.json({
        data: {
          artifacts: [{
            id: "attachment-1", type: "web_test_script", file_name: "test-script.py",
            description: "场景正式脚本", file_size: 12, content_type: "text/plain",
            object_name: "web-tests/PR-1/sub-functions/scene-1/test-script.py",
            created_at: "2026-11-15T00:00:00Z",
          }],
        },
      });
    }
    throw new Error(`未预期的附件请求: ${url}`);
  }));
}

describe("场景脚本正式执行", () => {
  beforeEach(() => {
    vi.spyOn(console, "log").mockImplementation(() => undefined);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("先保存正式脚本，再按当前模式执行并展示真实报告，不生成固定模拟计数", async () => {
    mockArtifactResponse();
    vi.mocked(listWebTests).mockResolvedValue({ items: [suite], total: 1, page: 1, page_size: 100 });
    vi.mocked(getWebTestScript).mockResolvedValue("def test_original(): pass");
    vi.mocked(updateWebTestScript).mockResolvedValue();
    vi.mocked(runWebTest).mockResolvedValue({ run_id: "run-1", identifier: runDetail.identifier, status: "failed" });
    vi.mocked(getWebTestRunDetail).mockResolvedValue(runDetail);
    const user = userEvent.setup();

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" executionHeadless={false} />);
    const editButton = await screen.findByRole("button", { name: "编辑" });
    await waitFor(() => expect(screen.getByRole("button", { name: "执行" })).toBeEnabled());
    await user.click(editButton);
    const editor = await screen.findByRole("textbox", { name: "脚本编辑器" });
    fireEvent.change(editor, { target: { value: "def test_user_edit(): pass" } });
    await user.click(screen.getByRole("button", { name: "执行测试" }));

    const result = await screen.findByTestId("web-test-run-result");
    expect(within(result).getByText(/WTR-20261115-REAL/)).toBeInTheDocument();
    expect(within(result).getByText("定位器未找到")).toBeInTheDocument();
    expect(within(result).getByText("2", { selector: "strong" })).toBeInTheDocument();
    expect(within(result).getByText("1", { selector: "strong.text-green-600" })).toBeInTheDocument();
    expect(within(result).getByText("1", { selector: "strong.text-red-600" })).toBeInTheDocument();
    expect(within(result).getByRole("link", { name: "查看 Allure 报告" })).toHaveAttribute("href", "/api/v2/projects/PR-1/reports/runs/run-1/allure");
    expect(within(result).getByRole("link", { name: "下载 JUnit" })).toHaveAttribute("href", "/api/v2/projects/PR-1/reports/runs/run-1/junit");
    expect(within(result).queryByText("5", { selector: "strong" })).not.toBeInTheDocument();
    expect(updateWebTestScript).toHaveBeenCalledWith("PR-1", "web-test-1", "def test_user_edit(): pass");
    expect(runWebTest).toHaveBeenCalledWith("PR-1", "web-test-1", { headless: false });
    expect(vi.mocked(updateWebTestScript).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(runWebTest).mock.invocationCallOrder[0]);
  });

  it("正式脚本保存失败时不发起执行，保留明确错误", async () => {
    mockArtifactResponse();
    vi.mocked(listWebTests).mockResolvedValue({ items: [suite], total: 1, page: 1, page_size: 100 });
    vi.mocked(getWebTestScript).mockResolvedValue("def test_original(): pass");
    vi.mocked(updateWebTestScript).mockRejectedValue(new Error("附件同步失败"));
    const user = userEvent.setup();

    render(<EnhancedTestArtifactsPanel projectId="PR-1" subFunctionId="scene-1" />);
    const editButton = await screen.findByRole("button", { name: "编辑" });
    await waitFor(() => expect(screen.getByRole("button", { name: "执行" })).toBeEnabled());
    await user.click(editButton);
    await screen.findByRole("textbox", { name: "脚本编辑器" });
    await user.click(screen.getByRole("button", { name: "执行测试" }));

    await screen.findByText(/执行请求失败：附件同步失败/);
    expect(runWebTest).not.toHaveBeenCalled();
  });
});
