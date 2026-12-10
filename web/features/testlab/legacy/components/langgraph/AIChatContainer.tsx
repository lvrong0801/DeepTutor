"use client";

import React, { useCallback, useState } from "react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import { Assistant } from "@langchain/langgraph-sdk";
import { MessagesSquare, Minus, SquarePen, X } from "lucide-react";
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from "@/features/testlab/legacy/components/ui/resizable";
import { ThreadList } from "./ThreadList";
import { ChatProvider } from "@/features/testlab/legacy/providers/ChatProvider";
import { ChatInterface } from "./ChatInterface";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";
import { usePersistentThreadId, writeStoredThread } from "@/features/testlab/legacy/hooks/usePersistentThreadId";

interface AIChatContainerProps {
  assistant: Assistant;
  initialPrompt?: string;
  onClose?: () => void;
  onMinimize?: () => void;
  createNewThread?: boolean;
  title?: string;
  threadStorageKey?: string;
  onThreadChange?: (threadId: string | null) => void;
  onTestCaseCreated?: () => void; // 测试用例创建后的回调（已废弃）
  onTestCreated?: () => void; // 通用回调：测试创建后调用
}

// RAG 开关:状态持久化到 localStorage,生效方式是注入 assistant.config.configurable.enable_rag
const RAG_TOGGLE_STORAGE_KEY = "ai-chat:enable-rag";

function readStoredRagEnabled(fallback: boolean): boolean {
  if (typeof window === "undefined") return fallback;
  const stored = window.localStorage.getItem(RAG_TOGGLE_STORAGE_KEY);
  return stored === null ? fallback : stored === "true";
}

// 2026-11-12: "新建对话"按钮——永远可点。
// 历史设计 disabled={!threadId} 的本意是"已经是新对话时禁点",但任何导致
// threadId 同步滞后的 SDK 改动都会把按钮锁死(尤其 2026-11-12 的修复链)。
// 新语义:总是可点;点击一定产生 setThreadId(null) 调用,下游 useChat effect 判定
// 是否真变化并清空 sdkSyncedThreadIdRef,从而走"全新对话"流程。
// 即便 threadId 已经是 null 也允许点击——视觉一致性 > 防呆。
function NewChatButton({
  threadId,
  onNewChat,
}: {
  threadId: string | null;
  onNewChat: () => void;
}) {
  return (
    <Button
      variant="outline"
      size="sm"
      onClick={onNewChat}
      title={
        threadId
          ? "开始一个新对话(当前对话历史保留在左侧列表)"
          : "新建对话(将清空当前未保存的内容)"
      }
      className="border-[#2F6868] bg-[#2F6868] text-white hover:bg-[#2F6868]/80"
    >
      <SquarePen className="mr-2 h-4 w-4" />
      新建对话
    </Button>
  );
}

export function AIChatContainer({
  assistant,
  initialPrompt,
  onClose,
  onMinimize,
  createNewThread = false,
  title = "AI 测试用例生成",
  threadStorageKey = "global",
  onThreadChange,
  onTestCaseCreated,
  onTestCreated,
}: AIChatContainerProps) {
  // 挂载即恢复；pagehide 前同步保存，Chrome 重开后仍能找回原 thread。
  // 只保存轻量 ID，普通消息由 LangGraph 恢复，临时过程回放不写入 localStorage。
  const [threadId, setThreadId, setChatThreadId] = usePersistentThreadId({
    // Assistant versions can share one graph/thread history. Keep the storage
    // key stable when resume resolves a legacy graph slug to its actual UUID.
    storageKey: `ai-chat:thread:${threadStorageKey}:${assistant.graph_id}`,
    reset: createNewThread,
  });
  const onThreadChangeRef = React.useRef(onThreadChange);
  React.useEffect(() => {
    onThreadChangeRef.current = onThreadChange;
  }, [onThreadChange]);
  const persistChatThread = useCallback((value: string | null) => {
    setChatThreadId(value);
    writeStoredThread(`ai-chat:thread:${threadStorageKey}:${assistant.graph_id}`, value);
    // Persist inside the SDK callback, not only in a later effect. A browser
    // reload can arrive before React commits the newly assigned thread.
    if (value) onThreadChangeRef.current?.(value);
  }, [setChatThreadId, threadStorageKey, assistant.graph_id]);
  React.useEffect(() => {
    // A trigger action may create its first thread only after the initial prompt
    // is sent. Persist that newly assigned thread instead of the previous task.
    if (threadId) {
      // The backend ID is assigned inside the SDK. Keep the lightweight route
      // in the same update, including a prompt-triggered brand-new thread.
      writeStoredThread(`ai-chat:thread:${threadStorageKey}:${assistant.graph_id}`, threadId);
      onThreadChangeRef.current?.(threadId);
    }
  }, [threadId, threadStorageKey, assistant.graph_id]);

  const [sidebar, setSidebar] = useState<string | null>(null);
  const [mutateThreads, setMutateThreads] = useState<(() => void) | null>(null);
  const [interruptCount, setInterruptCount] = useState(0);
  const { langgraphToken } = useAuth();

  const defaultRag = Boolean(
    (assistant.config?.configurable as Record<string, unknown> | undefined)
      ?.enable_rag ?? true
  );
  const [enableRag, setEnableRag] = useState(() =>
    readStoredRagEnabled(defaultRag)
  );

  // 开关只影响发送时注入的运行时上下文,assistant 其余配置原样透传
  const effectiveAssistant = React.useMemo<Assistant>(
    () => ({
      ...assistant,
      config: {
        ...assistant.config,
        configurable: {
          ...(assistant.config?.configurable as Record<
            string,
            unknown
          > | undefined),
          enable_rag: enableRag,
        },
      },
    }),
    [assistant, enableRag]
  );

  const handleRagChange = useCallback((checked: boolean) => {
    setEnableRag(checked);
    window.localStorage.setItem(RAG_TOGGLE_STORAGE_KEY, String(checked));
  }, []);

  // 合并回调函数
  const handleTestCreated = useCallback(() => {
    onTestCaseCreated?.();
    onTestCreated?.();
  }, [onTestCaseCreated, onTestCreated]);

  // 如果需要创建新对话，清除 threadId
  React.useEffect(() => {
    if (createNewThread) {
      // 触发式动作（生成/执行）必须开新对话，不被持久化恢复拉回旧任务。
      setThreadId(null);
    }
  }, [createNewThread, setThreadId]);

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col">
      {/* 标题栏 */}
      <header className="ai-chat-header flex min-h-14 shrink-0 items-center justify-between gap-2 border-b border-border px-4 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-4">
          <h1 className="min-w-0 truncate text-base font-semibold leading-6">{title}</h1>
          <label
            className="ai-chat-rag flex shrink-0 cursor-pointer items-center gap-2 text-sm text-muted-foreground"
            title="开启后,生成用例前会先检索 RAG 知识库"
          >
            <Switch checked={enableRag} onCheckedChange={handleRagChange} />
            RAG 检索
          </label>
          {!sidebar && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setSidebar("1")}
              className="rounded-md border border-border bg-card p-2 text-foreground hover:bg-accent"
            >
              <MessagesSquare className="mr-2 h-4 w-4" />
              对话列表
              {interruptCount > 0 && (
                <span className="ml-2 inline-flex min-h-4 min-w-4 items-center justify-center rounded-full bg-destructive px-1 text-[10px] text-destructive-foreground">
                  {interruptCount}
                </span>
              )}
            </Button>
          )}
        </div>
        <div className="flex items-center gap-2">
          {/*<div className="text-xs text-muted-foreground">*/}
          {/*  <span className="font-medium">助手:</span> {assistant.assistant_id}*/}
          {/*</div>*/}
          {/* 2026-11-12: 不再用 disabled={!threadId} 限制——
              设计成"已经是新对话=禁点"会让我后续 threadId 同步逻辑出错时按钮整死。
              改成"总是可点,点击时会先 stop 后端 run 再 reset 到 null",
              视觉一致性靠外观变化而不是 disabled。 */}
          <NewChatButton threadId={threadId} onNewChat={() => setThreadId(null)} />
          {onMinimize && (
            <button
              type="button"
              aria-label="最小化"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                e.nativeEvent.stopImmediatePropagation();
                onMinimize();
              }}
              className="inline-flex h-9 w-9 items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors hover:bg-accent hover:text-accent-foreground"
              title="最小化"
            >
              <Minus className="h-4 w-4" />
            </button>
          )}
          {onClose && (
            <button
              type="button"
              aria-label="关闭"
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                e.nativeEvent.stopImmediatePropagation();
                onClose();
              }}
              className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors hover:bg-accent hover:text-accent-foreground h-9 w-9"
              title="关闭"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </header>

      {/* 主内容区 */}
      <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
        <ResizablePanelGroup
          orientation="horizontal"
        >
          {sidebar && (
            <>
              <ResizablePanel
                defaultSize={30}
                minSize={30}
                className="relative"
              >
                <ThreadList
                  currentThreadId={threadId}
                  // 列表按线程 metadata.graph_id(图名) 过滤。恢复入口拿到的是
                  // 真实 assistant 记录,其 assistant_id 是 UUID,拿它当图名过滤
                  // 会恒返回 0 条(表现为对话列表空白),故优先用 graph_id。
                  assistantId={assistant.graph_id || assistant.assistant_id}
                  onThreadSelect={setThreadId}
                  onClearThread={() => setThreadId(null)}
                  onMutateReady={(fn) => setMutateThreads(() => fn)}
                  onClose={() => setSidebar(null)}
                  onInterruptCountChange={setInterruptCount}
                  token={langgraphToken ?? undefined}
                />
              </ResizablePanel>
              <ResizableHandle withHandle className="w-1 bg-border hover:bg-primary/20" />
            </>
          )}

          <ResizablePanel
            defaultSize={70}
            className="relative flex flex-col"
          >
            {/* 2026-11-12 移除 key=threadId 重挂载策略:
                之前的 key=threadId 设计(SEE 2026-11-11 注释)在 threadId null→newId 时
                会把整个 Provider remount,导致 SDK 刚 submit 创建出新 thread、开始流
                出 messages 的那一刻整个 StreamManager 被丢弃,messages 永久空白。
                新的方案:Provider 常驻,在 useChat 内部用 sdkSyncedThreadIdRef 把
                "外部 prop null + SDK 内部已建 thread"的中间态短暂桥接起来,SDK 的
                useEffect[threadId] 看到的是个稳定 id 而不是 null→newId,不会 clear
                stream。用户真正想"新开"时,靠 ChatInterface 内部 newChat sendMessage
                而不是靠 remount。 */}
            <ChatProvider
              activeAssistant={effectiveAssistant}
              onHistoryRevalidate={() => mutateThreads?.()}
              onTestCaseCreated={handleTestCreated}
              threadId={threadId}
              onThreadId={persistChatThread}
            >
              <ChatInterface
                assistant={effectiveAssistant}
                initialPrompt={initialPrompt}
              />
            </ChatProvider>
          </ResizablePanel>
        </ResizablePanelGroup>
      </div>
    </div>
  );
}

