import * as React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import WebTestsPage from "@/app/(workspace)/testlab/projects/[projectId]/web-tests/scenarios/page";
import {
  deleteWebSubFunction,
  listWebFunctions,
  reorderWebSubFunctions,
  type WebSubFunction,
  listWebSubFunctions,
} from "@/features/testlab/legacy/lib/api/web-functions";

import {
  filterWebScenarios,
  fuzzyScenarioMatch,
  loadAllWebScenarios,
} from "@/features/testlab/legacy/lib/web-scenario-search";

vi.mock("next/navigation", () => ({ useParams: () => ({ projectId: "PR-1" }) }));
vi.mock("@/features/testlab/legacy/providers/LanguageProvider", () => ({ useLanguage: () => ({ t: (key: string) => key }) }));
vi.mock("@/features/testlab/legacy/providers/AIChatPanelProvider", () => ({ useAIChatPanel: () => ({ openChat: vi.fn(), activeModule: null }) }));
vi.mock("react-resizable-panels", () => ({
  Group: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Panel: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Separator: () => <div />,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/features/testlab/legacy/lib/api/web-functions", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/features/testlab/legacy/lib/api/web-functions")>(),
  deleteWebSubFunction: vi.fn(),
  listWebFunctions: vi.fn(), listWebSubFunctions: vi.fn(), reorderWebSubFunctions: vi.fn(),
}));
vi.mock("@/features/testlab/legacy/lib/api/folders", () => ({ getFolders: vi.fn(async () => ({ data: [] })) }));
vi.mock("@/features/testlab/legacy/components/web-tests/web-function-sidebar", () => ({ WebSubFunctionSidebar: () => null }));
vi.mock("@/features/testlab/legacy/components/web-tests/folder-tree", () => ({
  WebFunctionFolderTree: ({ onSelectFolder, onSelectWebFunction }: {
    onSelectFolder: (folder: { id: string; name: string } | null) => void;
    onSelectWebFunction: (functionId: string) => void;
  }) => <>
    <button onClick={() => onSelectFolder({ id: "other", name: "API Key" })}>选择文件夹</button>
    <button onClick={() => onSelectFolder(null)}>全部功能</button>
    <button onClick={() => onSelectWebFunction("function-a")}>查看子功能列表</button>
  </>,
}));
vi.mock("@/features/testlab/legacy/components/web-tests/web-function-list", () => ({
  WebFunctionList: () => <div>原功能列表</div>,
}));
vi.mock("@/features/testlab/legacy/components/web-tests/web-sub-function-list", () => ({
  WebSubFunctionList: ({
    subFunctions, sortingDisabled, onDeleteSubFunction,
  }: {
    subFunctions: WebSubFunction[];
    sortingDisabled?: boolean;
    onDeleteSubFunction?: (scene: WebSubFunction) => void;
  }) => <div data-testid="scenario-list" data-sorting-disabled={sortingDisabled}>
    {subFunctions.map((item) => <div key={item.display_name}>
      <h3>{item.display_name}</h3>
      <button onClick={() => onDeleteSubFunction?.(item)}>删除场景 {item.display_name}</button>
    </div>)}
  </div>,
}));
vi.mock("@/features/testlab/legacy/components/web-tests/create-web-function-dialog", () => ({ CreateWebFunctionDialog: () => null, AIGenerateDialog: () => null }));
vi.mock("@/features/testlab/legacy/components/web-tests/test-artifacts-panel-enhanced", () => ({ EnhancedTestArtifactsPanel: () => null }));
vi.mock("@/features/testlab/legacy/components/web-tests/bsk-daemon-control", () => ({ BskDaemonControl: () => null }));

const scenes: WebSubFunction[] = [{
    function_id: "function-a", test_type: "functional", target_pages: [], test_scenario: null,
    test_data: null, expected_results: null, priority: "medium", tags: [], custom_config: null,
    total_test_cases: 0, total_test_runs: 0, last_run_status: null, sort_order: 1, created_at: "", updated_at: null,
    id: "scene-a", identifier: "WSF-1010", display_name: "登录验证", name: "login", description: "", folder_id: null },
  {
    function_id: "function-b", test_type: "functional", target_pages: [], test_scenario: null,
    test_data: null, expected_results: null, priority: "high", tags: [], custom_config: null,
    total_test_cases: 0, total_test_runs: 0, last_run_status: null, sort_order: 2, created_at: "", updated_at: null,
    id: "scene-b", identifier: "WSF-1040", display_name: "超管全局", name: "global-admin", description: "", folder_id: "other" },
];

it("场景页快捷键先于全局搜索聚焦搜索框", async () => {
  const openGlobalSearch = vi.fn();
  // 模拟真实 SidebarShell 在 window 的冒泡监听；事件也可以直接以 window 为目标。
  window.addEventListener("keydown", openGlobalSearch);
  try {
    render(<WebTestsPage />);
    const input = await screen.findByRole("searchbox", { name: "模糊搜索场景" });
    const globalSearchEvent = new KeyboardEvent("keydown", {
      key: "k", ctrlKey: true, bubbles: true, cancelable: true,
    });
    window.dispatchEvent(globalSearchEvent);
    expect(openGlobalSearch).not.toHaveBeenCalled();
    expect(globalSearchEvent.defaultPrevented).toBe(true);
    expect(input).toHaveFocus();
  } finally {
    window.removeEventListener("keydown", openGlobalSearch);
  }
});

beforeEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.mocked(listWebFunctions).mockResolvedValue({ items: [{
    id: "function-a", identifier: "WF-1", display_name: "登录", name: "login",
    description: null, base_url: null, business_module: null, navigation: null,
    pages: [], tags: [], custom_config: null, folder_id: "other", total_sub_functions: 1,
    total_test_cases: 0, total_test_runs: 0, last_run_status: null, sort_order: 1,
    created_at: "", updated_at: null,
  }], total: 1, offset: 0, limit: 12 });
  vi.mocked(listWebSubFunctions).mockImplementation(async (_project, params) => ({
    items: params?.p === 1 && params.page_size === 300 ? [scenes[0]] : scenes,
    total: params?.p === 1 && params.page_size === 300 ? 1 : 2,
    offset: 0, limit: params?.page_size || 100,
  }));
});

it("模糊匹配可读字段、跳字并完整加载分页", async () => {
  expect(filterWebScenarios(scenes, "超管")[0]?.id).toBe("scene-b");
  expect(filterWebScenarios(scenes, "wsf-1040")[0]?.id).toBe("scene-b");
  expect(filterWebScenarios(scenes, "API Key", { other: "API Key" })[0]?.id).toBe("scene-b");
  expect(fuzzyScenarioMatch("管全", scenes[1])).toBe(true);
  expect(fuzzyScenarioMatch("[管理员", scenes[1])).toBe(false);
  expect(fuzzyScenarioMatch("超局", scenes[1])).toBe(true);
  expect(fuzzyScenarioMatch("登录global", scenes[0])).toBe(false);
    expect(fuzzyScenarioMatch("wsf-1040", {
      ...scenes[1], identifier: "WSF-1014", description: "依赖 WSF-1040",
    })).toBe(true);
    expect(fuzzyScenarioMatch("wsf-1040", {
      ...scenes[1], identifier: "WSF-10", description: "依赖编号 40",
    })).toBe(false);
  const load = vi.fn(async (page: number) => ({
    items: page === 1 ? [scenes[0]] : [scenes[1]], total: 2,
  }));
  expect(await loadAllWebScenarios(load)).toHaveLength(2);
  expect(load.mock.calls.map(([page]) => page)).toEqual([1, 2]);
  await expect(loadAllWebScenarios(async (page) => ({
    items: page === 1 ? [scenes[0]] : [], total: 2,
  })))
    .rejects.toThrow("完整加载");
});

it("跨文件夹模糊搜索项目全部场景并清除还原", async () => {
  render(<WebTestsPage />);
  const input = await screen.findByRole("searchbox", { name: "模糊搜索场景" });
  await screen.findByText("登录验证");
  expect(screen.queryByText("超管全局")).toBeNull();
  fireEvent.keyDown(document, { key: "k", ctrlKey: true });
  expect(input).toHaveFocus();
  fireEvent.change(input, { target: { value: "管全" } });
  await screen.findByRole("heading", { name: "超管全局" });
  expect(screen.getByTestId("scenario-list")).toHaveAttribute("data-sorting-disabled", "true");
  expect(screen.queryByText("登录验证")).toBeNull();
  expect(screen.getByText("找到 1 / 2 个场景")).toBeInTheDocument();
  const countCompleteLoads = () => vi.mocked(listWebSubFunctions).mock.calls
    .filter(([, params]) => params?.page_size === 100).length;
  await waitFor(() => expect(countCompleteLoads()).toBe(1));
  fireEvent.change(input, { target: { value: "登录" } });
  await screen.findByText("登录验证");
  expect(screen.queryByText("超管全局")).toBeNull();
  expect(countCompleteLoads()).toBe(1);
  // 模拟真实填充工具的中间空值：短暂退出搜索态也不能丢弃已成功的缓存。
  fireEvent.change(input, { target: { value: "" } });
  fireEvent.change(input, { target: { value: "管全" } });
  await screen.findByRole("heading", { name: "超管全局" });
  expect(countCompleteLoads()).toBe(1);
  const completeLoad = vi.mocked(listWebSubFunctions).mock.calls.find(([, params]) => params?.page_size === 100);
  expect(completeLoad?.[1]).not.toHaveProperty("folder_id");
  fireEvent.click(screen.getByRole("button", { name: "清除场景搜索" }));
  await screen.findByText("登录验证");
  expect(input).toHaveValue("");
  expect(screen.queryByText("超管全局")).toBeNull();
});

it("缓存本地过滤、失败重试与快捷键均可用，不把请求失败伪装成零场景", async () => {
  render(<WebTestsPage />);
  const input = await screen.findByRole("searchbox", { name: "模糊搜索场景" });
  await screen.findByText("登录验证");
  fireEvent.keyDown(document, { key: "k", ctrlKey: true });
  expect(input).toHaveFocus();
  fireEvent.change(input, { target: { value: "not-found" } });
  await screen.findByText("找到 0 / 2 个场景");
  expect(screen.getByText(/没有找到匹配/)).toBeInTheDocument();
  fireEvent.change(input, { target: { value: "管全" } });
  await screen.findByRole("heading", { name: "超管全局" });
  vi.mocked(listWebSubFunctions).mockRejectedValue(new Error("temporary load failure"));
  fireEvent.click(screen.getByRole("button", { name: "刷新场景列表" }));
  await screen.findByRole("alert");
  expect(screen.getByText("temporary load failure")).toBeInTheDocument();
  expect(screen.queryByText("暂无子功能")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重新搜索" }));
  await screen.findByRole("alert");
  expect(screen.getByRole("button", { name: "重新搜索" })).toBeEnabled();
  vi.mocked(listWebSubFunctions).mockImplementation(async () => ({ items: scenes, total: 2, offset: 0, limit: 100 }));
  fireEvent.click(screen.getByRole("button", { name: "重新搜索" }));
  await screen.findByRole("heading", { name: "超管全局" });
  fireEvent.keyDown(input, { key: "Escape" });
  expect(input).toHaveValue("");
  await screen.findByText("登录验证");
  expect(screen.queryByText("超管全局")).toBeNull();
});

it("搜索保留原分组和顺序，查看功能时同步所属分组", async () => {
  render(<WebTestsPage />);
  const input = await screen.findByRole("searchbox", { name: "模糊搜索场景" });
  await screen.findByText("登录验证");
  fireEvent.click(screen.getByRole("button", { name: "选择文件夹" }));
  await waitFor(() => expect(vi.mocked(listWebSubFunctions)).toHaveBeenCalledWith(
    "PR-1", expect.objectContaining({ folder_id: "other" }),
  ));
  fireEvent.change(input, { target: { value: "管全" } });
  await screen.findByRole("heading", { name: "超管全局" });
  expect(screen.getByTestId("scenario-list")).toHaveAttribute("data-sorting-disabled", "true");
  expect(reorderWebSubFunctions).not.toHaveBeenCalled();
  input.focus();
  fireEvent.keyDown(input, { key: "Escape" });
  await waitFor(() => expect(input).toHaveValue(""));
  await waitFor(() => expect(screen.getByTestId("scenario-list")).toHaveAttribute("data-sorting-disabled", "false"));
  expect(reorderWebSubFunctions).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "全部功能" }));
  fireEvent.click(screen.getByRole("button", { name: "查看子功能列表" }));
  await waitFor(() => expect(screen.getAllByTestId("scenario-list").some(
    (list) => list.getAttribute("data-sorting-disabled") === "false",
  )).toBe(true));
  expect(vi.mocked(listWebSubFunctions)).toHaveBeenCalledWith(
    "PR-1", { function_id: "function-a", p: 1, page_size: 300 },
  );
});

it("删除场景先盘点编号与成果，再按编号确认且必须核验定义消失", async () => {
  const { toast } = await import("sonner");
  vi.mocked(deleteWebSubFunction).mockImplementation(async (_project, _id, confirmation) => {
    const requireConfirmation = !confirmation;
    return {
      success: true, requires_confirmation: requireConfirmation,
      sub_function_id: "scene-a", scene_identifier: "WSF-1010", display_name: "登录验证",
      artifact_counts: { suites: 1, runs: 2, attachments: 4 }, suites: ["WT-1"],
      removable_runs: ["WTR-1"], preserved_shared_runs: [{ id: "run-1", identifier: "WTR-2", reason: "共享" }],
      object_definition_preserved: requireConfirmation,
      message: requireConfirmation ? "请确认" : "已删除",
      ...(!requireConfirmation ? {
        verification: { definition_absent: true, parent_count_updated: true },
      } : {}),
    };
  });
  render(<WebTestsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "删除场景 登录验证" }));
  const pending = await waitFor(() => {
    const button = screen.queryByRole("button", { name: "正在盘点…" });
    if (button) {
      expect(button).toBeDisabled();
      return button;
    }
    return null;
  });
  expect(deleteWebSubFunction).toHaveBeenCalledWith("PR-1", "scene-a");
  const confirmationButton = await screen.findByRole("button", { name: "common.delete" });
  await waitFor(() => expect(screen.queryByRole("button", { name: "正在盘点…" })).toBeNull());
  expect(confirmationButton).toBeDisabled();
  const identifierInput = screen.getByPlaceholderText("请输入场景编号以确认删除");
  fireEvent.change(identifierInput, { target: { value: "WSF-1040" } });
  expect(confirmationButton).toBeDisabled();
  fireEvent.click(confirmationButton);
  expect(deleteWebSubFunction).toHaveBeenCalledTimes(1);
  fireEvent.change(identifierInput, { target: { value: "WSF-1010" } });
  await waitFor(() => expect(confirmationButton).toBeEnabled());
  expect(screen.getByText(/将备份并删除 1 个测试套件、2 条场景专属运行、4 个附件/)).toBeInTheDocument();
  expect(screen.getByText(/另有 1 条与其他场景共享的运行及其证据将完整保留/)).toBeInTheDocument();
  fireEvent.click(confirmationButton);
  await waitFor(() => expect(deleteWebSubFunction).toHaveBeenCalledWith("PR-1", "scene-a", {
    confirm: true, expected_identifier: "WSF-1010",
  }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("场景「登录验证」已删除"));
  expect(screen.queryByRole("alertdialog")).toBeNull();

});

it("后端未确认定义消失时保留弹窗且不显示删除成功", async () => {
  const { toast } = await import("sonner");
  vi.mocked(deleteWebSubFunction).mockImplementation(async (_project, _id, confirmation) => ({
    success: true, requires_confirmation: !confirmation,
    sub_function_id: "scene-a", scene_identifier: "WSF-1010", display_name: "登录验证",
    artifact_counts: { suites: 0, runs: 0, attachments: 0 }, suites: [],
    removable_runs: [], preserved_shared_runs: [],
    object_definition_preserved: !confirmation,
    message: confirmation ? "清理已提交，但定义核验失败" : "请确认",
    ...(confirmation ? {
      verification: { definition_absent: false, parent_count_updated: false },
    } : {}),
  }));
  render(<WebTestsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "删除场景 登录验证" }));
  const confirmation = await screen.findByRole("button", { name: "common.delete" });
  expect(confirmation).toBeDisabled();
  fireEvent.change(screen.getByPlaceholderText("请输入场景编号以确认删除"), {
    target: { value: "WSF-1010" },
  });
  await waitFor(() => expect(confirmation).toBeEnabled());
  fireEvent.click(confirmation);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("清理已提交，但定义核验失败"));
  expect(toast.success).not.toHaveBeenCalledWith("场景「登录验证」已删除");
  expect(deleteWebSubFunction).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("alertdialog")).toBeInTheDocument();
});

it("盘点失败不能确认删除，且平台的关联冲突原因可见", async () => {
  vi.mocked(deleteWebSubFunction).mockRejectedValue(new Error("数据冲突：一个测试套件仍属于场景"));
  render(<WebTestsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "删除场景 登录验证" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("数据冲突：一个测试套件仍属于场景");
  const confirmation = screen.getByRole("button", { name: "common.delete" });
  expect(confirmation).toBeDisabled();
  fireEvent.click(confirmation);
  expect(deleteWebSubFunction).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "common.cancel" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
});

it("清除时丢弃未完成请求，不显示过期搜索结果", async () => {
  let resolveSearch: ((value: { items: WebSubFunction[]; total: number; offset: number; limit: number }) => void) | undefined;
  vi.mocked(listWebSubFunctions).mockImplementation(async (_project, params) => {
    if (params?.page_size === 300) return { items: [scenes[0]], total: 1, offset: 0, limit: 300 };
    return new Promise((resolve) => { resolveSearch = resolve; });
  });
  render(<WebTestsPage />);
  const input = await screen.findByRole("searchbox", { name: "模糊搜索场景" });
  await screen.findByText("登录验证");
  fireEvent.change(input, { target: { value: "管全" } });
  await waitFor(() => expect(vi.mocked(listWebSubFunctions)).toHaveBeenCalledWith(
    "PR-1", { p: 1, page_size: 100 },
  ));
  fireEvent.click(screen.getByRole("button", { name: "清除场景搜索" }));
  await screen.findByText("登录验证");
  resolveSearch?.({ items: scenes, total: 2, offset: 0, limit: 100 });
  await waitFor(() => expect(input).toHaveValue(""));
  expect(screen.queryByRole("heading", { name: "超管全局" })).toBeNull();
  expect(screen.getByText("登录验证")).toBeInTheDocument();
});
