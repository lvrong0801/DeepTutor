import * as React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Assistant } from "@langchain/langgraph-sdk";
import { ChatProvider } from "@/features/testlab/legacy/providers/ChatProvider";
import { ChatInterface } from "@/features/testlab/legacy/components/langgraph/ChatInterface";

const STORAGE_KEY = "testlab.chat.llm-selection.v1";

const mocks = vi.hoisted(() => ({ submit: vi.fn() }));

vi.mock("@langchain/langgraph-sdk/react", () => ({
  useStream: () => ({
    get values() {
      return { messages: [], todos: [], files: {}, ui: [] };
    },
    get messages() {
      return [];
    },
    error: undefined,
    isLoading: false,
    isThreadLoading: false,
    interrupt: undefined,
    submit: mocks.submit,
    stop: vi.fn(),
    joinStream: vi.fn(),
    getMessagesMetadata: vi.fn(),
  }),
}));

vi.mock("@/features/testlab/legacy/providers/ClientProvider", () => ({
  useClient: () => ({ runs: { get: vi.fn() } }),
}));

vi.mock("use-stick-to-bottom", () => ({
  useStickToBottom: () => ({
    scrollRef: { current: null },
    contentRef: { current: null },
  }),
}));

vi.mock("@/features/testlab/legacy/components/langgraph/ChatMessage", () => ({
  ChatMessage: () => null,
}));

vi.mock("@/components/chat/home/DshAttachmentRail", () => ({
  DshAttachmentRail: () => null,
}));

vi.mock("@/lib/llm-options", () => ({
  listLLMOptions: async () => ({
    active: { profile_id: "profile-default", model_id: "model-default" },
    options: [
      {
        profile_id: "profile-default",
        model_id: "model-default",
        profile_name: "new-api 内部网关",
        model_name: "kimi-k3",
        model: "kimi-k3",
        provider: "openai",
        is_active_default: true,
      },
      {
        profile_id: "profile-a",
        model_id: "model-a",
        profile_name: "new-api 内部网关",
        model_name: "deepseek-v4.1-flash",
        model: "deepseek-v4.1-flash",
        provider: "openai",
        is_active_default: false,
      },
    ],
  }),
  sameLLMSelection: (a: any, b: any) =>
    Boolean(
      a?.profile_id &&
        b?.profile_id &&
        a.profile_id === b.profile_id &&
        a.model_id === b.model_id,
    ),
  llmSelectionKey: (selection: any) =>
    selection?.profile_id && selection?.model_id
      ? `${selection.profile_id}:${selection.model_id}`
      : "",
}));

const assistant = {
  assistant_id: "assistant-model-picker",
  graph_id: "web_agent",
  name: "Web 测试 AI 助手",
  config: { configurable: { project_identifier: "PR-1" } },
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
  metadata: {},
  context: {},
  version: 1,
} as Assistant;

function renderChat() {
  return render(
    <ChatProvider activeAssistant={assistant}>
      <ChatInterface assistant={assistant} />
    </ChatProvider>,
  );
}

async function submitMessage(text: string) {
  const textarea = screen.getByLabelText("发送给AI助手的消息");
  fireEvent.change(textarea, { target: { value: text } });
  fireEvent.submit(textarea.closest("form") as HTMLFormElement);
  await waitFor(() => expect(mocks.submit).toHaveBeenCalled());
  const [, options] = mocks.submit.mock.calls.at(-1) as [unknown, Record<string, any>];
  return options;
}

beforeEach(() => {
  window.localStorage.clear();
  mocks.submit.mockReset();
  // jsdom 没有实现 scrollTo，输入区挂载后会调用它做自动滚动。
  Element.prototype.scrollTo = () => {};
});

describe("对话框模型选择", () => {
  it("选中的模型随消息下发给后端", async () => {
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ profile_id: "profile-a", model_id: "model-a" }),
    );
    renderChat();

    const options = await submitMessage("你好");

    expect(options.context).toMatchObject({
      llm_profile_id: "profile-a",
      llm_model_id: "model-a",
    });
    // 平台上下文仍然照常下发，模型选择只是附加项。
    expect(options.context.project_identifier).toBe("PR-1");
  });

  it("未选择模型时不附加覆盖参数，保持跟随平台默认", async () => {
    renderChat();

    const options = await submitMessage("你好");

    expect(options.context).not.toHaveProperty("llm_profile_id");
    expect(options.context).not.toHaveProperty("llm_model_id");
  });

  it("存储里的模型已被删除时退回跟随默认", async () => {
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ profile_id: "profile-gone", model_id: "model-gone" }),
    );
    renderChat();

    // 候选项是异步拉取的：先等失效选择被清掉，再发消息。
    await waitFor(() => expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull());

    const options = await submitMessage("你好");

    expect(options.context).not.toHaveProperty("llm_profile_id");
  });

  it("输入区右下角展示当前生效的模型", async () => {
    renderChat();

    await waitFor(() => {
      const label = document.querySelector("[data-toolbar-label]");
      expect(label?.textContent).toContain("kimi-k3");
    });
  });
});
