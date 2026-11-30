"use client";

import * as React from "react";
import { useQueryState } from "nuqs";

/**
 * 按「项目 + 模块」持久化 AI 对话面板的开关与当前对话(threadId)。
 *
 * 解决问题：左侧切换模块会卸载页面，导致 AI 面板关闭、当前对话丢失。
 * 本 hook 将 aiChatOpen 与 threadId 写入 localStorage，切回模块时自动恢复，
 * 并把 threadId 写回 URL query，让 useStream 通过 fetchStateHistory 加载历史。
 */
export function usePersistedAIChat(moduleKey: string, projectId: string) {
  const [threadId, setThreadId] = useQueryState("threadId");
  const [aiChatOpen, setAiChatOpen] = React.useState(false);
  const [aiChatKey, setAiChatKey] = React.useState(0);
  const [aiChatInitialPrompt, setAiChatInitialPrompt] = React.useState("");

  const storageKey = React.useMemo(
    () => (projectId ? `ai-chat:${projectId}:${moduleKey}` : ""),
    [projectId, moduleKey]
  );
  const restoredRef = React.useRef(false);

  // 挂载时恢复：从 localStorage 读取上次的开关与 threadId
  React.useEffect(() => {
    if (restoredRef.current || !storageKey) return;
    restoredRef.current = true;
    try {
      const raw = localStorage.getItem(storageKey);
      if (!raw) return;
      const saved = JSON.parse(raw) as {
        aiChatOpen?: boolean;
        threadId?: string | null;
      };
      // 仅当 URL 中没有 threadId 时才回填，避免覆盖外部带入的对话
      if (saved.threadId && !threadId) {
        void setThreadId(saved.threadId);
      }
      if (saved.aiChatOpen) {
        setAiChatOpen(true);
      }
    } catch {
      // localStorage 不可用时静默降级
    }
  }, [storageKey, threadId, setThreadId]);

  // 持久化：开关或 threadId 变化时写回 localStorage
  React.useEffect(() => {
    if (!storageKey || !restoredRef.current) return;
    try {
      localStorage.setItem(
        storageKey,
        JSON.stringify({ aiChatOpen, threadId: threadId ?? null })
      );
    } catch {
      // 忽略写入失败
    }
  }, [aiChatOpen, threadId, storageKey]);

  // 打开 AI 面板并开启「新对话」(aiChatKey 自增触发 createNewThread)
  const openAIChat = React.useCallback((prompt?: string) => {
    setAiChatInitialPrompt(prompt ?? "");
    setAiChatKey((prev) => prev + 1);
    setAiChatOpen(true);
  }, []);

  const closeAIChat = React.useCallback(() => {
    setAiChatOpen(false);
  }, []);

  return {
    aiChatOpen,
    setAiChatOpen,
    aiChatKey,
    aiChatInitialPrompt,
    openAIChat,
    closeAIChat,
  };
}
