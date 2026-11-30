"use client";

import React from "react";

export const AI_CHAT_THREAD_PREFIX = "ai-chat:thread:";
const THREAD_ROUTE_KEY = "ai-chat:resume";
const RESUME_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const BROWSER_SCOPED_KEYS = [
  "folder_id",
  "device_id",
  "app_package",
  "apk_path",
  "template_type",
  "web_execution_mode",
] as const;

const RESOURCE_ID_KEYS = new Set([
  "scenario_id", "dataset_id", "dataset_name", "llm_env_profile_id",
  "pentest_id", "infra_target_id", "target_id", "schedule_id", "graph_id", "model_id", "target_module",
]);

function safeResourceId(key: string, value: unknown): boolean {
  if (!RESOURCE_ID_KEYS.has(key)) return true;
  return typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(value);
}

function safeApiExecutionCandidate(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const row = value as Record<string, unknown>;
  if (Object.keys(row).sort().join(",") !== "base_url,scenario_id") return undefined;
  if (typeof row.scenario_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(row.scenario_id)) return undefined;
  if (typeof row.base_url !== "string") return undefined;
  try {
    const url = new URL(row.base_url.trim());
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password
      || url.search || url.hash || !["", "/"].includes(url.pathname)) return undefined;
    return { scenario_id: row.scenario_id, base_url: url.origin };
  } catch {
    return undefined;
  }
}

interface Options {
  storageKey: string;
  reset?: boolean;
}

export interface ThreadResumeRoute {
  projectId: string;
  moduleKey: string;
  assistantId: string;
  graphId: string;
  title: string;
  storageKey: string;
  configurable?: Record<string, unknown>;
  // Do not persist initialPrompt: restoration must never replay a test action.
  savedAt: number;
}

function removeResumeRoute(storage: Pick<Storage, "getItem" | "removeItem">) {
  try {
    storage.removeItem(THREAD_ROUTE_KEY);
  } catch {
    // An unavailable store is already equivalent to having no resume route.
  }
}

export function readStoredThread(storageKey: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(storageKey);
  } catch {
    return null;
  }
}

export function writeStoredThread(storageKey: string, threadId: string | null) {
  if (typeof window === "undefined") return;
  try {
    if (threadId) window.localStorage.setItem(storageKey, threadId);
    else window.localStorage.removeItem(storageKey);
  } catch {
    // 隐私模式或存储配额不足时保留现有内存行为，不阻断正在执行的对话。
  }
}

export function readThreadResumeRoute(
  storage?: Pick<Storage, "getItem" | "removeItem">,
  now = Date.now(),
): ThreadResumeRoute | null {
  const currentStorage = storage ?? (
    typeof window === "undefined" ? null : window.localStorage
  );
  if (!currentStorage) return null;
  try {
    const raw = currentStorage.getItem(THREAD_ROUTE_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as Partial<ThreadResumeRoute>;
    // Legacy routes stored the graph slug under assistantId. New routes keep
    // the stable thread storage key based on graph slug, while assistantId may
    // be a real UUID resolved from the original thread's metadata.
    const graphId = typeof value.graphId === "string"
      ? value.graphId
      : typeof value.assistantId === "string" ? value.assistantId : "";
    const expectedStorageKey = `${AI_CHAT_THREAD_PREFIX}${
      value.projectId}:${value.moduleKey}:${graphId}`;
    if (
      typeof value.projectId !== "string" || !value.projectId ||
      typeof value.moduleKey !== "string" || !value.moduleKey ||
      !graphId ||
      value.storageKey !== expectedStorageKey ||
      typeof value.savedAt !== "number" || !Number.isFinite(value.savedAt) ||
      value.savedAt > now || now - value.savedAt > RESUME_MAX_AGE_MS ||
      !currentStorage.getItem(value.storageKey)
    ) {
      removeResumeRoute(currentStorage);
      return null;
    }
    return {
      projectId: value.projectId,
      moduleKey: value.moduleKey,
      assistantId: typeof value.assistantId === "string" && value.assistantId
        ? value.assistantId
        : graphId,
      graphId,
      title: typeof value.title === "string" && value.title ? value.title : "AI 助手",
      storageKey: value.storageKey,
      configurable: browserSafeConfigurable(value.configurable),
      savedAt: value.savedAt,
    };
  } catch {
    removeResumeRoute(currentStorage);
    return null;
  }
}

export function writeThreadResumeRoute(route: ThreadResumeRoute) {
  try {
    window.localStorage.setItem(THREAD_ROUTE_KEY, JSON.stringify(route));
  } catch {
    // The thread ID remains independently recoverable from its own storage key.
  }
}

export function clearThreadResumeRoute(storageKey?: string) {
  try {
    if (storageKey && readThreadResumeRoute()?.storageKey !== storageKey) return;
    window.localStorage.removeItem(THREAD_ROUTE_KEY);
  } catch {
    // Degraded storage must not prevent the panel from opening or closing.
  }
}

export function browserSafeConfigurable(config: unknown): Record<string, unknown> {
  if (!config || typeof config !== "object" || Array.isArray(config)) return {};
  const value = config as Record<string, unknown>;
  const candidate = value.configurable ?? value;
  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) return {};
  const configurable = candidate as Record<string, unknown>;
  const allowed = new Set([
    "project_id", "project_identifier", "user_id", "enable_rag",
    ...BROWSER_SCOPED_KEYS, ...RESOURCE_ID_KEYS,
  ]);
  const safe = Object.fromEntries(
    Object.entries(configurable).filter(([key, item]) =>
      allowed.has(key) && safeResourceId(key, item) &&
      (typeof item === "string" || typeof item === "boolean" || typeof item === "number")
    ),
  );
  const apiCandidate = safeApiExecutionCandidate(configurable.api_execution_candidate);
  // This is a bounded candidate, never a backend grant or an arbitrary object.
  if (apiCandidate) safe.api_execution_candidate = apiCandidate;
  return safe;
}

/**
 * 面板可见期间持续保存轻量 threadId。
 * pagehide 必须直接读 ref：Chrome 退出时 React 的异步 effect 不保证执行。
 */
export function usePersistentThreadId({ storageKey, reset = false }: Options) {
  const [threadId, setThreadId] = React.useState<string | null>(
    () => reset ? null : readStoredThread(storageKey),
  );
  const threadRef = React.useRef(threadId);
  const keyRef = React.useRef(storageKey);
  // New writes
  // always use the stable graph-scoped key passed by the current container.
  const [_threadIdentity] = React.useState(() => ({ storageKey, reset }));
  // Render must stay ref-read/write free. Identity changes are synchronized in
  // the effect below; normal panels retain one identity for their full lifetime.

  const updateThread = React.useCallback((
    value: React.SetStateAction<string | null> | null,
  ) => {
    const next = typeof value === "function" ? value(threadRef.current) : value;
    threadRef.current = next;
    writeStoredThread(keyRef.current, next);
    setThreadId(next);
  }, []);

  // Keep the React dispatch identity for existing new-chat/history callers.
  // Some consumers use useCallback([onThreadId]); React treats the dispatch
  // identity specially when a consumer accepts a direct ID. Do not leak it into
  // useChat's callback dependency: the persisted state must really be updated.
  const updateChatThread = React.useCallback((next: string | null) => {
    threadRef.current = next;
    writeStoredThread(keyRef.current, next);
    setThreadId(next);
  }, []);

  React.useEffect(() => {
    const next = reset ? null : readStoredThread(storageKey);
    keyRef.current = storageKey;
    threadRef.current = next;
    setThreadId(next);
  }, [storageKey, reset]);

  React.useEffect(() => {
    const persist = () => writeStoredThread(keyRef.current, threadRef.current);
    // React 开发模式 mount cleanup 不能误删刚恢复但尚未来得及发送的 thread。
    window.addEventListener("pagehide", persist);
    document.addEventListener("visibilitychange", persist);
    return () => {
      persist();
      window.removeEventListener("pagehide", persist);
      document.removeEventListener("visibilitychange", persist);
    };
  }, []);

  return [threadId, updateThread, updateChatThread] as const;
}
