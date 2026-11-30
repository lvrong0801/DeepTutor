import * as React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { APIScenario } from "@/features/testlab/legacy/lib/api/api-scenarios";
import type { AndroidTestScenario } from "@/features/testlab/legacy/lib/api/android-tests";
import type { PerfScenario } from "@/features/testlab/legacy/lib/api/perf-tests";
import { toast } from "sonner";

const mocks = vi.hoisted(() => ({
  perf: vi.fn(),
  perfRuns: vi.fn(),
  reorderPerf: vi.fn(),
  updatePerf: vi.fn(),
  apiList: vi.fn(),
  reorderApi: vi.fn(),
  androidList: vi.fn(),
  reorderAndroid: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useParams: () => ({ projectId: "PR-1" }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), loading: vi.fn(), warning: vi.fn(), dismiss: vi.fn() } }));
vi.mock("@/features/testlab/legacy/providers/AIChatPanelProvider", () => ({ useAIChatPanel: () => ({ openChat: vi.fn() }) }));
vi.mock("react-resizable-panels", () => ({
  ResizablePanelGroup: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  ResizablePanel: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Panel: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  ResizableHandle: () => null,
  Group: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Separator: () => null,
  PanelResizeHandle: () => null,
}));
vi.mock("@/features/testlab/legacy/components/web-tests/folder-tree", () => ({
  WebFunctionFolderTree: ({ onSelectFolder }: { onSelectFolder: (folder: { id: string; name: string }) => void }) => (
    <button onClick={() => onSelectFolder({ id: "folder-1", name: "直属文件夹" })}>选择直属文件夹</button>
  ),
}));
vi.mock("@/features/testlab/legacy/lib/api/folders", () => ({
  createFolder: vi.fn(), updateFolder: vi.fn(), deleteFolder: vi.fn(), getFolders: vi.fn(async () => ({ data: [] })),
}));
vi.mock("@/features/testlab/legacy/components/api-tests/api-scenario-artifacts", () => ({ APIScenarioArtifacts: () => null }));
vi.mock("@/features/testlab/legacy/components/api-tests/api-case-gen-dialog", () => ({ APICaseGenDialog: () => null }));
vi.mock("@/features/testlab/legacy/components/perf/scenario-form-dialog", () => ({ ScenarioFormDialog: () => null }));
vi.mock("@/features/testlab/legacy/components/perf/endpoint-picker-dialog", () => ({ EndpointPickerDialog: () => null }));
vi.mock("@/features/testlab/legacy/components/perf/scenario-detail-drawer", () => ({ ScenarioDetailDrawer: () => null }));
vi.mock("@/features/testlab/legacy/components/perf/run-detail-dialog", () => ({ RunDetailDialog: () => null }));
vi.mock("@/features/testlab/legacy/lib/api/perf-tests", () => ({
  listPerfScenarios: mocks.perf,
  createPerfScenario: vi.fn(), updatePerfScenario: mocks.updatePerf,
  deletePerfScenario: vi.fn(), reorderPerfScenarios: mocks.reorderPerf,
  startPerfRun: vi.fn(), startPerfRunBatch: vi.fn(), listPerfRuns: mocks.perfRuns,
  cancelPerfRun: vi.fn(), deletePerfRun: vi.fn(),
}));
vi.mock("@/features/testlab/legacy/lib/api/api-scenarios", () => ({
  apiScenarioApi: { list: mocks.apiList, update: vi.fn(), remove: vi.fn(), batchMove: vi.fn(), batchRun: vi.fn(), generateTests: vi.fn() },
  reorderAPIScenarios: mocks.reorderApi,
}));
vi.mock("@/features/testlab/legacy/lib/api/android-tests", () => ({
  createAndroidScenario: vi.fn(), listAndroidScenarios: mocks.androidList,
  reorderAndroidScenarios: mocks.reorderAndroid, executeAndroidScenarios: vi.fn(),
  getAndroidRun: vi.fn(), cancelAndroidRun: vi.fn(), listAndroidScriptAttachments: vi.fn(),
  bindAndroidScenarioScript: vi.fn(),
}));
vi.mock("@/features/testlab/legacy/lib/api/projects", () => ({ getProject: vi.fn(async () => ({ success: true, data: null })) }));

import PerfScenariosPage from "@/app/(workspace)/testlab/projects/[projectId]/perf-tests/scenarios/page";
import APIScenariosPage from "@/app/(workspace)/testlab/projects/[projectId]/api-tests/scenarios/page";
import AndroidScenariosPage from "@/app/(workspace)/testlab/projects/[projectId]/android-tests/scenarios/page";

function perfScene(index: number): PerfScenario {
  return { id: `perf-${index}`, name: `性能${index}`, identifier: `PS-${index}`, folder_id: "folder-1", sort_order: index, category: "business", category_label: "常规业务", config: { concurrency: 1, duration_seconds: 30 }, thresholds: {} };
}

function apiScene(index: number): APIScenario {
  return { id: `api-${index}`, name: `API${index}`, folder_id: "folder-1", total_cases: 0, with_script_count: 0, priorities: [], latest_case_at: null, created_at: null, sort_order: index };
}

function androidScene(index: number): AndroidTestScenario {
  return { id: `android-${index}`, name: `安卓${index}`, identifier: `AS-${index}`, project_id: "2a761155-8c55-4725-81a4-4cadd5d2fa55", folder_id: null, sort_order: index, description: "", priority: "P1", tags: [], app_package: null, device_id: null, apk_path: null, status: "draft", total_test_runs: 0, last_run_status: null, custom_config: null, created_at: null, updated_at: null };
}

async function move(name: string, code: string) {
  fireEvent.keyDown(screen.getByRole("button", { name: `上下移动场景：${name}` }), { code: "Enter", key: "Enter" });
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
  fireEvent.keyDown(document, { code, key: code });
  await act(async () => { fireEvent.keyDown(document, { code: "Enter", key: "Enter" }); });
}

function confirmed(items: { id: string }[]) {
  return { items: items.map(({ id }, index) => ({ id, sort_order: index + 1 })) };
}

describe("三类场景页面的完整组保存边界", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      return new DOMRect(0, Number(this.textContent?.match(/\d+/)?.[0] || 0) * 60, 600, 60);
    });
    mocks.perf.mockResolvedValue({ total: 14, items: Array.from({ length: 14 }, (_, i) => perfScene(i + 1)) });
    mocks.perfRuns.mockResolvedValue({ items: [] });
    mocks.apiList.mockResolvedValue({ total: 14, items: Array.from({ length: 14 }, (_, i) => apiScene(i + 1)) });
    mocks.androidList.mockImplementation(async (_id: string, { p }: { p: number }) => ({
      items: Array.from({ length: p === 1 ? 100 : 1 }, (_, i) => androidScene(i + 1 + (p - 1) * 100)), total: 101, page: p, page_size: 100,
    }));
    mocks.reorderPerf.mockImplementation(async (_id: string, _folder: string, items: { id: string }[]) => confirmed(items));
    mocks.reorderApi.mockImplementation(async (_id: string, _folder: string, items: { id: string }[]) => confirmed(items));
    mocks.reorderAndroid.mockImplementation(async (_id: string, items: { id: string }[]) => ({ data: confirmed(items) }));
  });

  it("性能只按直属文件夹读取完整组，搜索和类别筛选禁用排序", async () => {
    const { unmount } = render(<PerfScenariosPage />);
    fireEvent.click(screen.getByRole("button", { name: "选择直属文件夹" }));
    await waitFor(() => expect(screen.getByText("PS-12")).toBeInTheDocument());
    expect(screen.getByText("显示 1 - 12, 共 14 条")).toBeInTheDocument();
    expect(mocks.perf).toHaveBeenLastCalledWith("PR-1", { category: undefined, search: undefined, folder_id: "folder-1" });
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await move("性能13", "ArrowUp");
    await waitFor(() => expect(mocks.reorderPerf).toHaveBeenCalled());
    const args = mocks.reorderPerf.mock.calls[0];
    expect(args.slice(0, 2)).toEqual(["PR-1", "folder-1"]);
    expect(args[2]).toHaveLength(14);
    expect(args[2][11]).toEqual({ id: "perf-13", sort_order: "13" });
    expect(args[2][12]).toEqual({ id: "perf-12", sort_order: "12" });
    const search = screen.getByPlaceholderText("搜索名称/编号,回车确认");
    fireEvent.change(search, { target: { value: "性能13" } });
    fireEvent.submit(search.closest("form")!);
    await waitFor(() => expect(screen.getByText(/请在直属文件夹中清除搜索/)).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "上下移动场景：性能13" })).toBeNull();
    unmount();
  });

  it("API 选中直属文件夹读取完整组并用旧位置一次保存，混合列表禁用", async () => {
    const { unmount } = render(<APIScenariosPage />);
    expect(screen.getByText(/不得在混合列表/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "选择直属文件夹" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "API12" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await move("API14", "ArrowUp");
    await waitFor(() => expect(mocks.reorderApi).toHaveBeenCalled());
    expect(mocks.apiList).toHaveBeenLastCalledWith("PR-1", { folder_id: "folder-1" });
    const args = mocks.reorderApi.mock.calls[0];
    expect(args[2]).toHaveLength(14);
    expect(args[2][12]).toEqual({ id: "api-14", sort_order: "14" });
    expect(args[2][13]).toEqual({ id: "api-13", sort_order: "13" });
    unmount();
  });

  it("Android 读完全部 101 项再以单列顺序保存项目完整组", async () => {
    render(<AndroidScenariosPage />);
    await screen.findByRole("button", { name: "上下移动场景：安卓101" });
    expect(mocks.androidList).toHaveBeenCalledTimes(2);
    await move("安卓2", "ArrowUp");
    await waitFor(() => expect(mocks.reorderAndroid).toHaveBeenCalled());
    const args = mocks.reorderAndroid.mock.calls[0];
    expect(args[0]).toBe("PR-1");
    expect(args[1]).toHaveLength(101);
    expect(args[1].slice(0, 3)).toEqual([{ id: "android-2", sort_order: "2" }, { id: "android-1", sort_order: "1" }, { id: "android-3", sort_order: "3" }]);
    expect(screen.getByText("安卓1").closest(".flex.flex-col.gap-3")).not.toBeNull();
  });

  it("Android 真实页面接收数据库 UUID，鼠标拖动后发送完整项目组", async () => {
    const items = [androidScene(1), androidScene(2)];
    mocks.androidList.mockResolvedValue({ items, total: 2, page: 1, page_size: 100 });
    render(<AndroidScenariosPage />);
    const handle = await screen.findByRole("button", { name: "上下移动场景：安卓1" });
    handle.focus();
    fireEvent.pointerDown(handle, { button: 0, isPrimary: true, clientX: 20, clientY: 70, pointerId: 1 });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    fireEvent.pointerMove(document, { clientX: 20, clientY: 90, pointerId: 1 });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    fireEvent.pointerMove(document, { clientX: 20, clientY: 350, pointerId: 1 });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    await act(async () => { fireEvent.pointerUp(document, { clientX: 20, clientY: 350, pointerId: 1 }); });
    await waitFor(() => expect(mocks.reorderAndroid).toHaveBeenCalled());
    expect(mocks.reorderAndroid.mock.calls[0][0]).toBe("PR-1");
    expect(mocks.reorderAndroid.mock.calls[0][1]).toEqual([
      { id: "android-2", sort_order: "2" },
      { id: "android-1", sort_order: "1" },
    ]);
    expect(toast.error).not.toHaveBeenCalledWith("场景列表不属于当前项目，已拒绝保存排序");
  });

  it("Android 保存失败后重读数据库 UUID 列表，不显示保存成功", async () => {
    const items = [androidScene(1), androidScene(2), androidScene(3)];
    mocks.androidList.mockResolvedValue({ items, total: 3, page: 1, page_size: 100 });
    mocks.reorderAndroid.mockRejectedValue(new Error("模拟保存失败"));
    render(<AndroidScenariosPage />);
    await screen.findByRole("button", { name: "上下移动场景：安卓3" });
    await move("安卓3", "ArrowUp");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("模拟保存失败"));
    await waitFor(() => expect(mocks.androidList).toHaveBeenCalledTimes(2));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "上下移动场景：安卓3" })).toBeInTheDocument();
  });

  it("Android 完整加载失败后清空旧列表，重试成功也不比较 UUID 与外部标识", async () => {
    const items = [androidScene(1), androidScene(2)];
    mocks.androidList.mockRejectedValueOnce(new Error("模拟读取失败")).mockResolvedValue({ items, total: 2, page: 1, page_size: 100 });
    render(<AndroidScenariosPage />);
    await screen.findByRole("alert");
    expect(screen.getByText(/模拟读取失败/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^上下移动场景：/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重新加载" }));
    await screen.findByRole("button", { name: "上下移动场景：安卓2" });
    await move("安卓2", "ArrowUp");
    await waitFor(() => expect(mocks.reorderAndroid).toHaveBeenCalled());
    expect(mocks.reorderAndroid.mock.calls[0][1][0]).toEqual({ id: "android-2", sort_order: "2" });
  });

  it("Android 混用多个内部项目 UUID 时拒绝保存并重新读取", async () => {
    const items = [androidScene(1), { ...androidScene(2), project_id: "another-database-project-uuid" }];
    mocks.androidList.mockResolvedValue({ items, total: 2, page: 1, page_size: 100 });
    render(<AndroidScenariosPage />);
    await screen.findByRole("button", { name: "上下移动场景：安卓2" });
    await move("安卓2", "ArrowUp");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("场景列表内部项目归属不一致，已拒绝保存排序"));
    await waitFor(() => expect(mocks.androidList).toHaveBeenCalledTimes(2));
    expect(mocks.reorderAndroid).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });
});
