import * as React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { WebSubFunctionSidebar } from "@/features/testlab/legacy/components/web-tests/web-function-sidebar";
import {
  deleteWebSubFunction,
  getWebSubFunction,
  type WebSubFunction,
  type WebSubFunctionDeletionResult,
} from "@/features/testlab/legacy/lib/api/web-functions";

vi.mock("@/features/testlab/legacy/providers/LanguageProvider", () => ({
  useLanguage: () => ({ t: (key: string) => key }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/features/testlab/legacy/lib/api/web-functions", () => ({
  getWebSubFunction: vi.fn(), updateWebSubFunction: vi.fn(),
  deleteWebSubFunction: vi.fn(),
  webSceneDeletionNote: (preview: WebSubFunctionDeletionResult) =>
    `套件=${preview.artifact_counts.suites}，共享运行保留=${preview.preserved_shared_runs.length}`,
}));

const scene: WebSubFunction = {
  id: "scene-a", identifier: "WSF-1010", function_id: "function-a",
  display_name: "登录验证", name: "login", description: "登录场景", test_type: "functional",
  target_pages: [], test_scenario: null, test_data: null, expected_results: null,
  priority: "medium", tags: [], custom_config: null, folder_id: null,
  total_test_cases: 1, total_test_runs: 1, last_run_status: null,
  sort_order: 1, created_at: "", updated_at: null,
};

function preview(): WebSubFunctionDeletionResult {
  return {
    success: true, requires_confirmation: true, sub_function_id: scene.id,
    scene_identifier: scene.identifier, display_name: scene.display_name,
    artifact_counts: { suites: 1, runs: 1, attachments: 2 },
    suites: ["WT-1"], removable_runs: ["WTR-1"],
    preserved_shared_runs: [{ id: "run-1", identifier: "WTR-2", reason: "共享" }],
    object_definition_preserved: true, message: "只读盘点",
  };
}

beforeEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.mocked(getWebSubFunction).mockResolvedValue(scene);
});

it("侧边栏按场景编号确认删除，刷新前要求定义消失核验", async () => {
  const { toast } = await import("sonner");
  const onClose = vi.fn();
  const onRefresh = vi.fn();
  vi.mocked(deleteWebSubFunction).mockResolvedValue(preview());
  render(<WebSubFunctionSidebar
    subFunctionId={scene.id} projectId="PR-1" onClose={onClose}
    onGenerateTest={vi.fn()} onRefresh={onRefresh}
  />);
  fireEvent.click(await screen.findByRole("button", { name: "删除子功能" }));
  expect(deleteWebSubFunction).toHaveBeenCalledWith("PR-1", scene.id);
  expect(await screen.findByText("套件=1，共享运行保留=1")).toBeInTheDocument();
  const button = screen.getByRole("button", { name: "确认删除" });
  await waitFor(() => expect(screen.queryByRole("button", { name: "正在盘点…" })).toBeNull());
  expect(button).toBeDisabled();
  const identifierInput = screen.getByPlaceholderText("请输入场景编号以确认删除");
  fireEvent.change(identifierInput, { target: { value: "WSF-9999" } });
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(deleteWebSubFunction).toHaveBeenCalledTimes(1);
  fireEvent.change(identifierInput, { target: { value: scene.identifier } });
  await waitFor(() => expect(button).toBeEnabled());
  vi.mocked(deleteWebSubFunction).mockResolvedValue({
    ...preview(), requires_confirmation: false, object_definition_preserved: false,
    message: "清理提交但核验不完整", verification: {},
  });
  fireEvent.click(button);
  await waitFor(() => expect(deleteWebSubFunction).toHaveBeenLastCalledWith("PR-1", scene.id, {
    confirm: true, expected_identifier: scene.identifier,
  }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("子功能删除失败: 清理提交但核验不完整"));
  expect(onClose).not.toHaveBeenCalled();
  expect(onRefresh).not.toHaveBeenCalled();

  vi.mocked(deleteWebSubFunction).mockResolvedValue({
    ...preview(), requires_confirmation: false, object_definition_preserved: false,
    verification: { definition_absent: true, parent_count_updated: true },
  });
  fireEvent.click(button);
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(onRefresh).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith("场景及其专属成果已删除，共享运行证据已保留");
});
