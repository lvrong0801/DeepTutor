import * as React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Assistant, Run, ThreadState } from "@langchain/langgraph-sdk";
import { ChatProvider, useChatContext, type ChatContextType } from "@/features/testlab/legacy/providers/ChatProvider";
import { ChatInterface } from "@/features/testlab/legacy/components/langgraph/ChatInterface";

const THREAD_ID = "thread-recovery";
const OTHER_THREAD_ID = "thread-other";
const RUN = { thread_id: THREAD_ID, run_id: "run-original" };

const mocks = vi.hoisted(() => ({
  options: null as null | Record<string, any>,
  getRun: vi.fn(),
  submit: vi.fn(),
  joinStream: vi.fn(),
  stop: vi.fn(),
  isLoading: false,
  error: undefined as unknown,
  messages: [] as Array<{ id: string; type: string; content: string }>,
  chat: null as unknown,
}));

vi.mock("@langchain/langgraph-sdk/react", () => ({
  useStream: (options: Record<string, any>) => {
    mocks.options = options;
    return {
      get values() { return { messages: mocks.messages, todos: [], files: {}, ui: [] }; },
      get messages() { return mocks.messages; },
      get error() { return mocks.error; },
      get isLoading() { return mocks.isLoading; },
      isThreadLoading: false,
      interrupt: undefined,
      submit: mocks.submit,
      joinStream: mocks.joinStream,
      stop: mocks.stop,
      getMessagesMetadata: vi.fn(),
    };
  },
}));

vi.mock("@/features/testlab/legacy/providers/ClientProvider", () => ({
  useClient: () => ({ runs: { get: mocks.getRun } }),
}));

vi.mock("use-stick-to-bottom", () => ({
  useStickToBottom: () => ({ scrollRef: { current: null }, contentRef: { current: null } }),
}));

vi.mock("@/features/testlab/legacy/components/langgraph/ChatMessage", () => ({
  ChatMessage: ({ message }: { message: { content: unknown } }) => (
    <div data-testid="chat-message">{typeof message.content === "string" ? message.content : ""}</div>
  ),
}));

vi.mock("@/components/chat/home/DshAttachmentRail", () => ({
  DshAttachmentRail: () => null,
}));

const assistant = {
  assistant_id: "assistant-recovery",
  graph_id: "web_agent",
  name: "Web 测试 AI 助手",
  config: { configurable: { project_identifier: "PR-1" } },
  created_at: "2027-04-09T00:00:00Z",
  updated_at: "2027-04-09T00:00:00Z",
  metadata: {},
  context: {},
  version: 1,
} as Assistant;

function Probe() {
  const chat = useChatContext();
  React.useEffect(() => {
    mocks.chat = chat;
  }, [chat]);
  return null;
}

function fixture(threadId = THREAD_ID) {
  const tree = (
    <ChatProvider activeAssistant={assistant} threadId={threadId}>
      <Probe />
      <ChatInterface assistant={assistant} />
    </ChatProvider>
  );
  const view = render(tree);
  return { ...view, rerender: (nextThreadId = threadId) => view.rerender(
    <ChatProvider activeAssistant={assistant} threadId={nextThreadId}>
      <Probe />
      <ChatInterface assistant={assistant} />
    </ChatProvider>,
  ) };
}

function chat(): ChatContextType {
  return mocks.chat as ChatContextType;
}

function runWithStatus(status: Run["status"], run = RUN) {
  return { ...run, status } as Run;
}

function createRun(run = RUN) {
  act(() => {
    mocks.isLoading = true;
    mocks.options?.onCreated?.(run);
  });
}

function finishRun(run = RUN) {
  act(() => {
    mocks.isLoading = false;
    mocks.options?.onFinish?.({ values: { messages: [] } } as ThreadState<any>, run);
  });
}

function emitProgress() {
  act(() => {
    mocks.options?.onCustomEvent?.({
      channel: "dsh_progress",
      kind: "tool_call",
      thread_id: THREAD_ID,
      tool_name: "mcp__playwright__browser_navigate",
      input_preview: { url: "https://example.test" },
    }, { namespace: undefined, mutate: vi.fn() });
  });
}

function limitMessage(id: string) {
  return { id, type: "ai", content: "本轮触及 80 次工具调用上限，你回复 继续 即可。" };
}

beforeEach(() => {
  mocks.options = null;
  mocks.chat = null;
  mocks.isLoading = false;
  mocks.error = undefined;
  mocks.messages = [];
  for (const fn of [mocks.getRun, mocks.submit, mocks.joinStream, mocks.stop]) fn.mockReset();
  mocks.getRun.mockResolvedValue(runWithStatus("running"));
  mocks.submit.mockResolvedValue(undefined);
  mocks.joinStream.mockResolvedValue(undefined);
  mocks.stop.mockResolvedValue(undefined);
  vi.stubGlobal("ResizeObserver", class {
    observe() {}
    disconnect() {}
  });
  vi.spyOn(console, "info").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
  Object.defineProperty(Element.prototype, "scrollTo", {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

describe("LangGraph 原运行断流恢复", () => {
  it("静默 EOF 且原 run 仍 running：保留进度且只重连原 run，不提交新任务", async () => {
    fixture();
    createRun();
    await act(async () => mocks.options?.onMetadataEvent?.(RUN));
    emitProgress();
    finishRun();

    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledExactlyOnceWith(THREAD_ID, RUN.run_id));
    expect(mocks.joinStream).toHaveBeenCalledExactlyOnceWith(RUN.run_id, undefined, {
      streamMode: ["values", "messages-tuple", "custom"],
    });
    expect(mocks.submit).not.toHaveBeenCalled();
    expect(chat().runRecovery).toMatchObject({
      kind: "reconnecting",
      runId: RUN.run_id,
      runStatus: "running",
      blocking: true,
    });
    expect(chat().runRecovery?.lastProgress).toContain("打开页面 https://example.test");
    expect(chat().runError).toBeNull();

    await act(async () => {
      mocks.isLoading = true;
      mocks.options?.onMetadataEvent?.(RUN);
    });
    expect(chat().runRecovery).toBeNull();
    expect(chat().runError).toBeNull();
  });

  it("SDK 未送达 finish/error 回调时，真实 loading 边沿仍核对原 run 并显示 unknown", async () => {
    const view = fixture();
    createRun();
    view.rerender();
    expect(chat().isLoading).toBe(true);
    mocks.getRun.mockRejectedValueOnce(new Error("Failed to fetch"));
    act(() => {
      mocks.isLoading = false;
      view.rerender();
    });

    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledExactlyOnceWith(THREAD_ID, RUN.run_id));
    expect(chat().runRecovery).toMatchObject({ kind: "unknown", runId: RUN.run_id, blocking: true });
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("SDK 已在消费原流时不重复 join，旧网络错误不再伪装成任务失败", async () => {
    fixture();
    createRun();
    mocks.error = new Error("Failed to fetch");
    act(() => mocks.options?.onFinish?.({ values: {} } as ThreadState<any>, RUN));

    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledOnce());
    expect(mocks.joinStream).not.toHaveBeenCalled();
    expect(chat().runRecovery).toBeNull();
    expect(chat().runError).toBeNull();
  });

  it("自动恢复两次后显示后台仍执行，手动仍可核对并继续原 run", async () => {
    fixture();
    createRun();
    for (const index of [1, 2, 3]) {
      finishRun();
      await waitFor(() => expect(mocks.getRun).toHaveBeenCalledTimes(index));
    }
    expect(mocks.joinStream).toHaveBeenCalledTimes(2);
    expect(chat().runRecovery).toMatchObject({ kind: "background-running", canReconnect: true });
    expect(chat().runRecovery?.detail).toContain("自动重连已尝试 2 次");

    await act(async () => chat().reconnectRun());
    expect(mocks.joinStream).toHaveBeenCalledTimes(3);
    expect(mocks.submit).not.toHaveBeenCalled();
    expect(mocks.joinStream.mock.calls.every(([runId]) => runId === RUN.run_id)).toBe(true);
  });

  it("成功终态可正常收尾", async () => {
    fixture();
    createRun();
    mocks.getRun.mockResolvedValue(runWithStatus("success"));
    finishRun();
    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledOnce());
    await waitFor(() => expect(chat().runRecovery).toBeNull());
    expect(chat().runError).toBeNull();
    expect(mocks.joinStream).not.toHaveBeenCalled();
  });

  it.each(["error", "timeout"] as const)("真实 %s 终态形成可见反馈，不自动重放", async (status) => {
    fixture();
    createRun();
    emitProgress();
    mocks.error = new Error("worker failed");
    mocks.getRun.mockResolvedValue(runWithStatus(status));
    finishRun();

    await waitFor(() => expect(chat().runRecovery?.kind).toBe("failed"));
    expect(chat().runRecovery).toMatchObject({ runStatus: status, blocking: false, canReconnect: false });
    expect(chat().runRecovery?.detail).toContain("worker failed");
    expect(screen.getByTestId("last-run-progress")).toHaveTextContent("打开页面");
    expect(mocks.joinStream).not.toHaveBeenCalled();
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("状态查询失败显示 unknown 与最后进度，禁止重复提交，但可显式重连", async () => {
    fixture();
    createRun();
    emitProgress();
    mocks.getRun.mockRejectedValueOnce(new Error("Failed to fetch"));
    finishRun();

    await waitFor(() => expect(chat().runRecovery?.kind).toBe("unknown"));
    expect(chat().runRecovery).toMatchObject({ blocking: true, canReconnect: true });
    expect(chat().runRecovery?.runStatus).toBeUndefined();
    expect(screen.getByRole("alert")).toHaveTextContent("最后已知进度");
    expect(screen.getByRole("alert")).toHaveTextContent(RUN.run_id);

    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "发送给AI助手的消息" });
    fireEvent.change(input, { target: { value: "不要重复执行" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByRole("button", { name: "发送消息" })).toBeDisabled();
    expect(mocks.submit).not.toHaveBeenCalled();
    expect(input).toHaveValue("不要重复执行");

    mocks.getRun.mockResolvedValueOnce(runWithStatus("running"));
    fireEvent.click(screen.getByRole("button", { name: "核对并重连原任务" }));
    await waitFor(() => expect(mocks.joinStream).toHaveBeenCalledOnce());
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("服务端返回不匹配的 run 时 fail closed", async () => {
    fixture();
    createRun();
    mocks.getRun.mockResolvedValue(runWithStatus("running", { ...RUN, run_id: "different-run" }));
    finishRun();
    await waitFor(() => expect(chat().runRecovery?.kind).toBe("unknown"));
    expect(chat().runRecovery?.detail).toContain("不匹配");
    expect(mocks.joinStream).not.toHaveBeenCalled();
  });

  it("切换对话后，迟到的查询和回调均不会恢复旧任务或污染新状态", async () => {
    let resolveRun!: (run: Run) => void;
    mocks.getRun.mockReturnValue(new Promise<Run>((resolve) => { resolveRun = resolve; }));
    const view = fixture();
    createRun();
    finishRun();
    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledOnce());
    expect(chat().runRecovery?.kind).toBe("checking");

    view.rerender(OTHER_THREAD_ID);
    expect(chat().runRecovery).toBeNull();
    act(() => mocks.options?.onFinish?.({ values: {} } as ThreadState<any>, RUN));
    await act(async () => resolveRun(runWithStatus("running")));

    expect(chat().runRecovery).toBeNull();
    expect(mocks.getRun).toHaveBeenCalledOnce();
    expect(mocks.joinStream).not.toHaveBeenCalled();
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("主动停止会失效尚未返回的状态查询，不自动重连", async () => {
    let resolveRun!: (run: Run) => void;
    mocks.getRun.mockReturnValue(new Promise<Run>((resolve) => { resolveRun = resolve; }));
    fixture();
    createRun();
    finishRun();
    await waitFor(() => expect(chat().runRecovery?.kind).toBe("checking"));
    act(() => chat().stopStream());
    await act(async () => resolveRun(runWithStatus("running")));
    expect(mocks.stop).toHaveBeenCalledOnce();
    expect(chat().runRecovery).toBeNull();
    expect(mocks.joinStream).not.toHaveBeenCalled();

    finishRun();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(mocks.getRun).toHaveBeenCalledOnce();
    expect(chat().runRecovery).toBeNull();
  });

  it("断流错误也走原 run 状态核对", async () => {
    fixture();
    createRun();
    act(() => {
      mocks.isLoading = false;
      mocks.options?.onError?.(new Error("socket hang up"), RUN);
    });
    await waitFor(() => expect(mocks.getRun).toHaveBeenCalledOnce());
    expect(mocks.joinStream).toHaveBeenCalledExactlyOnceWith(RUN.run_id, undefined, {
      streamMode: ["values", "messages-tuple", "custom"],
    });
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("join 请求本身失败时显示可重试的未知状态，不产生未处理 Promise", async () => {
    fixture();
    createRun();
    mocks.joinStream.mockRejectedValueOnce(new Error("join unavailable"));
    finishRun();
    await waitFor(() => expect(chat().runRecovery?.kind).toBe("unknown"));
    expect(chat().runRecovery?.detail).toContain("join unavailable");
    expect(chat().runRecovery?.canReconnect).toBe(true);
    expect(mocks.submit).not.toHaveBeenCalled();
  });

  it("自动续跑达到 10 次后形成可见上限状态，不再提交", async () => {
    const view = fixture();
    await waitFor(() => expect(mocks.submit).toHaveBeenCalledTimes(0));
    for (let index = 0; index < 10; index += 1) {
      const human = { id: `human-${index}`, type: "human", content: "继续" };
      act(() => { mocks.messages = [human]; });
      view.rerender();
      await waitFor(() => expect(chat().autoContinueIterations).toBe(index === 0 ? 0 : index));

      act(() => { mocks.messages = [human, limitMessage(`ai-${index}`)]; });
      view.rerender();
      await waitFor(() => expect(chat().autoContinueIterations).toBe(index + 1));
      expect(mocks.submit).toHaveBeenCalledTimes(index + 1);
      expect(mocks.submit.mock.calls.at(-1)?.[0]).toMatchObject({ messages: [{ type: "human", content: "继续" }] });
    }

    expect(chat().autoContinueLimitReached).toBe(true);
    expect(screen.getByRole("alert")).toHaveTextContent("自动续跑已达 10 次安全上限");
    view.rerender();
    expect(mocks.submit).toHaveBeenCalledTimes(10);
  });
});
