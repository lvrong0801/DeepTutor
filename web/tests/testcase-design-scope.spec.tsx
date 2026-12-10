import * as React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

type Handlers = { onEvent?: (event: Record<string, unknown>) => void };

const mocks = vi.hoisted(() => ({
  listTasks: vi.fn(),
  createTask: vi.fn(),
  getTask: vi.fn(),
  kbStatus: vi.fn(),
  handlers: { current: null as Handlers | null },
}));

vi.mock("next/navigation", () => ({ useParams: () => ({ projectId: "PR-1" }) }));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}));
vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock("@/features/testlab/legacy/providers/AIChatPanelProvider", () => ({
  useAIChatPanel: () => ({ openChat: vi.fn() }),
}));
vi.mock("@/features/testlab/legacy/components/langgraph/DesignChat", () => ({
  DesignChat: () => null,
}));
vi.mock("@/features/testlab/legacy/lib/api/testcase-gen", () => ({
  CASE_TYPES: ["functional"],
  CASE_TYPE_LABELS: { functional: "功能" },
  PRIORITIES: ["P0", "P1"],
  TASK_KIND_LABELS: { analyze: "测试点提取" },
  TASK_STATUS_LABELS: { done: "完成" },
  SOURCE_FILE_ACCEPT: ".docx,.pdf",
  streamTaskEvents: vi.fn((_project: string, _id: string, handlers: Handlers) => {
    mocks.handlers.current = handlers;
    return () => undefined;
  }),
  parseSourceFile: vi.fn(),
  getKnowledgeBaseStatus: mocks.kbStatus,
  testcaseGenApi: {
    createTask: mocks.createTask,
    listTasks: mocks.listTasks,
    getTask: mocks.getTask,
    cancelTask: vi.fn(),
    retryTask: vi.fn(),
  },
}));

import TestDesignPage from "@/app/(workspace)/testlab/projects/[projectId]/test-cases/design/page";

describe("用例设计 · 目标范围界定", () => {
  beforeEach(() => {
    // jsdom 没有实现滚动
    Element.prototype.scrollIntoView = vi.fn();
    mocks.handlers.current = null;
    mocks.kbStatus.mockResolvedValue({
      available: true,
      kb_name: "local-lightrag",
      server_url: "http://127.0.0.1:9621",
      reason: null,
      detail: null,
    });
  });

  it("阶段条把「目标范围界定」列为独立步骤", async () => {
    mocks.listTasks.mockResolvedValue({ tasks: [], total: 0 });
    render(<TestDesignPage />);
    expect(await screen.findByText("目标范围界定")).toBeTruthy();
  });

  it("测试目标处说明目标决定生成范围", async () => {
    mocks.listTasks.mockResolvedValue({ tasks: [], total: 0 });
    render(<TestDesignPage />);
    expect(await screen.findByText(/目标决定本次生成范围/)).toBeTruthy();
  });

  it("范围事件到达后显示命中关键词与被排除的章节", async () => {
    mocks.listTasks.mockResolvedValue({
      tasks: [{
        id: "t1", status: "running", kind: "analyze", payload: { objective: "编写管理后台模块的测试案例" },
      }],
      total: 1,
    });
    render(<TestDesignPage />);
    await waitFor(() => expect(mocks.handlers.current?.onEvent).toBeTruthy());

    await act(async () => {
      mocks.handlers.current?.onEvent?.({
        seq: 3,
        type: "scope",
        keywords: ["管理后台"],
        matched: true,
        match_level: "strong",
        in_scope_sections: 3,
        total_sections: 7,
        excluded_titles: ["3 支付网关", "4 数据报表"],
        note: "目标范围:精确命中「管理后台」,素材 7 段中保留 3 段(197 字),其余已排除",
      });
    });

    expect(await screen.findByText("本次范围")).toBeTruthy();
    expect(screen.getByText(/精确命中「管理后台」/)).toBeTruthy();
    expect(screen.getByText(/已排除素材章节/)).toBeTruthy();
    expect(screen.getByText(/3 支付网关/)).toBeTruthy();
  });

  it("素材中没找到目标章节时用警告色说明范围完全由目标决定", async () => {
    mocks.listTasks.mockResolvedValue({
      tasks: [{ id: "t1", status: "running", kind: "analyze", payload: { objective: "会员积分" } }],
      total: 1,
    });
    render(<TestDesignPage />);
    await waitFor(() => expect(mocks.handlers.current?.onEvent).toBeTruthy());

    await act(async () => {
      mocks.handlers.current?.onEvent?.({
        seq: 3,
        type: "scope",
        keywords: ["会员积分"],
        matched: false,
        match_level: "none",
        in_scope_sections: 0,
        total_sections: 7,
        excluded_titles: [],
        note: "素材中未出现「会员积分」相关章节,已按测试目标直接设计;素材仅作背景参考",
      });
    });

    const note = await screen.findByText(/未出现「会员积分」/);
    expect(note.className).toContain("text-amber");
    expect(screen.queryByText(/已排除素材章节/)).toBeNull();
  });
});
