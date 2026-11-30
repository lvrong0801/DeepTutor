"use client";

import * as React from "react";
import { usePathname } from "next/navigation";
import { ChevronUp, GripVertical, MessagesSquare } from "lucide-react";
import { Assistant } from "@langchain/langgraph-sdk";
import {
  ClientProvider,
  createLangGraphClient,
} from "@/features/testlab/legacy/providers/ClientProvider";
import {
  browserSafeConfigurable,
  clearThreadResumeRoute,
  readStoredThread,
  readThreadResumeRoute,
  writeThreadResumeRoute,
} from "@/features/testlab/legacy/hooks/usePersistentThreadId";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";
import { AIChatContainer } from "@/features/testlab/legacy/components/langgraph/AIChatContainer";
import { MIN_CHAT_WIDTH, resolveAIChatLayout } from "./ai-chat-layout";

interface ChatModuleState {
  projectId: string;
  assistant: Assistant;
  title: string;
  onTestCreated?: () => void;
  initialPrompt?: string;
  open: boolean;
  minimized: boolean;
  layout: "overlay" | "split";
}

interface AIChatPanelContextValue {
  openChat: (
    moduleKey: string,
    assistant: Assistant,
    title?: string,
    onTestCreated?: () => void,
    initialPrompt?: string,
    layout?: "overlay" | "split",
  ) => void;
  closeChat: (moduleKey: string) => void;
  activeModule: string | null;
}

const AIChatPanelContext = React.createContext<AIChatPanelContextValue | null>(null);

export function useAIChatPanel() {
  const ctx = React.useContext(AIChatPanelContext);
  if (!ctx) throw new Error("useAIChatPanel must be used within AIChatPanelProvider");
  return ctx;
}

const MIN_WIDTH = MIN_CHAT_WIDTH;
const WIDTH_KEY = "ai-chat:panel-width";
const DEFAULT_WIDTH = 560;

function resolvePanelWidth(viewport: number, requested: number) {
  return Math.min(
    DEFAULT_WIDTH + 320,
    Math.max(280, viewport - 16),
    Math.max(MIN_WIDTH, requested),
  );
}

/** Return actual embedded space and let the shared policy decide when to split. */
function useAIChatDocking() {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const [availableWidth, setAvailableWidth] = React.useState(0);

  React.useEffect(() => {
    const element = containerRef.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const sync = () => {
      // Measure the unshrunk parent. Re-measuring the margined wrapper would
      // alternate split/overlay forever at the breakpoint.
      setAvailableWidth((element.parentElement ?? element).getBoundingClientRect().width);
    };
    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, []);

  return { containerRef, containerWidth: availableWidth };
}

export function AIChatPanelProvider({ children }: { children: React.ReactNode }) {
  const { langgraphToken, isLoading: isAuthLoading } = useAuth();
  const deploymentUrl = process.env.NEXT_PUBLIC_LANGGRAPH_API_URL || "http://127.0.0.1:2026";

  const [activeModule, setActiveModule] = React.useState<string | null>(null);
  const modulesStateRef = React.useRef<Map<string, ChatModuleState>>(new Map());
  const [chatKeys, setChatKeys] = React.useState<Record<string, number>>({});
  const resumeVersionRef = React.useRef(0);
  const pathname = usePathname();
  const projectId = React.useMemo(
    () => pathname?.match(/\/projects\/([^/]+)/)?.[1] || "project",
    [pathname],
  );
  // 模块页首段(如 api-tests)与 openChat 的 moduleKey 一一对应
  const visibleModule = React.useMemo(
    () => pathname?.match(/\/projects\/[^/]+\/([^/]+)/)?.[1] ?? null,
    [pathname]
  );
  // modulesStateRef 是 ref,open/close 变更需要显式触发重渲染
  const [, bumpPanelsVersion] = React.useReducer((x: number) => x + 1, 0);

  const [viewportWidth, setViewportWidth] = React.useState(1440);
  const [panelWidth, setPanelWidth] = React.useState(DEFAULT_WIDTH);
  const panelWidthRef = React.useRef(DEFAULT_WIDTH);
  const draggingRef = React.useRef(false);
  const [dragging, setDragging] = React.useState(false);
  const startXRef = React.useRef(0);
  const startWidthRef = React.useRef(0);

  // 每次窗口尺寸变化都重新限制宽度；显示器上的超大面板不能留在笔记本上。
  React.useEffect(() => {
    const resize = () => {
      const viewport = window.innerWidth;
      const saved = Number(window.localStorage.getItem(WIDTH_KEY) || DEFAULT_WIDTH);
      const next = resolvePanelWidth(viewport, Number.isFinite(saved) ? saved : DEFAULT_WIDTH);
      panelWidthRef.current = next;
      setPanelWidth(next);
      setViewportWidth(viewport);
    };
    resize();
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const { containerRef, containerWidth } = useAIChatDocking();

  const onMouseDown = React.useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    draggingRef.current = true;
    setDragging(true);
    startXRef.current = e.clientX;
    startWidthRef.current = panelWidth;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }, [panelWidth]);

  React.useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      if (!draggingRef.current) return;
      const delta = e.clientX - startXRef.current;
      const maxWidth = resolvePanelWidth(window.innerWidth, window.innerWidth);
      // 面板停靠右侧:向左拖(拉开左缘)放大,向右拖缩小
      const newWidth = Math.min(maxWidth, Math.max(MIN_WIDTH, startWidthRef.current - delta));
      panelWidthRef.current = newWidth;
      setPanelWidth(newWidth);
    };
    const onMouseUp = () => {
      draggingRef.current = false;
      setDragging(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.localStorage.setItem(WIDTH_KEY, String(panelWidthRef.current));
    };
    document.addEventListener("mousemove", onMouseMove);
    document.addEventListener("mouseup", onMouseUp);
    return () => {
      document.removeEventListener("mousemove", onMouseMove);
      document.removeEventListener("mouseup", onMouseUp);
    };
  }, []);

  // 只恢复轻量入口，绝不在页面挂载后重放生成/执行测试的 initialPrompt。
  const restorableAssistant = React.useCallback((
    assistant: Assistant,
    currentProjectId: string,
    savedConfigurable?: Record<string, unknown>,
  ): Assistant => {
    const configurable: Record<string, unknown> = {
      ...browserSafeConfigurable(assistant.config),
      ...browserSafeConfigurable(savedConfigurable),
      // The route contains the business identifier, not the database UUID.
      // The dsh runtime resolves the UUID against the real project record.
      project_identifier: currentProjectId,
    };
    // Never trust a stale persisted UUID without reloading its project linkage.
    delete configurable.project_id;
    return {
      ...assistant,
      config: { ...assistant.config, configurable },
    };
  }, []);

  const openChat = React.useCallback((
    moduleKey: string,
    assistant: Assistant,
    title?: string,
    onTestCreated?: () => void,
    initialPrompt?: string,
    layout: "overlay" | "split" = "split",
  ) => {
    resumeVersionRef.current += 1;
    const safeAssistant = restorableAssistant(assistant, projectId);
    const existing = modulesStateRef.current.get(moduleKey);
    const nextState: ChatModuleState = {
      projectId,
      assistant: safeAssistant,
      title: title || "AI 助手",
      onTestCreated,
      initialPrompt,
      open: true,
      minimized: false,
      layout,
    };
    const isNewPanel = !existing || existing.projectId !== projectId;
    modulesStateRef.current.set(moduleKey, nextState);
    if (initialPrompt || isNewPanel) {
      // 带 initialPrompt 的调用需新建对话，但不能让这个语义泄漏到浏览器恢复。
      setChatKeys((prev) => ({ ...prev, [moduleKey]: (prev[moduleKey] || 0) + 1 }));
    }
    clearThreadResumeRoute();
    if (!initialPrompt) {
      writeThreadResumeRoute({
        projectId,
        moduleKey,
        assistantId: safeAssistant.assistant_id,
        graphId: safeAssistant.graph_id,
        title: nextState.title,
        storageKey: `ai-chat:thread:${projectId}:${moduleKey}:${safeAssistant.graph_id}`,
        configurable: browserSafeConfigurable(safeAssistant.config),
        savedAt: Date.now(),
      });
    }
    setActiveModule(moduleKey);
    bumpPanelsVersion();
  }, [projectId, restorableAssistant]);

  const minimizeChat = React.useCallback((moduleKey: string) => {
    const existing = modulesStateRef.current.get(moduleKey);
    if (existing) existing.minimized = true;
    bumpPanelsVersion();
  }, []);

  const restoreChat = React.useCallback((moduleKey: string) => {
    const existing = modulesStateRef.current.get(moduleKey);
    if (!existing?.open) return;
    existing.minimized = false;
    setActiveModule(moduleKey);
    bumpPanelsVersion();
  }, []);

  const closeChat = React.useCallback((moduleKey: string) => {
    resumeVersionRef.current += 1;
    const existing = modulesStateRef.current.get(moduleKey);
    if (existing) {
      existing.open = false;
      existing.minimized = false;
    }
    clearThreadResumeRoute();
    setActiveModule(null);
    bumpPanelsVersion();
  }, []);

  React.useEffect(() => {
    // Auth resolution can lag behind the layout mount. A failed request leaves
    // the short-lived route in place; no background run may alter a newer panel.
    if (isAuthLoading || !visibleModule || !projectId) return;
    const route = readThreadResumeRoute();
    if (!route || route.projectId !== projectId || route.moduleKey !== visibleModule) {
      return;
    }
    const version = ++resumeVersionRef.current;
    let cancelled = false;
    void (async () => {
      try {
        const client = createLangGraphClient(deploymentUrl, langgraphToken ?? "");
        const threadId = readStoredThread(route.storageKey);
        if (!threadId) {
          clearThreadResumeRoute(route.storageKey);
          return;
        }
        const thread = await client.threads.get(threadId);
        if (thread.thread_id !== threadId) {
          throw new Error("恢复入口与原对话不匹配");
        }
        const savedAssistantId = thread.metadata?.assistant_id;
        // The thread remembers the actual runnable used by this chat. A slug
        // is a graph identifier, not a valid argument to assistants.get().
        // Do not replace a known but invalid assistant with another assistant
        // from the graph: their configurations and scope can differ.
        let assistant: Assistant | undefined;
        if (typeof savedAssistantId === "string" && savedAssistantId) {
          const resolved = await client.assistants.get(savedAssistantId);
          if (resolved.graph_id !== route.graphId) {
            throw new Error("恢复入口与助手类型不匹配");
          }
          assistant = resolved;
        } else if (route.assistantId !== route.graphId) {
          const resolved = await client.assistants.get(route.assistantId);
          if (resolved.graph_id !== route.graphId) {
            throw new Error("恢复入口与助手类型不匹配");
          }
          assistant = resolved;
        } else {
          // Only a legacy slug-only route needs a graph default as fallback.
          const items = await client.assistants.search({
            graphId: route.graphId,
            limit: 1,
          });
          assistant = items.find((item) => item.graph_id === route.graphId);
        }
        if (!assistant || assistant.graph_id !== route.graphId) {
          throw new Error("原对话关联的助手已不存在");
        }
        if (cancelled || version !== resumeVersionRef.current || modulesStateRef.current.size) {
          return;
        }
        // Re-link legacy graph-slug entries to the actual assistant UUID after
        // the full reload has settled; do not clear or recreate the chat stream.
        writeThreadResumeRoute({
          ...route,
          assistantId: assistant.assistant_id,
          savedAt: Date.now(),
        });
        const safeAssistant = restorableAssistant(
          assistant,
          route.projectId,
          route.configurable,
        );
        modulesStateRef.current.set(route.moduleKey, {
          projectId: route.projectId,
          assistant: safeAssistant,
          title: route.title,
          open: true,
          minimized: false,
          layout: "split",
        });
        // This is the chat's first mount after a full page reload. The SDK
        // reads the persisted thread and reconnects/fetches history itself.
        // Incrementing chatKeys here would remount it and lose that rejoin.
        setActiveModule(route.moduleKey);
        bumpPanelsVersion();
      } catch {
        // Offline, missing or unauthorized history is a recoverable UI failure.
        // Keep the in-memory page usable; subsequent mount/auth retry may resume.
        console.warn("[ai-chat] 无法恢复原对话，请从对话列表重新选择。", {
          moduleKey: route.moduleKey,
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    deploymentUrl,
    isAuthLoading,
    langgraphToken,
    projectId,
    restorableAssistant,
    visibleModule,
  ]);

  const value = React.useMemo(
    () => ({ openChat, closeChat, activeModule }),
    [openChat, closeChat, activeModule]
  );

  // 面板归属打开它的模块页:路由不匹配时保持挂载(对话与流不中断)但隐藏,
  // 切回原页面即恢复;关闭(closeChat)同样仅隐藏,重开时线程与消息仍在
  const visibleState = visibleModule ? modulesStateRef.current.get(visibleModule) : undefined;
  // 空间足够才并排挤压；其余窗口保留原页面，让助手成为右侧悬浮工作区。
  const isSplit = visibleState?.open && !visibleState.minimized && visibleState.projectId === projectId &&
    resolveAIChatLayout(containerWidth, visibleState.layout, panelWidth, viewportWidth).dock === "split";
  const splitOffset = isSplit
    ? resolveAIChatLayout(containerWidth, visibleState.layout, panelWidth, viewportWidth).panelWidth
    : 0;

  const panels = Array.from(modulesStateRef.current.entries()).map(([moduleKey, state]) => {
    const shouldShow = state.open && !state.minimized && state.projectId === projectId &&
      moduleKey === visibleModule;
    const dockLayout = resolveAIChatLayout(containerWidth, state.layout, panelWidth, viewportWidth);
    const isSplit = dockLayout.dock === "split";

    return (
      <div
        key={moduleKey}
        style={{ display: shouldShow ? "block" : "none" }}
      >
        {/* 拖拽手柄:外层 16px 透明命中区跨在面板左缘上,内层是可变细条 */}
        {shouldShow && isSplit && (
          <div
            className="fixed top-0 h-full flex touch-none items-center justify-center"
            style={{ right: dockLayout.panelWidth - 8, width: 16, zIndex: 92, cursor: "col-resize" }}
            onMouseDown={onMouseDown}
          >
            <div className="h-20 w-1.5 rounded-full bg-border hover:bg-primary/50 transition-colors flex items-center justify-center">
              <GripVertical className="h-4 w-4 text-muted-foreground opacity-0 hover:opacity-100 transition-opacity" />
            </div>
          </div>
        )}

        {/* 面板主体 */}
        <div
          data-testid="ai-chat-panel"
          data-dock={dockLayout.dock}
          className={`testlab-ai-chat-panel fixed top-0 flex h-dvh min-h-0 min-w-0 flex-col border-l bg-background shadow-2xl ${
            isSplit ? "w-full" : "inset-y-3 right-3 h-[calc(100dvh-24px)] rounded-xl border"
          }`}
          style={{
            width: dockLayout.panelWidth,
            right: 0,
            zIndex: 91,
          }}
        >
          <ClientProvider
            deploymentUrl={deploymentUrl}
            apiKey={langgraphToken ?? ""}
          >
            <AIChatContainer
              key={`${moduleKey}-${chatKeys[moduleKey] || 0}`}
              assistant={state.assistant}
              title={state.title}
              threadStorageKey={`${state.projectId}:${moduleKey}`}
              onThreadChange={(nextThreadId) => {
                if (!nextThreadId || !state.open) return;
                writeThreadResumeRoute({
                  projectId: state.projectId,
                  moduleKey,
                  assistantId: state.assistant.assistant_id,
                  graphId: state.assistant.graph_id,
                  title: state.title,
                  storageKey: `ai-chat:thread:${state.projectId}:${moduleKey}:${state.assistant.graph_id}`,
                  configurable: browserSafeConfigurable(state.assistant.config),
                  savedAt: Date.now(),
                });
              }}
              initialPrompt={state.initialPrompt}
              onMinimize={() => minimizeChat(moduleKey)}
              onClose={() => closeChat(moduleKey)}
              createNewThread={Boolean(state.initialPrompt)}
              onTestCreated={state.onTestCreated}
            />
          </ClientProvider>
        </div>
      </div>
    );
  });

  return (
    <AIChatPanelContext.Provider value={value}>
      {/* h-full 必须带:本 wrapper 无高度类时,内部所有 h-full/testlab 布局的
          百分比高度链在这里断掉,页面会被内容撑高、被外层裁掉——
          表现为长页面(监控大屏等)显示不全且没有滚动条。 */}
      <div
        ref={containerRef}
        className="h-full min-h-0 w-full min-w-0"
        style={{
          marginRight: splitOffset,
          // 拖拽时禁用过渡，避免内容滞后于面板
          transition: dragging ? "none" : "margin-right 0.25s ease",
        }}
      >
        {children}
      </div>
      {panels}
      {Array.from(modulesStateRef.current.entries()).map(([moduleKey, state]) => {
        if (!state.open || !state.minimized || state.projectId !== projectId || moduleKey !== visibleModule) {
          return null;
        }
        return (
          <button
            key={`minimized-${moduleKey}`}
            type="button"
            data-testid="ai-chat-restore"
            aria-label={`恢复${state.title}`}
            title="恢复对话"
            onClick={() => restoreChat(moduleKey)}
            className="fixed bottom-6 right-6 z-[90] flex h-11 max-w-[min(320px,calc(100vw-48px))] items-center gap-2 rounded-full border bg-background px-4 text-sm font-medium shadow-lg transition-colors hover:bg-accent"
          >
            <MessagesSquare className="h-4 w-4 shrink-0 text-primary" />
            <span className="truncate">{state.title}</span>
            <ChevronUp className="h-4 w-4 shrink-0 text-muted-foreground" />
          </button>
        );
      })}
    </AIChatPanelContext.Provider>
  );
}
