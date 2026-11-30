import * as React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { APIScenarioList } from "@/features/testlab/legacy/components/api-tests/api-scenario-list";
import type { APIScenario } from "@/features/testlab/legacy/lib/api/api-scenarios";
import type { AndroidTestScenario } from "@/features/testlab/legacy/lib/api/android-tests";
import type { PerfScenario } from "@/features/testlab/legacy/lib/api/perf-tests";
import { ScenarioCardList } from "@/features/testlab/legacy/components/scenario-sort/scenario-card-list";
import { ScenarioDragHandle, useSortableScenarioItem } from "@/features/testlab/legacy/components/scenario-sort/scenario-dnd";
import { ScenarioDndContext, ScenarioSortStatus } from "@/features/testlab/legacy/components/scenario-sort/scenario-dnd";
import { useSortableScenarioTable } from "@/features/testlab/legacy/components/scenario-sort/scenario-sortable-table";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { collectAllScenarioPages, reorderAndConfirm } from "@/features/testlab/legacy/lib/scenario-order";
import { toast } from "sonner";

vi.mock("sonner", () => ({ toast: { loading: vi.fn(), success: vi.fn(), error: vi.fn(), dismiss: vi.fn(), info: vi.fn() } }));

function apiScene(index: number): APIScenario {
  return { id: `api-${index}`, name: `API场景${index}`, folder_id: "folder-1", total_cases: 0, with_script_count: 0, priorities: [], latest_case_at: null, created_at: null, sort_order: index };
}
function perfScene(index: number): PerfScenario {
  return { id: `perf-${index}`, name: `性能场景${index}`, identifier: `PS-${index}`, folder_id: "folder-1", sort_order: index, category: "business", category_label: "常规业务", config: { concurrency: 1, duration_seconds: 30 }, thresholds: {} };
}
function androidScene(index: number): AndroidTestScenario {
  return { id: `android-${index}`, name: `安卓场景${index}`, identifier: `AS-${index}`, project_id: "PR-1", folder_id: null, sort_order: index, description: "", priority: "P1", tags: [], app_package: null, device_id: null, apk_path: null, status: "draft", total_test_runs: 0, last_run_status: null, custom_config: null, created_at: null, updated_at: null };
}

async function settle() {
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
}

async function move(handle: HTMLElement, codes: string[]) {
  fireEvent.keyDown(handle, { code: "Enter", key: "Enter" });
  await settle();
  for (const code of codes) fireEvent.keyDown(document, { code, key: code });
  await act(async () => {
    fireEvent.keyDown(document, { code: "Enter", key: "Enter" });
  });
}

function PerfRow({ scenario, enabled }: { scenario: PerfScenario; enabled: boolean }) {
  const sortable = useSortableScenarioItem(scenario.id, !enabled);
  return <tr ref={sortable.setNodeRef} style={sortable.style}><td>{scenario.name}</td><td><ScenarioDragHandle name={scenario.name} disabled={!enabled} attributes={sortable.attributes} listeners={sortable.listeners} /></td></tr>;
}

function PerfTable({ onSave, page = 2 }: { onSave: (ids: string[]) => Promise<PerfScenario[]>; page?: number }) {
  const scenarios = React.useMemo(() => Array.from({ length: 14 }, (_, i) => perfScene(i + 1)), []);
  const { sorting, visible } = useSortableScenarioTable({ scenarios, page, pageSize: 12, saveOrder: onSave });
  return <><ScenarioSortStatus saving={sorting.saving} enabled={sorting.sorting} /><ScenarioDndContext {...sorting.dndProps} activeLabel={sorting.activeScenario?.name}><table><tbody><SortableContext items={visible.map((scene) => scene.id)} strategy={verticalListSortingStrategy}>{visible.map((scene) => <PerfRow key={scene.id} scenario={scene} enabled={sorting.sorting && !sorting.saving} />)}</SortableContext></tbody></table></ScenarioDndContext></>;
}

function ControlledAndroidList({ save, initial = [1, 2, 3] }: {
  save: (ids: string[], apply: (items: AndroidTestScenario[]) => void) => Promise<AndroidTestScenario[] | undefined>;
  initial?: number[];
}) {
  const [scenarios, setScenarios] = React.useState(() => initial.map(androidScene));
    const saveOrder = React.useCallback(async (ids: string[]) => {
      return await save(ids, setScenarios);
    }, [save]);
  return <><output aria-label="当前顺序">{scenarios.map((scene) => scene.id).join(",")}</output><ScenarioCardList scenarios={scenarios} saveOrder={saveOrder}>
    {(scenario, enabled) => <AndroidCard scenario={scenario} enabled={enabled} />}
  </ScenarioCardList></>;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function AndroidCard({ scenario, enabled }: { scenario: AndroidTestScenario; enabled: boolean }) {
  const sortable = useSortableScenarioItem(scenario.id, !enabled);
  return <div ref={sortable.setNodeRef} style={sortable.style}><span>{scenario.name}</span><ScenarioDragHandle name={scenario.name} disabled={!enabled} attributes={sortable.attributes} listeners={sortable.listeners} /></div>;
}

describe("API、性能、Android 共用排序协议", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const match = this.textContent?.match(/场景(\d+)/);
      const index = Number(match?.[1] || 0);
      return new DOMRect(0, index * 60, 600, 60);
    });
  });

  it("API 当前页只渲染 12 条，但保存完整文件夹并禁用混合组排序", async () => {
    const save = vi.fn(async (ids: string[]) => ids.map((id, i) => ({ ...apiScene(i + 1), id })));
    render(<APIScenarioList scenarios={Array.from({ length: 14 }, (_, i) => apiScene(i + 1))} loading={false} onSelectScenario={vi.fn()} onReorderScenarios={save} />);
    expect(screen.getAllByRole("heading", { level: 4 })).toHaveLength(12);
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await move(screen.getByRole("button", { name: "上下移动场景：API场景14" }), ["ArrowUp"]);
    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.arrayContaining(["api-1", "api-14"])));
    expect(save.mock.calls[0][0]).toHaveLength(14);
  });

  it("性能第二页跨页拖动提交完整 14 项，并维持合法表格 DOM", async () => {
    const save = vi.fn(async (ids: string[]) => ids.map((id, index) => ({ ...perfScene(index + 1), id })));
    const { container } = render(<PerfTable onSave={save} />);
    expect(screen.getByText("性能场景13")).toBeInTheDocument();
    expect(container.querySelector("tbody > tr")).not.toBeNull();
    await move(screen.getByRole("button", { name: "上下移动场景：性能场景13" }), ["ArrowUp"]);
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][0]).toHaveLength(14);
    expect(save.mock.calls[0][0]).toEqual(["perf-1", "perf-2", "perf-3", "perf-4", "perf-5", "perf-6", "perf-7", "perf-8", "perf-9", "perf-10", "perf-11", "perf-13", "perf-12", "perf-14"]);
    expect(container.querySelector("tbody > div")).toBeNull();
  });

  it("分页边界可正向或反向移动一项，完整组首尾不发送保存", async () => {
    const save = vi.fn(async (ids: string[]) => ids.map((id, index) => ({ ...perfScene(index + 1), id })));
    const { rerender } = render(<PerfTable page={1} onSave={save} />);
    await move(screen.getByRole("button", { name: "上下移动场景：性能场景1" }), ["ArrowUp"]);
    expect(save).not.toHaveBeenCalled();
    await move(screen.getByRole("button", { name: "上下移动场景：性能场景12" }), ["ArrowDown"]);
    await waitFor(() => expect(save).toHaveBeenCalledWith(["perf-1", "perf-2", "perf-3", "perf-4", "perf-5", "perf-6", "perf-7", "perf-8", "perf-9", "perf-10", "perf-11", "perf-13", "perf-12", "perf-14"]));
    rerender(<PerfTable page={2} onSave={save} />);
    await move(screen.getByRole("button", { name: "上下移动场景：性能场景14" }), ["ArrowDown"]);
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("保存失败后恢复并通过空数组读取受控父级最新顺序，不显示成功", async () => {
    const save = vi.fn(async (ids: string[], apply: (items: AndroidTestScenario[]) => void) => {
      if (!ids.length) return [];
      const refreshed = [androidScene(2), androidScene(3), androidScene(1)];
      apply(refreshed);
      throw new Error("保存被拒绝");
    });
    render(<ControlledAndroidList save={save} />);
    await move(screen.getByRole("button", { name: "上下移动场景：安卓场景3" }), ["ArrowUp"]);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("保存被拒绝"));
    await waitFor(() => expect(screen.getByLabelText("当前顺序")).toHaveTextContent("android-2,android-3,android-1"));
    expect(save.mock.calls.map((call) => call[0])).toEqual([["android-1", "android-3", "android-2"], []]);
    expect(screen.getAllByRole("button", { name: "上下移动场景：安卓场景2" })).toHaveLength(1);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("鼠标拖动完整项目组，一次提交目标顺序", async () => {
    const save = vi.fn(async (ids: string[]) => ids.map((id, i) => ({ ...androidScene(i + 1), id })));
    render(<ScenarioCardList scenarios={[androidScene(1), androidScene(2), androidScene(3)]} saveOrder={save}>
      {(scenario, enabled) => <AndroidCard scenario={scenario} enabled={enabled} />}
    </ScenarioCardList>);
    const handle = screen.getByRole("button", { name: "上下移动场景：安卓场景1" });
    handle.focus();
    fireEvent.pointerDown(handle, { button: 0, isPrimary: true, clientX: 10, clientY: 70, pointerId: 1 });
    await settle();
    fireEvent.pointerMove(document, { clientX: 10, clientY: 80, pointerId: 1 });
    await settle();
    fireEvent.pointerMove(document, { clientX: 10, clientY: 315, pointerId: 1 });
    await settle();
    await act(async () => {
      fireEvent.pointerUp(document, { clientX: 10, clientY: 315, pointerId: 1 });
    });
    await waitFor(() => expect(save).toHaveBeenCalledWith(["android-2", "android-3", "android-1"]));
  });

  it("保存失败后的重取不被保存期间的旧 props 覆盖", async () => {
    const gate = deferred<AndroidTestScenario[]>();
    const scenariosForRefresh = [androidScene(2), androidScene(3), androidScene(1)];
    let applyScenarios: ((items: AndroidTestScenario[]) => void) | undefined;
    const save = vi.fn(async (ids: string[], apply: (items: AndroidTestScenario[]) => void) => {
      if (!ids.length) return scenariosForRefresh;
      applyScenarios = apply;
      return gate.promise;
    });
    render(<ControlledAndroidList save={save} />);
    await move(screen.getByRole("button", { name: "上下移动场景：安卓场景3" }), ["ArrowUp"]);
    await act(async () => { applyScenarios?.([androidScene(1), androidScene(3), androidScene(2)]); });
    await act(async () => { gate.reject(new Error("版本已变化")); await gate.promise.catch(() => undefined); });
    await waitFor(() => expect(save.mock.calls.map((call) => call[0])).toEqual([["android-1", "android-3", "android-2"], []]));
    await waitFor(() => expect(screen.getAllByRole("button", { name: "上下移动场景：安卓场景2" })).toHaveLength(1));
    expect(toast.error).toHaveBeenCalledWith("版本已变化");
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("保存中收到新 props 不会提前解锁，确认后采用最新完整数据", async () => {
    const gate = deferred<AndroidTestScenario[]>();
    let applyScenarios: ((items: AndroidTestScenario[]) => void) | undefined;
    const save = vi.fn(async (ids: string[], apply: (items: AndroidTestScenario[]) => void) => {
      applyScenarios = apply;
      return ids.length ? gate.promise : [];
    });
    render(<ControlledAndroidList save={save} />);
    const handle = screen.getByRole("button", { name: "上下移动场景：安卓场景3" });
    await move(handle, ["ArrowUp"]);
    expect(save).toHaveBeenCalledTimes(1);
    expect(screen.getByText("正在保存场景顺序，请稍候…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "上下移动场景：安卓场景2" })).toBeNull();
    const externallyRefreshed = [androidScene(1), androidScene(3), androidScene(2)];
    await act(async () => { applyScenarios?.(externallyRefreshed); });
    expect(screen.getByLabelText("当前顺序")).toHaveTextContent("android-1,android-3,android-2");
    expect(screen.getByText("正在保存场景顺序，请稍候…")).toBeInTheDocument();
    await act(async () => { gate.resolve(externallyRefreshed); await gate.promise; });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("场景顺序已保存"));
    await waitFor(() => expect(screen.getAllByRole("button", { name: /^上下移动场景：/ })).toHaveLength(3));
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("Android 项目卡片键盘排序，一次保存完整项目组", async () => {
    const save = vi.fn(async (ids: string[]) => ids.map((id, i) => ({ ...androidScene(i + 1), id })));
    render(<ScenarioCardList scenarios={[androidScene(1), androidScene(2), androidScene(3)]} saveOrder={save}>
      {(scenario, enabled) => <AndroidCard scenario={scenario} enabled={enabled} />}
    </ScenarioCardList>);
    await move(screen.getByRole("button", { name: "上下移动场景：安卓场景3" }), ["ArrowUp", "ArrowUp"]);
    await waitFor(() => expect(save).toHaveBeenCalledWith(["android-3", "android-1", "android-2"]));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("场景顺序已保存"));
  });

  it("保存请求发送的是旧位置，异常或不完整确认不伪装成功", async () => {
    const previous = [apiScene(1), apiScene(2), apiScene(3)];
    const save = vi.fn(async (_pid: string, _folder: string | null | undefined, _items: Array<{ id: string; sort_order: string | null }>) => ({ items: [{ id: "api-2", sort_order: 1 }, { id: "api-1", sort_order: 3 }, { id: "api-3", sort_order: 2 }] }));
    await expect(reorderAndConfirm({ projectIdentifier: "PR-1", folderId: "folder-1", previous, orderedIds: ["api-2", "api-1", "api-3"], save })).rejects.toThrow("位置不连续");
    expect(save.mock.calls[0][2]).toEqual([{ id: "api-2", sort_order: "2" }, { id: "api-1", sort_order: "1" }, { id: "api-3", sort_order: "3" }]);
  });

  it("Android 读取全部分页，拒绝重复或截断列表", async () => {
    const load = vi.fn(async (page: number) => ({ items: page === 1 ? [{ id: "1" }] : page === 2 ? [{ id: "2" }] : [], total: 2 }));
    expect(await collectAllScenarioPages(load)).toEqual([{ id: "1" }, { id: "2" }]);
    expect(load).toHaveBeenCalledTimes(2);
    await expect(collectAllScenarioPages(async () => ({ items: [{ id: "1" }], total: 2 }))).rejects.toThrow("重复");
  });
});
