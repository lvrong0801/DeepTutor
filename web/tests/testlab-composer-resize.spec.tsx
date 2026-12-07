import * as React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Assistant } from "@langchain/langgraph-sdk";
import { ChatInterface } from "@/features/testlab/legacy/components/langgraph/ChatInterface";

const HEIGHT_KEY = "ai-chat:composer-height";
const sendMessage = vi.fn();
const chatContext = {
  stream: undefined,
  messages: [],
  todos: [],
  files: {},
  ui: [],
  setFiles: vi.fn(),
  isLoading: false,
  isThreadLoading: false,
  interrupt: undefined,
  sendMessage,
  stopStream: vi.fn(),
  resumeInterrupt: vi.fn(),
  runError: undefined,
  newChat: vi.fn(),
};

vi.mock("@/features/testlab/legacy/providers/ChatProvider", () => ({
  useChatContext: () => chatContext,
}));
vi.mock("use-stick-to-bottom", () => ({
  useStickToBottom: () => ({ scrollRef: { current: null }, contentRef: { current: null } }),
}));

const assistant = {
  assistant_id: "assistant-isolated",
  graph_id: "web_agent",
  name: "Web 测试 AI 助手",
  config: {},
} as Assistant;

function heightOf(input: HTMLElement): number {
  return Number.parseFloat(input.style.height);
}

function measuredHeight(element: Element): number {
  const styleHeight = Number.parseFloat((element as HTMLElement).style.height);
  return styleHeight || 0;
}

let notifyResize: ResizeObserverCallback;
function nativeResize(input: HTMLTextAreaElement, height: number) {
  input.style.height = `${height}px`;
  act(() => notifyResize(
    [{ contentRect: { width: 400 } } as ResizeObserverEntry],
    {} as ResizeObserver,
  ));
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: ResizeObserverCallback) { notifyResize = callback; }
    observe() {}
    disconnect() {}
  });
  sendMessage.mockClear();
  localStorage.clear();
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    return measuredHeight(this);
  });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const height = measuredHeight(this);
    return {
      width: 400,
      height,
      top: 0,
      right: 400,
      bottom: height,
      left: 0,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect;
  });
  vi.spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLTextAreaElement) {
    return Math.max(32, this.value.split("\n").length * 24 + 8);
  });
  // Resizing is native; no synthetic pointer-capture implementation is needed.
});

describe("测试平台 AI 助手输入框高度", () => {
  it("默认显示完整两行，继续输入和发送消息不会丢失内容", () => {
    render(<ChatInterface assistant={assistant} />);
    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "发送给AI助手的消息" });
    expect(input).toHaveStyle({ height: "70px", overflowY: "hidden" });
    expect(input).toHaveClass("flex-none");
    expect(input.closest("form")).toHaveClass("shrink-0", "min-h-0");
    expect(input).toHaveClass("resize-y", "w-full", "flex-none");
    expect(input).toHaveAttribute("title", "拖动右下角调整输入框高度；超出高度的内容可滚动查看");
    expect(screen.queryByRole("separator")).not.toBeInTheDocument();
    expect(screen.queryByText("调整高度")).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: "第一行\n第二行" } });
    expect(input).toHaveStyle({ height: "70px", overflowY: "hidden" });
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(sendMessage).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: "第一行\n第二行\n第三行\n第四行\n第五行\n第六行\n第七行\n第八行\n第九行" } });
    expect(input).toHaveStyle({ height: "200px", overflowY: "auto" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(sendMessage).toHaveBeenCalledOnce();
    expect(input).toHaveValue("");
    expect(input).toHaveStyle({ height: "70px" });
  });

  it("与主聊天框一致：原生右下角拖大拖小，结束后只保存高度", () => {
    const view = render(<ChatInterface assistant={assistant} />);
    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "发送给AI助手的消息" });

    nativeResize(input, 150);
    expect(input).toHaveStyle({ height: "150px", overflowY: "hidden" });
    expect(localStorage.getItem(HEIGHT_KEY)).toBe("150");
    nativeResize(input, 96);
    expect(localStorage.getItem(HEIGHT_KEY)).toBe("96");
    nativeResize(input, 240);
    expect(localStorage.getItem(HEIGHT_KEY)).toBe("240");
    expect(input).toHaveStyle({ height: "240px" });

    view.unmount();
    render(<ChatInterface assistant={assistant} />);
    expect(heightOf(screen.getByRole("textbox", { name: "发送给AI助手的消息" }))).toBe(240);
    expect(localStorage.getItem(HEIGHT_KEY)).toBe("240");
    expect(localStorage.getItem(HEIGHT_KEY)).not.toContain("第一行");
  });

  it("原生拖动后输入不会遮挡内容，超过所选高度时内部滚动", () => {
    render(<ChatInterface assistant={assistant} />);
    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "发送给AI助手的消息" });
    nativeResize(input, 128);
    fireEvent.change(input, { target: { value: "第一行\n第二行\n第三行\n第四行" } });
    expect(input).toHaveStyle({ height: "128px", overflowY: "hidden" });
    fireEvent.change(input, { target: { value: "第一行\n第二行\n第三行\n第四行\n第五行\n第六行\n第七行" } });
    expect(input).toHaveStyle({ height: "128px", overflowY: "auto" });
    fireEvent.change(input, { target: { value: "" } });
    expect(input).toHaveStyle({ height: "128px", overflowY: "hidden" });
  });

  it("损坏、过期的高度及存储权限失败都不会中断消息输入", () => {
    localStorage.setItem(HEIGHT_KEY, "-80");
    const view = render(<ChatInterface assistant={assistant} />);
    expect(screen.getByRole("textbox", { name: "发送给AI助手的消息" })).toHaveStyle({ height: "70px" });
    view.unmount();

    localStorage.clear();
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("storage denied"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("storage denied"); });
    render(<ChatInterface assistant={assistant} />);
    const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "发送给AI助手的消息" });
    nativeResize(input, 104);
    expect(input).toHaveStyle({ height: "104px" });
    fireEvent.change(input, { target: { value: "未发送的草稿\n仍然可以编辑" } });
    expect(input).toHaveValue("未发送的草稿\n仍然可以编辑");
  });
});
