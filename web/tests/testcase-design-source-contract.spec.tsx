import * as React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  kbStatus: vi.fn(),
  createTask: vi.fn(),
  listTasks: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useParams: () => ({ projectId: "PR-1" }) }));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}));
vi.mock("sonner", () => ({
  toast: { error: mocks.toastError, success: vi.fn(), info: vi.fn(), warning: vi.fn() },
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
  streamTaskEvents: vi.fn(() => () => undefined),
  parseSourceFile: vi.fn(),
  getKnowledgeBaseStatus: mocks.kbStatus,
  testcaseGenApi: {
    createTask: mocks.createTask,
    listTasks: mocks.listTasks,
    getTask: vi.fn(),
    cancelTask: vi.fn(),
    retryTask: vi.fn(),
  },
}));

import TestDesignPage from "@/app/(workspace)/testlab/projects/[projectId]/test-cases/design/page";

function renderPage() {
  return render(<TestDesignPage />);
}

describe("用例设计 · 生成来源", () => {
  beforeEach(() => {
    mocks.listTasks.mockResolvedValue({ tasks: [], total: 0 });
    mocks.createTask.mockResolvedValue({ id: "task-1" });
    mocks.kbStatus.mockReset();
    mocks.toastError.mockReset();
  });

  it("只保留需求文档与已有用例,不再有接口文档和前端网页", async () => {
    mocks.kbStatus.mockResolvedValue({
      available: true, kb_name: "local-lightrag", server_url: "http://127.0.0.1:9621",
      reason: null, detail: null,
    });
    renderPage();
    expect(await screen.findByText("需求文档")).toBeTruthy();
    expect(screen.getByText("已有用例")).toBeTruthy();
    expect(screen.queryByText("接口文档 (OpenAPI)")).toBeNull();
    expect(screen.queryByText("前端网页")).toBeNull();
    expect(screen.queryByText("抓取网页")).toBeNull();
  });

  it("知识库可用时开关默认打开并显示已连接的知识库", async () => {
    mocks.kbStatus.mockResolvedValue({
      available: true, kb_name: "local-lightrag", server_url: "http://127.0.0.1:9621",
      reason: null, detail: "LightRAG 1.4.0",
    });
    renderPage();
    const toggle = await screen.findByRole("switch", { name: "知识库检索" });
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("true"));
    expect(screen.getByText(/已连接知识库:local-lightrag/)).toBeTruthy();
  });

  it("知识库不连通时默认关闭并把原因写在界面上", async () => {
    mocks.kbStatus.mockResolvedValue({
      available: false, kb_name: "local-lightrag", server_url: null,
      reason: "知识库服务不可用:local-lightrag: ConnectError", detail: null,
    });
    renderPage();
    const toggle = await screen.findByRole("switch", { name: "知识库检索" });
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("false"));
    expect(screen.getByText(/未连接,已关闭/)).toBeTruthy();
    expect(screen.getByText(/ConnectError/)).toBeTruthy();
  });

  it("手动开启时会重新探测,不通则提示并保持关闭", async () => {
    mocks.kbStatus.mockResolvedValue({
      available: false, kb_name: null, server_url: null,
      reason: "平台还没有可用的知识库", detail: null,
    });
    renderPage();
    const toggle = await screen.findByRole("switch", { name: "知识库检索" });
    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("false"));
    await act(async () => {
      fireEvent.click(toggle);
    });
    await waitFor(() => expect(mocks.kbStatus).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mocks.toastError).toHaveBeenCalled());
    expect(toggle.getAttribute("aria-checked")).toBe("false");
  });
});
