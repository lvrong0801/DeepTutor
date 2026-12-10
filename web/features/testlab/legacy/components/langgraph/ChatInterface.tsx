"use client";

import React, {
  useState,
  useRef,
  useCallback,
  useMemo,
  useEffect,
  FormEvent,
  Fragment,
} from "react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Square,
  ArrowUp,
  CheckCircle,
  Clock,
  Circle,
  CircleAlert,
  FileIcon,
  Plus,
  Loader2,
  RefreshCw,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ChatMessage } from "@/features/testlab/legacy/components/langgraph/ChatMessage";
import type {
  TodoItem,
  ToolCall,
  ActionRequest,
  ReviewConfig,
} from "@/features/testlab/legacy/lib/langgraph/types";
import { Assistant, Message } from "@langchain/langgraph-sdk";
import { extractStringFromMessageContent } from "@/features/testlab/legacy/lib/langgraph/utils";
import { useChatContext } from "@/features/testlab/legacy/providers/ChatProvider";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { useStickToBottom } from "use-stick-to-bottom";
import { FilesPopover } from "@/features/testlab/legacy/components/langgraph/TasksFilesSidebar";
import { parseAssistantSourceFile, SOURCE_FILE_ACCEPT } from "@/features/testlab/legacy/lib/api/testcase-gen";
import { useAutoSizedTextarea } from "@/lib/use-auto-sized-textarea";
import { DshAttachmentRail, type ComposerAttachmentItem } from "@/components/chat/home/DshAttachmentRail";
import ModelSelector from "@/components/chat/home/ModelSelector";
import { buildAssistantSourcesMessage, readyToSendAttachments } from "@/features/testlab/legacy/lib/composer-attachments";

const COMPOSER_HEIGHT_KEY = "ai-chat:composer-height";
const COMPOSER_MIN_HEIGHT = 70;
const COMPOSER_MAX_HEIGHT = 200;

interface ChatInterfaceProps {
  assistant: Assistant | null;
  initialPrompt?: string;
  /** 传入项目 identifier 时启用文档上传(解析为文本随消息发送) */
  uploadProjectId?: string;
}

const getStatusIcon = (status: TodoItem["status"], className?: string) => {
  switch (status) {
    case "completed":
      return (
        <CheckCircle
          size={16}
          className={cn("text-success/80", className)}
        />
      );
    case "in_progress":
      return (
        <Clock
          size={16}
          className={cn("text-warning/80", className)}
        />
      );
    default:
      return (
        <Circle
          size={16}
          className={cn("text-tertiary/70", className)}
        />
      );
  }
};

export const ChatInterface = React.memo<ChatInterfaceProps>(({ assistant, initialPrompt, uploadProjectId }) => {
  const [metaOpen, setMetaOpen] = useState<"tasks" | "files" | null>(null);
  const tasksContainerRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const [input, setInput] = useState("");
  useAutoSizedTextarea(textareaRef, input, {
    min: COMPOSER_MIN_HEIGHT,
    max: COMPOSER_MAX_HEIGHT,
    resizable: true,
    storageKey: COMPOSER_HEIGHT_KEY,
  });
  const [attachments, setAttachments] = useState<Array<ComposerAttachmentItem & {
    file: File;
    parsedText?: string;
    attachmentId?: string;
  }>>([]);
  const previewsRef = useRef<Record<string, string>>({});
  useEffect(() => () => {
    Object.values(previewsRef.current).forEach(url => URL.revokeObjectURL(url));
  }, []);
  const uploadBusy = attachments.some(item => item.status === "uploading");
  const attachmentsPending = !readyToSendAttachments(attachments);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const { scrollRef, contentRef } = useStickToBottom();
  const initialPromptSentRef = useRef(false);
  const sendMessageRef = useRef<((content: string) => void) | null>(null);

  const {
    stream,
    messages,
    todos,
    files,
    ui,
    setFiles,
    isLoading,
    isThreadLoading,
    interrupt,
    sendMessage,
    stopStream,
    resumeInterrupt,
    runError,
    runRecovery,
    reconnectRun,
    autoContinueLimitReached,
    newChat,
    // 默认值兜底：宿主（含测试替身）未提供模型选择器状态时，输入区照常可用。
    llmSelection = null,
    setLLMSelection = () => {},
    llmOptions = [],
    llmActiveDefault = null,
    llmOptionsLoading = false,
    llmOptionsError = false,
  } = useChatContext();

  // 保持 sendMessage 的最新引用
  React.useEffect(() => {
    sendMessageRef.current = sendMessage;
  }, [sendMessage]);

  const runMayBeActive = runRecovery?.blocking ?? false;
  const submitDisabled = isLoading || runMayBeActive || !assistant;

  const handlePickFiles = useCallback((files: File[]) => {
    if (uploadBusy || isLoading || runMayBeActive || !assistant?.graph_id) return;
    for (const file of files) {
      const id = crypto.randomUUID();
      const image = file.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp|gif)$/i.test(file.name);
      if (image) previewsRef.current[id] = URL.createObjectURL(file);
      setAttachments(previous => [...previous, {
        id, file, filename: file.name, kind: image ? "image" : "file",
        size: file.size, previewUrl: previewsRef.current[id], status: "uploading",
      }]);
      void parseAssistantSourceFile(file, assistant, uploadProjectId).then(result => {
        setAttachments(previous => previous.map(item => item.id === id ? {
          ...item, status: "ready", parsedText: result.text, attachmentId: result.attachment_id,
          detail: `${result.chars} 字${result.truncated ? "，原文超长已截断" : "，已保存并解析"}`,
        } : item));
      }).catch((error: unknown) => {
        const message = (error as Error).message || "解析失败";
        setAttachments(previous => previous.map(item => item.id === id ? {
          ...item, status: "error", error: message,
        } : item));
      });
    }
    if (fileInputRef.current) fileInputRef.current.value = "";
  }, [assistant, uploadProjectId, uploadBusy, isLoading, runMayBeActive]);

  const removeAttachment = useCallback((id: string) => {
    const preview = previewsRef.current[id];
    if (preview) URL.revokeObjectURL(preview);
    delete previewsRef.current[id];
    setAttachments(previous => previous.filter(item => item.id !== id));
  }, []);

  const handleSubmit = useCallback(
    (e?: FormEvent) => {
      e?.preventDefault();
      const messageText = input.trim();
      if ((!messageText && attachments.length === 0) || isLoading || submitDisabled || attachmentsPending) return;
      const content = buildAssistantSourcesMessage(messageText, attachments);
      sendMessage(content);
      setInput("");
      for (const item of attachments) {
        const preview = previewsRef.current[item.id];
        if (preview) URL.revokeObjectURL(preview);
      }
      previewsRef.current = {};
      setAttachments([]);
    },
    [input, attachments, attachmentsPending, isLoading, sendMessage, setInput, submitDisabled]
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (submitDisabled) return;
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleSubmit();
      }
    },
    [handleSubmit, submitDisabled]
  );

  // 当 initialPrompt 改变时重置标记
  React.useEffect(() => {
    initialPromptSentRef.current = false;
  }, [initialPrompt]);

  // 自动发送初始提示词
  // 注意:不能用 setTimeout 延迟发送——React StrictMode 下 effect 先执行后清理
  // 再执行,定时器会被首轮 cleanup 清掉而 sent 标记已置位,导致提示词永不发送
  React.useEffect(() => {
    if (
      initialPrompt &&
      !isLoading &&
      !isThreadLoading &&
      !runMayBeActive &&
      assistant &&
      messages.length === 0 &&
      !initialPromptSentRef.current
    ) {
      // 标记为已发送，防止重复
      initialPromptSentRef.current = true;
      sendMessageRef.current?.(initialPrompt);
    }
  }, [initialPrompt, isLoading, isThreadLoading, assistant, messages.length, runMayBeActive]);

  // 缓存 message UI 映射，避免每次渲染都 O(n*m) filter
  const messageUiMap = useMemo(() => {
    const nextMap = new Map<string, any[]>();

    if (!ui) {
      return nextMap;
    }

    ui.forEach((item: any) => {
      const messageId = item.metadata?.message_id;
      if (!messageId) {
        return;
      }

      const existing = nextMap.get(messageId);
      if (existing) {
        existing.push(item);
      } else {
        nextMap.set(messageId, [item]);
      }
    });

    return nextMap;
  }, [ui]);

  const processedMessages = useMemo(() => {
    const messageMap = new Map<
      string,
      { message: Message; toolCalls: ToolCall[] }
    >();

    messages.forEach((message: Message) => {
      if (message.type === "ai") {
        const toolCallsInMessage: Array<{
          id?: string;
          function?: { name?: string; arguments?: unknown };
          name?: string;
          type?: string;
          args?: unknown;
          input?: unknown;
        }> = [];

        if (
          message.additional_kwargs?.tool_calls &&
          Array.isArray(message.additional_kwargs.tool_calls)
        ) {
          toolCallsInMessage.push(...message.additional_kwargs.tool_calls);
        } else if (message.tool_calls && Array.isArray(message.tool_calls)) {
          toolCallsInMessage.push(
            ...message.tool_calls.filter(
              (toolCall: { name?: string }) => toolCall.name !== ""
            )
          );
        } else if (Array.isArray(message.content)) {
          const toolUseBlocks = message.content.filter(
            (block: { type?: string }) => block.type === "tool_use"
          );
          toolCallsInMessage.push(...toolUseBlocks);
        }

        const toolCallsWithStatus = toolCallsInMessage.map(
          (toolCall: {
            id?: string;
            function?: { name?: string; arguments?: unknown };
            name?: string;
            type?: string;
            args?: unknown;
            input?: unknown;
          }) => {
            const name =
              toolCall.function?.name ||
              toolCall.name ||
              toolCall.type ||
              "unknown";
            const args =
              toolCall.function?.arguments ||
              toolCall.args ||
              toolCall.input ||
              {};
            return {
              id: toolCall.id || `tool-${Math.random()}`,
              name,
              args,
              status: interrupt ? "interrupted" : ("pending" as const),
            } as ToolCall;
          }
        );

        messageMap.set(message.id!, {
          message,
          toolCalls: toolCallsWithStatus,
        });
      } else if (message.type === "tool") {
        const toolCallId = message.tool_call_id;
        if (!toolCallId) {
          return;
        }

        for (const [, data] of Array.from(messageMap.entries())) {
          const toolCallIndex = data.toolCalls.findIndex(
            (tc: ToolCall) => tc.id === toolCallId
          );
          if (toolCallIndex === -1) {
            continue;
          }

          data.toolCalls[toolCallIndex] = {
            ...data.toolCalls[toolCallIndex],
            status: "completed" as const,
            result: extractStringFromMessageContent(message),
          };
          break;
        }
      } else if (message.type === "human") {
        messageMap.set(message.id!, {
          message,
          toolCalls: [],
        });
      }
    });

    const processedArray = Array.from(messageMap.values());
    return processedArray.map((data, index) => {
      const prevMessage = index > 0 ? processedArray[index - 1].message : null;
      return {
        ...data,
        showAvatar: data.message.type !== prevMessage?.type,
      };
    });
  }, [messages, interrupt]);

  const groupedTodos = {
    in_progress: todos.filter((t) => t.status === "in_progress"),
    pending: todos.filter((t) => t.status === "pending"),
    completed: todos.filter((t) => t.status === "completed"),
  };

  const hasTasks = todos.length > 0;
  const hasFiles = Object.keys(files).length > 0;

  // Parse out any action requests or review configs from the interrupt
  const actionRequestsMap: Map<string, ActionRequest> | null = useMemo(() => {
    const actionRequests =
      interrupt?.value && (interrupt.value as any)["action_requests"];
    if (!actionRequests) return new Map<string, ActionRequest>();
    return new Map(actionRequests.map((ar: ActionRequest) => [ar.name, ar]));
  }, [interrupt]);

  const reviewConfigsMap: Map<string, ReviewConfig> | null = useMemo(() => {
    const reviewConfigs =
      interrupt?.value && (interrupt.value as any)["review_configs"];
    if (!reviewConfigs) return new Map<string, ReviewConfig>();
    return new Map(
      reviewConfigs.map((rc: ReviewConfig) => [rc.actionName, rc])
    );
  }, [interrupt]);

  const lastMessageId = processedMessages.at(-1)?.message.id;

  // requestAnimationFrame 滚动优化
  useEffect(() => {
    const scrollElement = scrollRef.current;
    if (!scrollElement) return;

    const frameId = window.requestAnimationFrame(() => {
      scrollElement.scrollTo({
        top: scrollElement.scrollHeight,
        behavior: isLoading ? "auto" : "smooth",
      });
    });

    return () => window.cancelAnimationFrame(frameId);
  }, [lastMessageId, processedMessages.length, isLoading, scrollRef]);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div
        className="flex-1 overflow-y-auto overflow-x-hidden overscroll-contain"
        ref={scrollRef}
      >
        <div
          className="mx-auto w-full max-w-[1024px] px-4 pb-6 pt-4 lg:px-6"
          ref={contentRef}
        >
          {isThreadLoading ? (
            <div className="flex items-center justify-center p-8">
              <p className="text-muted-foreground">加载中...</p>
            </div>
          ) : (
            <>
              {processedMessages.map((data, index) => {
                const messageUi = messageUiMap.get(data.message.id ?? "");
                const isLastMessage = index === processedMessages.length - 1;
                return (
                  <ChatMessage
                    key={data.message.id}
                    message={data.message}
                    toolCalls={data.toolCalls}
                    isLoading={isLoading}
                    isStreaming={isLastMessage && isLoading}
                    actionRequestsMap={
                      isLastMessage ? actionRequestsMap : undefined
                    }
                    reviewConfigsMap={
                      isLastMessage ? reviewConfigsMap : undefined
                    }
                    ui={messageUi}
                    stream={isLastMessage ? stream : undefined}
                    onResumeInterrupt={
                      isLastMessage ? resumeInterrupt : undefined
                    }
                    graphId={isLastMessage ? assistant?.graph_id : undefined}
                  />
                );
              })}
              {runRecovery && (
                <section
                  role={runRecovery.kind === "failed" || runRecovery.kind === "unknown" ? "alert" : "status"}
                  aria-live={runRecovery.kind === "checking" ? "off" : "polite"}
                  data-run-id={runRecovery.runId}
                  data-run-status={runRecovery.runStatus ?? "unknown"}
                  className={cn(
                    "mt-4 rounded-lg border px-4 py-3 text-sm",
                    runRecovery.kind === "failed"
                      ? "border-destructive/40 bg-destructive/10"
                      : "border-warning/40 bg-warning/10",
                  )}
                >
                  <div className="flex items-start gap-2">
                    {runRecovery.kind === "checking" || runRecovery.kind === "reconnecting"
                      ? <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin" aria-hidden="true" />
                      : <CircleAlert className={cn("mt-0.5 h-4 w-4 shrink-0", runRecovery.kind === "failed" && "text-destructive")} aria-hidden="true" />}
                    <div className="min-w-0 flex-1">
                      <h3 className={cn("font-medium", runRecovery.kind === "failed" && "text-destructive")}>
                        {runRecovery.title}
                      </h3>
                      <p className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">
                        {runRecovery.detail}
                      </p>
                      {runRecovery.lastProgress && (
                        <p className="mt-2 rounded-md bg-background/70 px-2.5 py-2 text-xs text-foreground" data-testid="last-run-progress">
                          <span className="font-medium">最后已知进度：</span>{runRecovery.lastProgress}
                        </p>
                      )}
                      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
                        <span>后台状态：{runRecovery.runStatus ?? "未知（未确认）"}</span>
                        <span className="break-all">原任务：{runRecovery.runId}</span>
                      </div>
                      {runRecovery.canReconnect && (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={reconnectRun}
                          className="mt-3"
                        >
                          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                          核对并重连原任务
                        </Button>
                      )}
                      {runRecovery.kind === "failed" && (
                        <button
                          type="button"
                          onClick={newChat}
                          className="ml-2 mt-3 rounded-md border border-destructive/40 bg-background px-3 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10"
                        >
                          开新对话
                        </button>
                      )}
                    </div>
                  </div>
                </section>
              )}
              {autoContinueLimitReached && (
                <div role="alert" className="mt-4 rounded-lg border border-warning/40 bg-warning/10 px-4 py-3 text-sm">
                  <div className="flex items-center gap-2 font-medium">
                    <CircleAlert className="h-4 w-4 shrink-0" aria-hidden="true" />
                    自动续跑已达 10 次安全上限，现已停止提交
                  </div>
                  <p className="mt-2 text-muted-foreground">
                    最后一条进度以上步骤为准。请核对是否任务过大或出现重复执行，确认后再自行输入“继续”；系统不会自动重放或无限续跑你的任务。
                  </p>
                </div>
              )}
              {runError && (
                <div className="mt-4 rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm">
                  <div className="flex items-center gap-2 font-medium text-destructive">
                    <CircleAlert className="h-4 w-4 shrink-0" />
                    本次执行出错，对话已停止
                  </div>
                  <p className="mt-2 whitespace-pre-wrap break-words text-destructive/90">
                    {runError}
                  </p>
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={newChat}
                      className="rounded-md border border-destructive/40 bg-background px-3 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10"
                    >
                      开新对话重试
                    </button>
                    <span className="text-xs text-muted-foreground">
                      出错的对话保留在对话列表（红色标记），可随时回看
                    </span>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      <div className="min-h-0 flex-shrink-0 bg-background">
        <div
          className={cn(
            "mx-4 mb-6 flex flex-shrink-0 flex-col overflow-hidden rounded-xl border border-border bg-background",
            "mx-auto w-[calc(100%-32px)] max-w-[1024px] transition-colors duration-200 ease-in-out"
          )}
        >
          {(hasTasks || hasFiles) && (
            <div className="flex max-h-72 flex-col overflow-y-auto border-b border-border bg-muted empty:hidden">
              {!metaOpen && (
                <>
                  {(() => {
                    const activeTask = todos.find(
                      (t) => t.status === "in_progress"
                    );

                    const totalTasks = todos.length;
                    const remainingTasks =
                      totalTasks - groupedTodos.pending.length;
                    const isCompleted = totalTasks === remainingTasks;

                    const tasksTrigger = (() => {
                      if (!hasTasks) return null;
                      return (
                        <button
                          type="button"
                          onClick={() =>
                            setMetaOpen((prev) =>
                              prev === "tasks" ? null : "tasks"
                            )
                          }
                          className="grid w-full cursor-pointer grid-cols-[auto_auto_1fr] items-center gap-3 px-[18px] py-3 text-left"
                          aria-expanded={metaOpen === "tasks"}
                        >
                          {(() => {
                            if (isCompleted) {
                              return [
                                <CheckCircle
                                  key="icon"
                                  size={16}
                                  className="text-success/80"
                                />,
                                <span
                                  key="label"
                                  className="ml-[1px] min-w-0 truncate text-sm"
                                >
                                  所有任务已完成
                                </span>,
                              ];
                            }

                            if (activeTask != null) {
                              return [
                                <div key="icon">
                                  {getStatusIcon(activeTask.status)}
                                </div>,
                                <span
                                  key="label"
                                  className="ml-[1px] min-w-0 truncate text-sm"
                                >
                                  任务{" "}
                                  {totalTasks - groupedTodos.pending.length} / {" "}
                                  {totalTasks}
                                </span>,
                                <span
                                  key="content"
                                  className="min-w-0 gap-2 truncate text-sm text-muted-foreground"
                                >
                                  {activeTask.content}
                                </span>,
                              ];
                            }

                            return [
                              <Circle
                                key="icon"
                                size={16}
                                className="text-tertiary/70"
                              />,
                              <span
                                key="label"
                                className="ml-[1px] min-w-0 truncate text-sm"
                              >
                                任务 {totalTasks - groupedTodos.pending.length}{" "}
                                / {totalTasks}
                              </span>,
                            ];
                          })()}
                        </button>
                      );
                    })();

                    const filesTrigger = (() => {
                      if (!hasFiles) return null;
                      return (
                        <button
                          type="button"
                          onClick={() =>
                            setMetaOpen((prev) =>
                              prev === "files" ? null : "files"
                            )
                          }
                          className="flex flex-shrink-0 cursor-pointer items-center gap-2 px-[18px] py-3 text-left text-sm"
                          aria-expanded={metaOpen === "files"}
                        >
                          <FileIcon size={16} />
                          文件 (状态)
                          <span className="h-4 min-w-4 rounded-full bg-[#2F6868] px-0.5 text-center text-[10px] leading-[16px] text-white">
                            {Object.keys(files).length}
                          </span>
                        </button>
                      );
                    })();

                    return (
                      <div className="grid grid-cols-[1fr_auto_auto] items-center">
                        {tasksTrigger}
                        {filesTrigger}
                      </div>
                    );
                  })()}
                </>
              )}

              {metaOpen && (
                <>
                  <div className="sticky top-0 flex items-stretch bg-muted text-sm">
                    {hasTasks && (
                      <button
                        type="button"
                        className="py-3 pr-4 first:pl-[18px] aria-expanded:font-semibold"
                        onClick={() =>
                          setMetaOpen((prev) =>
                            prev === "tasks" ? null : "tasks"
                          )
                        }
                        aria-expanded={metaOpen === "tasks"}
                      >
                        任务
                      </button>
                    )}
                    {hasFiles && (
                      <button
                        type="button"
                        className="inline-flex items-center gap-2 py-3 pr-4 first:pl-[18px] aria-expanded:font-semibold"
                        onClick={() =>
                          setMetaOpen((prev) =>
                            prev === "files" ? null : "files"
                          )
                        }
                        aria-expanded={metaOpen === "files"}
                      >
                        文件 (状态)
                        <span className="h-4 min-w-4 rounded-full bg-[#2F6868] px-0.5 text-center text-[10px] leading-[16px] text-white">
                          {Object.keys(files).length}
                        </span>
                      </button>
                    )}
                    <button
                      aria-label="Close"
                      className="flex-1"
                      onClick={() => setMetaOpen(null)}
                    />
                  </div>
                  <div
                    ref={tasksContainerRef}
                    className="px-[18px]"
                  >
                    {metaOpen === "tasks" &&
                      Object.entries(groupedTodos)
                        .filter(([_, todos]) => todos.length > 0)
                        .map(([status, todos]) => (
                          <div
                            key={status}
                            className="mb-4"
                          >
                            <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-tertiary">
                              {
                                {
                                  pending: "待处理",
                                  in_progress: "进行中",
                                  completed: "已完成",
                                }[status]
                              }
                            </h3>
                            <div className="grid grid-cols-[auto_1fr] gap-3 rounded-sm p-1 pl-0 text-sm">
                              {todos.map((todo, index) => (
                                <Fragment key={`${status}_${todo.id}_${index}`}>
                                  {getStatusIcon(todo.status, "mt-0.5")}
                                  <span className="break-words text-inherit">
                                    {todo.content}
                                  </span>
                                </Fragment>
                              ))}
                            </div>
                          </div>
                        ))}

                    {metaOpen === "files" && (
                      <div className="mb-6">
                        <FilesPopover
                          files={files}
                          setFiles={setFiles}
                          editDisabled={
                            isLoading === true || interrupt !== undefined
                          }
                        />
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          )}
          <form
            onSubmit={handleSubmit}
            className="relative flex min-h-0 shrink-0 flex-col gap-2 rounded-[24px] border border-[var(--border)] bg-[var(--card)] shadow-[0_1px_2px_rgba(0,0,0,0.025),0_10px_28px_-10px_rgba(0,0,0,0.08)]"
          >
            <DshAttachmentRail
              items={attachments}
              onRemove={removeAttachment}
              onAddFiles={handlePickFiles}
              onRetry={id => {
                const item = attachments.find(candidate => candidate.id === id);
                if (item) handlePickFiles([item.file]);
              }}
              disabled={isLoading || runMayBeActive || uploadBusy}
            />
            <textarea
              ref={textareaRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={isLoading ? "运行中..." : runMayBeActive ? "原任务可能仍在执行，请先核对并重连，避免重复提交" : "发消息，或上传图片、文档"}
              title="拖动右下角调整输入框高度；超出高度的内容可滚动查看"
              aria-label="发送给AI助手的消息"
              style={{ minHeight: COMPOSER_MIN_HEIGHT, maxHeight: "65vh" }}
              className="font-inherit w-full flex-none resize-y overflow-hidden border-0 bg-transparent px-[14px] pb-1 pt-2 text-sm leading-6 text-primary outline-none placeholder:text-tertiary"
              rows={1}
            />
            <div className="flex flex-nowrap items-center justify-between gap-2 p-2">
              <div className="flex shrink-0 items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept={SOURCE_FILE_ACCEPT}
                  className="hidden"
                  aria-label="选择图片或文档"
                  onChange={(e) => handlePickFiles(Array.from(e.target.files ?? []))}
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  title="添加图片或文档（单个不超过20MB）"
                  aria-label="添加图片或文档"
                  disabled={isLoading || runMayBeActive || uploadBusy}
                  onClick={() => fileInputRef.current?.click()}
                  className="h-8 w-8 rounded-full border border-[var(--border)] p-0"
                >
                  {uploadBusy ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
                </Button>
              </div>
              <div className="flex min-w-0 flex-1 items-center justify-end gap-2">
                <span className="hidden min-w-0 truncate text-[12px] text-muted-foreground sm:block" title={assistant?.name || "AI助手"}>
                  {assistant?.name || "AI助手"}
                </span>
                {/* 右下角模型选择：候选项就是「管理工作区 → 语言模型」里配好的模型，
                    选中后随本轮消息下发给后端，由后端解析网关与密钥。 */}
                <ModelSelector
                  options={llmOptions}
                  activeDefault={llmActiveDefault}
                  value={llmSelection}
                  loading={llmOptionsLoading}
                  error={llmOptionsError}
                  placement="top"
                  pinned
                  onChange={setLLMSelection}
                />
                <Button
                  type={isLoading ? "button" : "submit"}
                  variant={isLoading ? "destructive" : "default"}
                  aria-label={isLoading ? "停止" : "发送消息"}
                  onClick={isLoading ? stopStream : handleSubmit}
                  disabled={!isLoading && (submitDisabled || attachmentsPending || (!input.trim() && attachments.length === 0))}
                  className="h-8 w-8 shrink-0 rounded-full p-0"
                >
                  {isLoading ? <Square size={14} /> : <ArrowUp size={17} />}
                </Button>
              </div>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
});

ChatInterface.displayName = "ChatInterface";
