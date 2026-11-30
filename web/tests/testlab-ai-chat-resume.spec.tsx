import * as React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AIChatPanelProvider, useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import {
  browserSafeConfigurable,
  readStoredThread,
  readThreadResumeRoute,
  writeStoredThread,
  writeThreadResumeRoute,
  type ThreadResumeRoute,
} from "@/features/testlab/legacy/hooks/usePersistentThreadId";
import type { Assistant } from "@langchain/langgraph-sdk";
import { AIChatContainer } from "@/features/testlab/legacy/components/langgraph/AIChatContainer";

const ASSISTANT_ID = "0f14872d-c3cd-5218-a92f-429d67ef35ff";
const THREAD_ID = "c9348d68-83ea-4aeb-8fc1-9b7fdf5b4dcb";
const STORAGE_KEY = "ai-chat:thread:PR-1:web-tests:web_agent";

const mocks = vi.hoisted(() => ({
  pathname: "/testlab/projects/PR-1/web-tests/scenarios",
  getAssistant: vi.fn(),
  getThread: vi.fn(),
  searchAssistants: vi.fn(),
  containerMounts: [] as Array<{ instance: string; assistant: Assistant }>,
  nextInstance: 0,
}));

vi.mock("next/navigation", () => ({ usePathname: () => mocks.pathname }));
const actualContainer = await vi.importActual<typeof import(
  "@/features/testlab/legacy/components/langgraph/AIChatContainer"
)>("@/features/testlab/legacy/components/langgraph/AIChatContainer");
vi.mock("@/features/testlab/legacy/components/langgraph/ThreadList", () => ({ ThreadList: () => null }));
vi.mock("@/features/testlab/legacy/providers/ChatProvider", () => ({
  ChatProvider: ({ onThreadId }: { onThreadId: (id: string | null) => void }) => (
    <button onClick={() => onThreadId("thread-new")}>sdk thread assigned</button>
  ),
}));
vi.mock("@/features/testlab/legacy/components/langgraph/ChatInterface", () => ({ ChatInterface: () => null }));
vi.mock("@/features/testlab/legacy/components/ui/switch", () => ({ Switch: () => null }));
vi.mock("@/features/testlab/legacy/providers/AuthProvider", () => ({
  useAuth: () => ({ langgraphToken: "session-token", isLoading: false }),
}));
vi.mock("@/features/testlab/legacy/providers/ClientProvider", () => ({
  ClientProvider: ({ children }: { children: React.ReactNode }) => children,
  createLangGraphClient: () => ({
    assistants: { get: mocks.getAssistant, search: mocks.searchAssistants },
    threads: { get: mocks.getThread },
  }),
}));
vi.mock("@/features/testlab/legacy/components/langgraph/AIChatContainer", () => ({
  AIChatContainer: (props: {
    assistant: Assistant;
    title: string;
    initialPrompt?: string;
    threadStorageKey?: string;
    createNewThread?: boolean;
    onThreadChange?: (id: string | null) => void;
    onClose?: () => void;
    onMinimize?: () => void;
  }) => {
    const instance = React.useRef(`chat-instance-${++mocks.nextInstance}`);
    React.useEffect(() => {
      mocks.containerMounts.push({ instance: instance.current, assistant: props.assistant });
    }, [props.assistant]);
    return (
      <section
        data-testid="chat-web-tests"
        data-instance={instance.current}
        data-assistant={props.assistant.assistant_id}
        data-prompt={props.initialPrompt ?? ""}
        data-storage={props.threadStorageKey}
        data-new-thread={String(Boolean(props.createNewThread))}
      >
        {props.title}
        <button onClick={() => props.onThreadChange?.("thread-new")}>record thread</button>
        <button onClick={props.onMinimize}>minimize chat</button>
        <button onClick={props.onClose}>close chat</button>
      </section>
    );
  },
}));

function assistant(graphId = "web_agent", id = "web_agent", extras: Record<string, unknown> = {}): Assistant {
  return {
    assistant_id: id,
    graph_id: graphId,
    config: { configurable: { project_identifier: "PR-1", ...extras } },
    created_at: "2026-11-14T00:00:00Z",
    updated_at: "2026-11-14T00:00:00Z",
    metadata: {},
    version: 1,
    name: "Web 助手",
    context: {},
  };
}

function savedAssistant(extras: Record<string, unknown> = {}) {
  return assistant("web_agent", ASSISTANT_ID, extras);
}

function mount() {
  const latest = vi.fn();
  function Probe() {
    latest(useAIChatPanel());
    return null;
  }
  const view = render(<AIChatPanelProvider><Probe /></AIChatPanelProvider>);
  return {
    ...view,
    refresh: () => view.rerender(<AIChatPanelProvider><Probe /></AIChatPanelProvider>),
    open: (prompt?: string) => act(() => {
      latest.mock.calls.at(-1)![0].openChat("web-tests", assistant(), "Web 助手", vi.fn(), prompt);
    }),
    close: () => act(() => latest.mock.calls.at(-1)![0].closeChat("web-tests")),
  };
}

function seedRoute(overrides: Record<string, unknown> = {}) {
  writeStoredThread(STORAGE_KEY, THREAD_ID);
  const route: ThreadResumeRoute = {
    projectId: "PR-1",
    moduleKey: "web-tests",
    assistantId: "web_agent",
    graphId: "web_agent",
    title: "上次 Web 测试",
    storageKey: STORAGE_KEY,
    configurable: { folder_id: "folder-1", enable_rag: false },
    savedAt: Date.now(),
    ...overrides,
  };
  writeThreadResumeRoute(route);
  return STORAGE_KEY;
}

beforeEach(() => {
  mocks.pathname = "/testlab/projects/PR-1/web-tests/scenarios";
  mocks.containerMounts = [];
  mocks.nextInstance = 0;
  mocks.getAssistant.mockResolvedValue(savedAssistant());
  mocks.searchAssistants.mockResolvedValue([savedAssistant()]);
  mocks.getThread.mockResolvedValue({
    thread_id: THREAD_ID,
    status: "idle",
    metadata: { agent_slug: "web_agent", assistant_id: ASSISTANT_ID },
  });
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

describe("AI 面板刷新恢复", () => {
  it("从原 thread 的助手 UUID 恢复，绝不请求 graph slug 或重放 initialPrompt", async () => {
    const key = seedRoute();
    localStorage.setItem("sensitive-action", "do-not-store");
    mount();
    const panel = await screen.findByTestId("chat-web-tests");
    expect(panel).toHaveAttribute("data-assistant", ASSISTANT_ID);
    expect(panel).toHaveAttribute("data-prompt", "");
    expect(panel).toHaveAttribute("data-new-thread", "false");
    expect(panel).toHaveAttribute("data-storage", "PR-1:web-tests");
    expect(mocks.getAssistant).toHaveBeenCalledExactlyOnceWith(ASSISTANT_ID);
    expect(mocks.getAssistant).not.toHaveBeenCalledWith("web_agent");
    expect(mocks.searchAssistants).not.toHaveBeenCalled();
    expect(mocks.getThread).toHaveBeenCalledExactlyOnceWith(THREAD_ID);
    expect(readStoredThread(key)).toBe(THREAD_ID);
    expect(readThreadResumeRoute()?.assistantId).toBe(ASSISTANT_ID);
    expect(readThreadResumeRoute()?.configurable).toMatchObject({
      folder_id: "folder-1",
      enable_rag: false,
    });
    expect(localStorage.getItem("ai-chat:resume")).not.toContain("新建测试");
    expect(localStorage.getItem("ai-chat:resume")).not.toContain("session-token");
  });

  it("首次恢复只挂载一个聊天实例，保留 SDK 原生重连，白名单配置合并且不存密钥", async () => {
    seedRoute({
      configurable: {
        folder_id: "folder-saved",
        project_id: "PR-1",
        device_id: "device-1",
        enable_rag: false,
        api_key: "must-not-persist",
        initialPrompt: "must-not-replay",
      },
    });
    mount();
    const panel = await screen.findByTestId("chat-web-tests");
    await waitFor(() => expect(mocks.containerMounts).toHaveLength(1));
    expect(panel).toHaveAttribute("data-instance", mocks.containerMounts[0].instance);
    expect(mocks.containerMounts[0].assistant.config?.configurable).toMatchObject({
      project_identifier: "PR-1",
      folder_id: "folder-saved",
      device_id: "device-1",
      enable_rag: false,
    });
    expect(mocks.containerMounts[0].assistant.config?.configurable).not.toHaveProperty("project_id");
    const stored = localStorage.getItem("ai-chat:resume")!;
    expect(stored).not.toContain("must-not-persist");
    expect(stored).not.toContain("must-not-replay");
    expect(stored).not.toContain("session-token");
    expect(JSON.parse(stored).configurable.api_key).toBeUndefined();
  });

  it("thread 没有助手元数据时，旧 UUID 入口可用，旧 slug 才搜索 graph 默认助手", async () => {
    seedRoute({ assistantId: ASSISTANT_ID });
    mocks.getThread.mockResolvedValue({ thread_id: THREAD_ID, status: "idle", metadata: {} });
    mount();
    expect(await screen.findByTestId("chat-web-tests")).toHaveAttribute("data-assistant", ASSISTANT_ID);
    expect(mocks.getAssistant).toHaveBeenCalledExactlyOnceWith(ASSISTANT_ID);
    expect(mocks.searchAssistants).not.toHaveBeenCalled();

    localStorage.clear();
    vi.clearAllMocks();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const legacyKey = STORAGE_KEY;
    writeStoredThread(legacyKey, THREAD_ID);
    localStorage.setItem("ai-chat:resume", JSON.stringify({
      projectId: "PR-1",
      moduleKey: "web-tests",
      assistantId: "web_agent",
      title: "旧版入口",
      storageKey: legacyKey,
      savedAt: Date.now(),
    }));
    mocks.getThread.mockResolvedValue({ thread_id: THREAD_ID, status: "idle", metadata: {} });
    mount();
    expect(await screen.findByTestId("chat-web-tests")).toHaveAttribute("data-assistant", ASSISTANT_ID);
    expect(mocks.searchAssistants).toHaveBeenCalledExactlyOnceWith({ graphId: "web_agent", limit: 1 });
    expect(readThreadResumeRoute()?.assistantId).toBe(ASSISTANT_ID);
  });

  it("原助手 graph 不匹配或已被删除时 fail closed，不接任意默认助手", async () => {
    seedRoute();
    mocks.getAssistant.mockResolvedValue(assistant("api_agent", ASSISTANT_ID));
    mount();
    await waitFor(() => expect(mocks.getAssistant).toHaveBeenCalledWith(ASSISTANT_ID));
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(mocks.searchAssistants).not.toHaveBeenCalled();
    expect(readStoredThread(STORAGE_KEY)).toBe(THREAD_ID);

    localStorage.clear();
    vi.clearAllMocks();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    seedRoute();
    mocks.getAssistant.mockRejectedValue(new Error("assistant deleted"));
    mount();
    await waitFor(() => expect(mocks.getAssistant).toHaveBeenCalledWith(ASSISTANT_ID));
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(mocks.searchAssistants).not.toHaveBeenCalled();
    expect(readThreadResumeRoute()).not.toBeNull();
  });

  it("最小化后跨平台页面切换仍保留同一聊天实例，恢复时不重建", async () => {
    const view = mount();
    view.open();
    const panel = await screen.findByTestId("chat-web-tests");
    const instance = panel.getAttribute("data-instance");

    act(() => screen.getByRole("button", { name: "minimize chat" }).click());
    expect(panel).not.toBeVisible();
    expect(screen.getByRole("button", { name: "恢复Web 助手" })).toBeVisible();

    mocks.pathname = "/testlab/projects/PR-1/api-tests/scenarios";
    view.refresh();
    expect(panel).not.toBeVisible();
    expect(screen.queryByTestId("ai-chat-restore")).not.toBeInTheDocument();

    mocks.pathname = "/testlab/projects/PR-1/web-tests/scenarios";
    view.refresh();
    act(() => screen.getByRole("button", { name: "恢复Web 助手" }).click());

    expect(panel).toBeVisible();
    expect(panel).toHaveAttribute("data-instance", instance);
    expect(mocks.containerMounts).toHaveLength(1);
  });

  it("关闭最小化面板会移除恢复入口，手动重开仍复用原聊天", async () => {
    const view = mount();
    view.open();
    const panel = await screen.findByTestId("chat-web-tests");
    const instance = panel.getAttribute("data-instance");

    act(() => screen.getByRole("button", { name: "minimize chat" }).click());
    view.close();
    expect(screen.queryByTestId("ai-chat-restore")).not.toBeInTheDocument();

    view.open();
    expect(panel).toBeVisible();
    expect(panel).toHaveAttribute("data-instance", instance);
  });

  it("显式关闭后，浏览器重挂载不会再次自动打开", async () => {
    seedRoute();
    const view = mount();
    await screen.findByTestId("chat-web-tests");
    act(() => screen.getByRole("button", { name: "close chat" }).click());
    expect(localStorage.getItem("ai-chat:resume")).toBeNull();
    view.unmount();
    mount();
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(mocks.getThread).toHaveBeenCalledTimes(1);
  });

  it("跨项目不显示同名模块；手动打开才保存当前项目入口", async () => {
    seedRoute();
    mocks.pathname = "/testlab/projects/PR-2/web-tests/scenarios";
    const view = mount();
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(mocks.getThread).not.toHaveBeenCalled();
    view.open();
    expect(await screen.findByTestId("chat-web-tests")).toHaveAttribute("data-storage", "PR-2:web-tests");
    expect(JSON.parse(localStorage.getItem("ai-chat:resume")!)).toMatchObject({
      projectId: "PR-2",
      graphId: "web_agent",
      storageKey: "ai-chat:thread:PR-2:web-tests:web_agent",
    });
  });

  it("SDK 分配新 thread 时同步保存；解析成 UUID 后仍使用同一个 graph 级存储键", async () => {
    writeStoredThread(STORAGE_KEY, THREAD_ID);
    const onThreadChange = vi.fn();
    render(<actualContainer.AIChatContainer
      assistant={savedAssistant()}
      threadStorageKey="PR-1:web-tests"
      onThreadChange={onThreadChange}
    />);
    expect(readStoredThread(STORAGE_KEY)).toBe(THREAD_ID);
    act(() => screen.getByRole("button", { name: "sdk thread assigned" }).click());
    expect(readStoredThread(STORAGE_KEY)).toBe("thread-new");
    expect(onThreadChange).toHaveBeenCalledWith("thread-new");
  });

  it("触发任务新建 thread，登记恢复入口但不持久化动作正文", async () => {
    const view = mount();
    view.open("执行一次测试");
    const panel = await screen.findByTestId("chat-web-tests");
    expect(panel).toHaveAttribute("data-prompt", "执行一次测试");
    expect(panel).toHaveAttribute("data-new-thread", "true");
    act(() => screen.getByRole("button", { name: "record thread" }).click());
    const route = JSON.parse(localStorage.getItem("ai-chat:resume")!);
    expect(route.storageKey).toBe(STORAGE_KEY);
    expect(route.graphId).toBe("web_agent");
    expect(JSON.stringify(route)).not.toContain("执行一次测试");
  });

  it("短期网络故障不清空入口，迟到的恢复也不能覆盖显式关闭", async () => {
    seedRoute();
    let rejectRequest!: (reason: Error) => void;
    mocks.getThread.mockReturnValue(new Promise((_, reject) => { rejectRequest = reject; }));
    const view = mount();
    await waitFor(() => expect(mocks.getThread).toHaveBeenCalled());
    view.close();
    await act(async () => rejectRequest(new Error("offline")));
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(localStorage.getItem("ai-chat:resume")).toBeNull();
  });

  it("短期网络故障期间未被用户取代时保留入口供下次恢复", async () => {
    seedRoute();
    mocks.getThread.mockRejectedValue(new Error("offline"));
    mount();
    await waitFor(() => expect(console.warn).toHaveBeenCalled());
    expect(screen.queryByTestId("chat-web-tests")).not.toBeInTheDocument();
    expect(readThreadResumeRoute()?.storageKey).toBe(STORAGE_KEY);
    expect(readStoredThread(STORAGE_KEY)).toBe(THREAD_ID);
  });
});

describe("AI 面板窗口控制", () => {
  it("同时提供可用的最小化和关闭按钮", () => {
    const onMinimize = vi.fn();
    const onClose = vi.fn();
    render(<actualContainer.AIChatContainer
      assistant={savedAssistant()}
      threadStorageKey="PR-1:web-tests"
      onMinimize={onMinimize}
      onClose={onClose}
    />);

    const minimize = screen.getByRole("button", { name: "最小化" });
    const close = screen.getByRole("button", { name: "关闭" });
    expect(minimize).toBeEnabled();
    expect(close).toBeEnabled();
    act(() => minimize.click());
    act(() => close.click());
    expect(onMinimize).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledOnce();
  });
});

describe("浏览器存储降级", () => {
  it("损坏、过期或不匹配的数据不会伪造恢复入口", () => {
    localStorage.setItem("ai-chat:resume", "broken");
    expect(readThreadResumeRoute()).toBeNull();
    expect(localStorage.getItem("ai-chat:resume")).toBeNull();
    seedRoute({ savedAt: Date.now() - 8 * 24 * 60 * 60 * 1000 });
    expect(readThreadResumeRoute()).toBeNull();
    seedRoute({ storageKey: "ai-chat:thread:other:web-tests:web_agent" });
    expect(readThreadResumeRoute()).toBeNull();
  });

  it("白名单只保留浏览器安全的 primitive；secret 与动作文本都不会进入 route", () => {
    expect(browserSafeConfigurable({ configurable: {
      enable_rag: false,
      device_id: "device-1",
      api_key: "secret",
      initialPrompt: "run tests",
      nested: { unsafe: true },
    } })).toEqual({ enable_rag: false, device_id: "device-1" });
  });

  it("无 window / 无存储权限时不影响基本聊天", () => {
    // VM pool can expose a non-configurable jsdom window. Simulate a browser
    // without Web Storage rather than replacing the global object itself.
    vi.spyOn(window, "localStorage", "get").mockReturnValue(
      undefined as unknown as Storage,
    );
    expect(readThreadResumeRoute()).toBeNull();
    expect(readStoredThread("anything")).toBeNull();
    vi.restoreAllMocks();
    localStorage.clear();
    const blocked: Pick<Storage, "getItem" | "removeItem"> = {
      getItem: () => { throw new Error("denied"); },
      removeItem: () => { throw new Error("denied"); },
    };
    expect(readThreadResumeRoute(blocked)).toBeNull();
  });
});
