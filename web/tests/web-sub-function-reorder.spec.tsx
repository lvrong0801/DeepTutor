import * as React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { WebSubFunctionList } from "@/features/testlab/legacy/components/web-tests/web-sub-function-list";
import type { WebSubFunction } from "@/features/testlab/legacy/lib/api/web-functions";
import { toast } from "sonner";

vi.mock("sonner", () => ({
  toast: {
    loading: vi.fn(() => "loading"),
    success: vi.fn(),
    error: vi.fn(),
    dismiss: vi.fn(),
    info: vi.fn(),
  },
}));

function scene(index: number, folderId = "login-folder"): WebSubFunction {
  return {
    id: `scene-${index}`,
    identifier: `WSF-${index}`,
    function_id: `function-${index}`,
    display_name: `场景${index}`,
    name: `scene-${index}`,
    description: null,
    test_type: "functional",
    target_pages: [],
    test_scenario: null,
    test_data: {},
    expected_results: {},
    priority: "medium",
    tags: [],
    custom_config: {},
    folder_id: folderId,
    total_test_cases: 1,
    total_test_runs: 0,
    last_run_status: "completed",
    sort_order: index,
    created_at: `2026-11-${String(index).padStart(2, "0")}T00:00:00Z`,
    updated_at: null,
  };
}

function visibleOrder() {
  return screen.getAllByRole("heading", { level: 4 }).map((node) => node.textContent);
}

function renderList(onReorderSubFunctions = vi.fn().mockResolvedValue(undefined)) {
  render(
    <WebSubFunctionList
      projectIdentifier="PR-isolated"
      subFunctions={[scene(1), scene(2), scene(3), scene(4)]}
      loading={false}
      onSelectSubFunction={vi.fn()}
      onReorderSubFunctions={onReorderSubFunctions}
    />
  );
  return onReorderSubFunctions;
}

describe("场景列表展示", () => {
  it("不重复展示子功能列表标题，保留场景、选择和分页", () => {
    const onPageChange = vi.fn();
    const onToggleChecked = vi.fn();
    render(
      <WebSubFunctionList
        subFunctions={[scene(1), scene(2)]}
        loading={false}
        onSelectSubFunction={onToggleChecked}
        sortingDisabled
        sortingLabel="请进入文件夹后排序"
        pagination={{
          page: 1,
          pageSize: 2,
          total: 44,
          onPageChange,
        }}
      />,
    );

    expect(screen.queryByText(/子功能列表\s*[（(]?\d*/)).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 4, name: "场景1" })).toBeInTheDocument();
    expect(screen.getByText("WSF-1")).toBeInTheDocument();
    expect(screen.getAllByText("测试用例")).toHaveLength(2);
    expect(screen.getByRole("checkbox", { name: "全选" })).toBeInTheDocument();
    expect(screen.getByText("请进入文件夹后排序")).toBeInTheDocument();
    expect(screen.getByText(/\/ 44 条/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "上一页" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    expect(onPageChange).toHaveBeenCalledWith(2);
  });
});

describe("同文件夹场景上下排序", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // jsdom 没有布局引擎，按场景行提供显式纵向位置，dnd-kit 才能测得目标行。
    Element.prototype.scrollIntoView = vi.fn();
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
      function (this: HTMLElement) {
        const heading = this.matches(".group")
          ? this.querySelector("h4")
          : this.closest(".rounded-md")?.querySelector("span");
        const match = heading?.textContent?.match(/^场景([1-4])$/);
        return match
          ? new DOMRect(0, (Number(match[1]) - 1) * 60, 600, 60)
          : new DOMRect(0, 0, 600, 1000);
      }
    );
  });

  it("四个场景可从末尾拖到首位，完成后保存完整顺序", async () => {
    const reorder = renderList();
    fireEvent.keyDown(screen.getByRole("button", { name: "上下移动场景：场景4" }), {
      code: "Enter",
      key: "Enter",
    });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(screen.getByText("场景4", { selector: ".rounded-md > span" })).toBeInTheDocument();
    fireEvent.keyDown(document, { code: "ArrowUp", key: "ArrowUp" });
    fireEvent.keyDown(document, { code: "ArrowUp", key: "ArrowUp" });
    fireEvent.keyDown(document, { code: "ArrowUp", key: "ArrowUp" });
    fireEvent.keyDown(document, { code: "Enter", key: "Enter" });

    await waitFor(() => expect(reorder).toHaveBeenCalledWith([
      "scene-4", "scene-1", "scene-2", "scene-3",
    ]));
    expect(toast.success).toHaveBeenCalledWith("场景顺序已保存");
  });

  it("鼠标可从首位拖到末尾并一次保存四个场景", async () => {
    const reorder = renderList();
    const handle = screen.getByRole("button", { name: "上下移动场景：场景1" });
    fireEvent.pointerDown(handle, {
      button: 0, isPrimary: true, clientX: 12, clientY: 30, pointerId: 1,
    });
    fireEvent.pointerMove(document, {
      clientX: 12, clientY: 45, pointerId: 1, isPrimary: true,
    });
    await waitFor(() => expect(
      screen.getByText("场景1", { selector: ".rounded-md > span" })
    ).toBeInTheDocument());
    fireEvent.pointerMove(document, {
      clientX: 12, clientY: 225, pointerId: 1, isPrimary: true,
    });
    await waitFor(() => expect(
      screen.getByRole("heading", { level: 4, name: "场景1" })
        .closest(".group")?.getAttribute("style")
    ).toContain("translate3d(0px, 180px, 0)"));
    fireEvent.pointerUp(document, {
      button: 0, clientX: 12, clientY: 225, pointerId: 1, isPrimary: true,
    });

    await waitFor(() => expect(reorder).toHaveBeenCalledWith([
      "scene-2", "scene-3", "scene-4", "scene-1",
    ]));
    expect(reorder).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("场景顺序已保存");
  });

  it("保存失败恢复原显示并只调用刷新专用回调", async () => {
    const reorder = vi.fn().mockRejectedValue(new Error("保存顺序失败"));
    renderList(reorder);
    const handle = screen.getByRole("button", { name: "上下移动场景：场景2" });
    fireEvent.keyDown(handle, { code: "Enter", key: "Enter" });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(screen.getByText("场景2", { selector: ".rounded-md > span" })).toBeInTheDocument();
    fireEvent.keyDown(document, { code: "ArrowDown", key: "ArrowDown" });
    fireEvent.keyDown(document, { code: "Enter", key: "Enter" });

    await waitFor(() => expect(reorder).toHaveBeenCalledWith([
      "scene-1", "scene-3", "scene-2", "scene-4",
    ]));
    await waitFor(() => expect(reorder).toHaveBeenLastCalledWith([]));
    expect(visibleOrder()).toEqual(["场景1", "场景2", "场景3", "场景4"]);
    expect(toast.error).toHaveBeenCalledWith("保存顺序失败");
    expect(toast.success).not.toHaveBeenCalledWith("场景顺序已保存");
  });

  it("保存键盘新顺序后，重新挂载使用服务端返回的顺序", async () => {
    let persisted = [scene(1), scene(2), scene(3), scene(4)];
    const reorder = vi.fn(async (ids: string[]) => {
      if (ids.length > 0) {
        const position = new Map(ids.map((id, index) => [id, index + 1]));
        persisted = [...persisted]
          .sort((left, right) => position.get(left.id)! - position.get(right.id)!)
          .map((item) => ({ ...item, sort_order: position.get(item.id)! }));
      }
    });
    const { unmount } = render(
      <WebSubFunctionList
        subFunctions={persisted}
        loading={false}
        onSelectSubFunction={vi.fn()}
        onReorderSubFunctions={reorder}
      />
    );
    const handle = screen.getByRole("button", { name: "上下移动场景：场景2" });
    fireEvent.keyDown(handle, { code: "Enter", key: "Enter" });
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(screen.getByText("场景2", { selector: ".rounded-md > span" })).toBeInTheDocument();
    fireEvent.keyDown(document, { code: "ArrowUp", key: "ArrowUp" });
    fireEvent.keyDown(document, { code: "Enter", key: "Enter" });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("场景顺序已保存"));
    unmount();

    // 用新数组模拟一次从服务端重新取得完整列表，不沿用组件本地状态。
    render(
      <WebSubFunctionList
        subFunctions={persisted}
        loading={false}
        onSelectSubFunction={vi.fn()}
        onReorderSubFunctions={reorder}
      />
    );
    expect(visibleOrder()).toEqual(["场景2", "场景1", "场景3", "场景4"]);
    expect(screen.getByRole("button", { name: "上下移动场景：场景4" }).querySelector("svg")).not.toBeNull();
  });

  it("混合视图不提供跨文件夹拖动", async () => {
    render(
      <WebSubFunctionList
        subFunctions={[scene(1, "login"), scene(2, "users")]}
        loading={false}
        onSelectSubFunction={vi.fn()}
        sortingDisabled
        sortingLabel="请进入文件夹后排序"
      />
    );
    expect(screen.queryByRole("button", { name: /上下移动场景/ })).not.toBeInTheDocument();
    expect(screen.getByText("请进入文件夹后排序")).toBeInTheDocument();
  });

  it("鼠标点击手柄不会误触发展开场景", async () => {
    const onSelect = vi.fn();
    render(
      <WebSubFunctionList
        subFunctions={[scene(1), scene(2)]}
        loading={false}
        onSelectSubFunction={onSelect}
        onReorderSubFunctions={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole("button", { name: "上下移动场景：场景1" }));
    expect(onSelect).not.toHaveBeenCalled();
  });
});
