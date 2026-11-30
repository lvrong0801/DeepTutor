"use client";

import React, { useCallback, useRef } from "react";
import { useStream } from "@langchain/langgraph-sdk/react";
import {
  type Message,
  type Assistant,
  type Checkpoint,
} from "@langchain/langgraph-sdk";
import { v4 as uuidv4 } from "uuid";
import type { UseStreamThread } from "@langchain/langgraph-sdk/react";
import type { TodoItem } from "@/features/testlab/legacy/lib/langgraph/types";
import { useClient } from "@/features/testlab/legacy/providers/ClientProvider";
import { getDefaultAgentContext } from "@/features/testlab/legacy/lib/agentContext";

// ===== dsh_progress 累加 trace  helpers (模块级,纯函数) =================
// 把 dsh tool_name 翻成"对人友好"的一小句。原始名是
// mcp__playwright__browser_click / mcp__testlab_biz__save_web_test_scenario 这种。
// 解析规则:去 mcp__ 前缀,按 __ 分两段,server 段不用,工具段按 _ 拆词。
function friendlyToolLabel(toolName: string | undefined, input: any): string {
  if (!toolName) return "?";
  const m = /^(?:mcp__)?([a-z_.]+)__(.+)$/.exec(toolName);
  if (!m) return toolName;
  const inner = m[2];
  const args = (input ?? {}) as Record<string, unknown>;
  const arg = (k: string) => {
    const v = args[k];
    return typeof v === "string" ? v : v == null ? "" : String(v);
  };
  const short = (s: string, n = 40) => (s.length > n ? s.slice(0, n) + "…" : s);
  // playwright
  if (inner === "browser_navigate") return `打开页面 ${short(arg("url"))}`;
  if (inner === "browser_click") {
    const sel = arg("element") || arg("ref") || arg("selector") || "?";
    return `点击 ${short(sel)}`;
  }
  if (inner === "browser_type" || inner === "browser_fill") {
    const sel = arg("element") || arg("ref") || arg("selector") || "?";
    const text = arg("text") || arg("value") || "";
    return `在 ${short(sel, 24)} 输入 "${short(text, 30)}"`;
  }
  if (inner === "browser_snapshot") return "探索页面结构";
  if (inner === "browser_take_screenshot") return "截图";
  if (inner === "browser_wait_for") return `等待页面 (${short(arg("time") || arg("text") || "")})`;
  if (inner === "browser_evaluate") return "执行 JS 评估";
  if (inner === "browser_press_key") return `按键 ${short(arg("key"))}`;
  if (inner === "browser_hover") return `悬停 ${short(arg("element") || arg("ref") || "?")}`;
  if (inner === "browser_select_option") return `下拉选择 ${short(arg("element") || arg("ref") || "?")}`;
  if (inner === "browser_file_upload") return "上传文件";
  if (inner === "browser_handle_dialog") return "处理浏览器弹窗";
  if (inner === "browser_close") return "关闭页面";
  if (inner === "browser_resize") return "调整窗口大小";
  if (inner === "browser_drag") return "拖拽元素";
  if (inner === "browser_tab_list") return "列出标签页";
  if (inner === "browser_tab_new") return "新开标签页";
  if (inner === "browser_tab_select") return "切换标签页";
  if (inner === "browser_console_messages") return "检查控制台日志";
  if (inner === "browser_network_requests") return "查看网络请求";
  if (inner === "browser_navigate_back") return "后退一页";
  // testlab_biz
  if (inner === "save_web_test_scenario") return "保存 Web 测试场景";
  if (inner === "save_web_test_case") return "保存 Web 测试用例";
  if (inner === "check_web_test_env") return "检查 Web 测试环境";
  if (inner === "run_webtest_suite") return "执行 Web 测试套件";
  if (inner === "execute_web_script") return "执行 Web 测试脚本";
  if (inner === "midscene_web_drive") return "Midscene 驱动页面";
  if (inner === "run_webtest_case") return "运行 Web 测试用例";
  if (inner === "list_web_scenarios") return "列出 Web 测试场景";
  if (inner === "list_web_cases") return "列出 Web 用例";
  if (inner === "list_sub_functions") return "列出子功能";
  if (inner === "read_webtest_script") return "读取 Web 测试脚本";
  if (inner === "list_available_targets") return "列出可用目标";
  if (inner === "get_recent_runs") return "读取最近运行";
  return inner.replace(/_/g, " ");
}

// 把单条 dsh_progress 事件转成"过程回放"的一行。返回 null = 不进 trace。
function buildTraceLine(kind: string, data: any): string | null {
  if (kind === "tool_call") {
    const label = friendlyToolLabel(data.tool_name, data.input_preview);
    return `🔧 ${label}`;
  }
  if (kind === "tool_result") {
    // 不每步都进 trace — tool_result 太多。只保留错误 + 关键 save_* 成功
    const name: string = data.tool_name ?? "";
    if (data.status === "error" || data.status === "failed") {
      const label = friendlyToolLabel(name, null);
      return `❌ ${label} 出错`;
    }
    if (/save_web_test_|run_webtest_suite|check_web_test_env/.test(name)) {
      const label = friendlyToolLabel(name, null);
      return `✅ ${label}`;
    }
    return null;
  }
  if (kind === "thinking") {
    const text = (data.text ?? "").trim();
    if (!text) return null;
    const firstLine = text.split("\n", 1)[0];
    const short = firstLine.length > 80 ? firstLine.slice(0, 80) + "…" : firstLine;
    return `💭 ${short}`;
  }
  if (kind === "text") {
    const text = (data.text ?? "").trim();
    if (!text) return null;
    const firstLine = text.split("\n", 1)[0];
    const short = firstLine.length > 80 ? firstLine.slice(0, 80) + "…" : firstLine;
    return `✍️ ${short}`;
  }
  if (kind === "diagnostic") {
    const message = String(data.text ?? "").trim();
    if (!message) return null;
    const firstLine = message.split("\n", 1)[0];
    return `🔎 ${firstLine.length > 1200 ? firstLine.slice(0, 1200) + "…" : firstLine}`;
  }
  if (kind === "error") {
    return `⚠️ ${data.error ?? "未知错误"}`;
  }
  return null;
}
// ============================================================================

export type StateType = {
  messages: Message[];
  todos: TodoItem[];
  files: Record<string, string>;
  email?: {
    id?: string;
    subject?: string;
    page_content?: string;
  };
  ui?: any;
  context?: {
    project_identifier?: string;
    folder_id?: string;
    template_type?: string;
    target?: string;
    app_package?: string;
    device_id?: string;
    apk_path?: string;
    enable_rag?: boolean;
  };
};

// 用户点「停止」→ 服务端 run 落 interrupted 是正常收束;但 checkpoint 任务错误位会
// 留下 asyncio CancelledError()(取消信号本身是异步取消),SDK 经 historyError 透出。
// 这不是执行失败——识别后静默,不渲染红色错误块,对话可正常续聊。
const USER_STOPPED_ERROR = /CancelledError|UserInterrupt/;

// 2026-11-12 钦定:agent 撞 80 次工具调用上限时会输出固定话术并以「你回复 "继续"
// 即可」收尾,UI 检测到这条终止消息就自动 send 一条「继续」,不再卡在用户手动点上。
// 命中判据:同一条消息里同时含「触及 80 次工具调用上限」与「回复 继续 即可」两个锚点。
// (双锚避免误命中 LLM 引述过往的 transcript, 以及不同措辞的"继续"暗示)
const AUTO_CONTINUE_LIMIT_PATTERN = /本轮触及.{0,16}80\s*次工具调用上限/;
const AUTO_CONTINUE_HINT_PATTERN = /回复.{0,6}继续.{0,6}即可/;
// 防失控兜底: 一条 thread 上连续自动续跑到该次数仍只见"上限暂停"未见自然结束 → 停手
// (说明任务拆得太大或有死循环风险), 让用户人工接管。
const AUTO_CONTINUE_MAX_PER_THREAD = 10;

// run 以 error 终了(GraphRecursionError 等)时,SDK 只把错误放进 stream.error,UI 不消费就是"一直转圈"
function normalizeRunError(err: unknown): string | null {
  if (!err) return null;
  let text: string;
  if (err instanceof Error) text = err.message;
  else if (typeof err === "string") text = err;
  else {
    try {
      text = JSON.stringify(err);
    } catch {
      text = String(err);
    }
  }
  // langgraph 以 JSON 事件推送运行错误(payload 带 error/message 键)时,提取更可读的 message
  if (text.startsWith("{")) {
    try {
      const parsed = JSON.parse(text);
      const msg = parsed?.message ?? parsed?.error?.message;
      if (typeof msg === "string" && msg) text = msg;
    } catch {
      /* 保留原文 */
    }
  }
  if (USER_STOPPED_ERROR.test(text)) return null;
  return friendlyRunError(text);
}

/** 常见运行错误 → 统一中文提示(与全站报错风格一致);未识别的保留原文。 */
function friendlyRunError(text: string): string {
  const t = (text || "").trim();
  if (/Fetch failed|fetch failed|Failed to fetch|ECONNREFUSED|ECONNRESET|socket hang up|Load failed/i.test(t)) {
    return "无法连接 AI 服务(LangGraph),请确认 AI 服务已启动后重试";
  }
  if (/timeout|timed out|ETIMEDOUT|aborted/i.test(t)) {
    return "AI 服务响应超时,请稍后重试";
  }
  if (/401|Unauthorized|Invalid API key|authentication/i.test(t)) {
    return "AI 服务鉴权失败,请检查 AI 服务配置后重试";
  }
  if (/429|Rate limit|rate limit/i.test(t)) {
    return "AI 服务请求过于频繁,请稍后再试";
  }
  if (/GraphRecursionError|Recursion limit/i.test(t)) {
    return "任务执行步数超出上限,请拆分目标后重试";
  }
  return t.length > 300 ? `${t.slice(0, 300)}…` : t;
}

export function useChat({
  activeAssistant,
  onHistoryRevalidate,
  thread,
  onTestCaseCreated,
  threadId: threadIdProp,
  onThreadId,
}: {
  activeAssistant: Assistant | null;
  onHistoryRevalidate?: () => void;
  thread?: UseStreamThread<StateType>;
  onTestCaseCreated?: () => void;
  // 受控 threadId:面板为全局挂载,threadId 不能绑 URL query(切路由会丢)
  threadId?: string | null;
  onThreadId?: (threadId: string | null) => void;
}) {
  const [internalThreadId, setInternalThreadId] = React.useState<string | null>(null);
  const threadId = threadIdProp !== undefined ? threadIdProp : internalThreadId;
  // 2026-11-12 修"AI 回复后台到但 UI 空白":
  // SDK 内部在 submit 时发现 threadId=null → 先 client.threads.create → 再调 onThreadId
  // 把新 threadId 通知上层。如果上层把 threadId 当受控 prop 透传回 useStream,SDK 里的
  // useEffect[threadId] 看到 prop 由 null → newId 时会 `stream.clear()` 把正在流入的
  // messages 全清掉,SSE 流继续来但 stream.values 已被重置 = UI 永久空白。
  // 解法:让 useStream 拿到 threadId prop = "SDK 自己同步过来的 latest id",外部把
  // prop 改回同一个 id 时,SDK 的 threadIdRef.current 已经是这个 id,不会触发 clear。
  // 我们只需在转发 prop 时延迟一拍:外部 prop null 但 SDK 已知 id 时,先把 SDK 侧的
  // streamingThreadId 传回去。
  const sdkSyncedThreadIdRef = React.useRef<string | null>(null);
  const setThreadId = React.useCallback(
    (id: string | null) => {
      sdkSyncedThreadIdRef.current = id;
      (onThreadId ?? setInternalThreadId)(id);
    },
    [onThreadId],
  );
  // 若外部 threadId prop 变为 null(用户点“新建对话”)而 SDK 刚通过 onThreadId 报了
  // 一个非空 id,说明外部状态滞后于 SDK:把 SDK 那份 id 当作 stream prop 继续喂给
  // useStream,等外部 prop 追上后再切回。
  const effectiveStreamThreadId =
    (threadIdProp === null || threadIdProp === undefined) &&
    sdkSyncedThreadIdRef.current
      ? sdkSyncedThreadIdRef.current
      : threadId;

  // 外部 threadProp 从某个具体 id 变回 null = 用户主动"新建对话"/"切走"。
  // 需要的识别标准:这次 prop 变化的"来源"不是 SDK 自己通过 onThreadId 报的;
  // SDK 来源特征:prop 从 null → 跟 sdkSyncedRef.current 相同的 id。
  // 外部主动 null 化特征:prop 从 sdkSyncedRef.current (某个具体 id) → null。
  const prevThreadIdPropRef = React.useRef(threadIdProp);
  React.useEffect(() => {
    const prev = prevThreadIdPropRef.current;
    prevThreadIdPropRef.current = threadIdProp;
    // prop 从 sdkSyncedRef.current 的值变成 null/undefined:外部主动置空
    if (
      prev != null &&
      (threadIdProp === null || threadIdProp === undefined) &&
      prev === sdkSyncedThreadIdRef.current
    ) {
      sdkSyncedThreadIdRef.current = null;
    }
  }, [threadIdProp]);
  const client = useClient();

  // 处理流完成事件
  const handleFinish = useCallback(() => {
    onHistoryRevalidate?.();
    // 检测是否创建了测试用例（通过检查最后的消息中是否包含工具调用）
    onTestCaseCreated?.();
  }, [onHistoryRevalidate, onTestCaseCreated]);

  // dsh runtime 模式下,dsh driver 通过 StreamWriter 把每个 tool_call / text /
  // thinking 推到 langgraph "custom" channel(后端 dsh_driver_generic._dsh_runner_node
  // 的 _emit("dsh_progress", ...))。SDK 自动检测:提供 onCustomEvent 即把 "custom"
  // 附到 streamMode。在 callback 里 mutate 客户端 stream.values.messages,把每个
  // step 渲染成一条瞬态 assistant 气泡 — 让用户在 dsh 跑 7 分钟 UI 也能看到逐步反馈。
  // driver commit 后的最终 AIMessage 会覆盖掉瞬态气泡(mutate 只动客户端 state)。
  //
  // 形态 B(21:50 用户钦定):同一条气泡,内容分两段 —
  //   ① 当前正在干什么(一行,被反复覆盖)
  //   ② 过程回放(累加,完整 session 透明)
  // 同 ID 替换 => messages 长度稳定,React key 稳定不闪;trace 在 content 内累加,
  // 不污染兄弟气泡。
  const DSH_EPHEMERAL_ID = "dsh-progress-ephemeral";
  // 用 useRef 而不是 useState 装 trace:它只在 mutate 内部读,不驱动 React 渲染。
  // 但是 hook 在 thread 切换时也得重置 → 把 threadId 与 trace 关联,切换 thread 时清。
  const dshTraceRef = useRef<{ threadKey: string | null; lines: string[] }>({
    threadKey: null,
    lines: [],
  });
  const DSH_TRACE_RECENT = 15;  // 气泡里默认显示最近 15 条

  const handleDshProgress = useCallback(
    (
      data: any,
      options: {
        namespace: string[] | undefined;
        mutate: (update: Partial<StateType> | ((prev: StateType) => Partial<StateType>)) => void;
      }
    ) => {
      if (!data || data.channel !== "dsh_progress") return;
      const kind: string = data.kind ?? "step";

      // 换 thread 时清 trace(同一 useChat 实例复用,hook 没重置)。纯按 dsh threadKey 关联。
      const currentThreadKey: string | null = (data.thread_id as string | undefined) ?? (data.session_id as string | undefined) ?? null;
      if (dshTraceRef.current.threadKey !== currentThreadKey) {
        dshTraceRef.current = { threadKey: currentThreadKey, lines: [] };
      }

      // 决定当前一行的标题(被覆盖)
      let currentTitle = "";
      if (kind === "tool_call") {
        currentTitle = friendlyToolLabel(data.tool_name, data.input_preview);
      } else if (kind === "tool_result") {
        const label = friendlyToolLabel(data.tool_name, null);
        const st = data.status ? ` (${data.status})` : "";
        currentTitle = `${label}${st}`;
      } else if (kind === "thinking") {
        const text = (data.text ?? "").trim();
        const firstLine = text.split("\n", 1)[0];
        currentTitle = `思考中: ${firstLine.slice(0, 60)}${firstLine.length > 60 ? "…" : ""}`;
      } else if (kind === "text") {
        const text = (data.text ?? "").trim();
        const firstLine = text.split("\n", 1)[0];
        currentTitle = `输出: ${firstLine.slice(0, 60)}${firstLine.length > 60 ? "…" : ""}`;
      } else if (kind === "turn_start") {
        // dsh 每次 model round 都 emit turn_start,等效于"开始转圈",信息量为零。
        return;  // 跳过(等更具体的 thinking/text/tool_call)
      } else if (kind === "turn_end") {
        currentTitle = `本轮收尾 (text=${data.text_segments ?? 0} tool=${data.tool_calls ?? 0}${data.error ? ` err=${data.error}` : ""})`;
      } else if (kind === "diagnostic") {
        const firstLine = String(data.text ?? "").trim().split("\n", 1)[0];
        currentTitle = `启动诊断: ${firstLine.slice(0, 200)}${firstLine.length > 200 ? "…" : ""}`;
      } else if (kind === "error") {
        currentTitle = `错误: ${data.error ?? "unknown"}`;
      } else {
        currentTitle = `[${kind}]`;
      }

      // 累加 trace(不进 trace 的 kind 返回 null)
      const traceLine = buildTraceLine(kind, data);
      if (traceLine) {
        dshTraceRef.current.lines.push(traceLine);
      }

      // 渲染最终气泡 content:当前 + 最近 N 条过程回放
      const allLines = dshTraceRef.current.lines;
      const recent = allLines.slice(-DSH_TRACE_RECENT);
      const more = allLines.length - recent.length;
      const traceBlock = recent.length
        ? [
            "",
            "---",
            `**过程回放** (最近 ${recent.length}${more > 0 ? ` / 共 ${allLines.length}` : ""} 条)`,
            "",
            ...recent.map((line) => `- ${line}`),
            ...(more > 0 ? [`- _…前面还有 ${more} 条更早的步骤_`] : []),
          ].join("\n")
        : "";
      const body = `⏳ ${currentTitle}${traceBlock}`;

      const msg: Message = {
        id: DSH_EPHEMERAL_ID,
        type: "ai",
        content: body,
      };
      options.mutate((prev) => {
        const prevMsgs = (prev?.messages ?? []) as Message[];
        const idx = prevMsgs.findIndex((m) => m.id === DSH_EPHEMERAL_ID);
        const nextMsgs =
          idx >= 0
            ? [...prevMsgs.slice(0, idx), msg, ...prevMsgs.slice(idx + 1)]
            : [...prevMsgs, msg];
        return { ...prev, messages: nextMsgs } as Partial<StateType>;
      });
    },
    []
  );

  const stream = useStream<StateType>({
    assistantId: activeAssistant?.assistant_id || "",
    client: client ?? undefined,
    reconnectOnMount: true,
    threadId: effectiveStreamThreadId ?? null,
    onThreadId: setThreadId,
    defaultHeaders: { "x-auth-scheme": "langsmith" },
    fetchStateHistory: true,
    // Revalidate thread list when stream finishes, errors, or creates new thread
    onFinish: handleFinish,
    onError: onHistoryRevalidate,
    onCreated: onHistoryRevalidate,
    onCustomEvent: handleDshProgress,
    ...(thread ? { thread } : {}),
  });

  const sendMessage = useCallback(
    (content: string) => {
      const newMessage: Message = { id: uuidv4(), type: "human", content };

      // 从 assistant config 中提取 context 信息;undefined/空串不覆盖 env 默认值
      const configurable = (activeAssistant?.config?.configurable ??
        {}) as Record<string, any>;
      const overrides = Object.fromEntries(
        Object.entries(configurable).filter(
          ([, v]) => v !== undefined && v !== ""
        )
      );
      const agentContext: Record<string, any> = {
        ...getDefaultAgentContext(),
        ...overrides,
      };

      // LangGraph 0.6+ 服务端拒绝同时携带 config.configurable 与 context,
      // configurable 值已并入 context,这里从 config 中剥离
      const { configurable: _configurable, ...restConfig } =
        (activeAssistant?.config ?? {}) as Record<string, any>;

      stream.submit(
        {
          messages: [newMessage],
        },
        {
          optimisticValues: (prev) => ({
            messages: [...(prev.messages ?? []), newMessage],
          }),
          // 1000 会纵容模型同参数死循环(曾跑出 670 条消息毒化线程、/state 500);
          // 后端有同参数调用拦截 + ModelCallLimitMiddleware(80 次模型调用)兜底。
          // 150 对长程浏览器探索太紧(实测 49 次模型调用就烧掉 150 个 superstep);
          // langchain v1 每次模型调用约耗 3~4 个 superstep,400 保证 80 次调用
          // 触发优雅收尾(注入"已达上限"消息)时不会先撞 recursion limit。
          config: { ...restConfig, recursion_limit: 400 },
          context: agentContext,
        }
      );
      // Update thread list immediately when sending a message
      onHistoryRevalidate?.();
    },
    [stream, activeAssistant?.config, onHistoryRevalidate]
  );

  const runSingleStep = useCallback(
    (
      messages: Message[],
      checkpoint?: Checkpoint,
      isRerunningSubagent?: boolean,
      optimisticMessages?: Message[]
    ) => {
      if (checkpoint) {
        stream.submit(undefined, {
          ...(optimisticMessages
            ? { optimisticValues: { messages: optimisticMessages } }
            : {}),
          config: activeAssistant?.config,
          checkpoint: checkpoint,
          ...(isRerunningSubagent
            ? { interruptAfter: ["tools"] }
            : { interruptBefore: ["tools"] }),
        });
      } else {
        stream.submit(
          { messages },
          { config: activeAssistant?.config, interruptBefore: ["tools"] }
        );
      }
    },
    [stream, activeAssistant?.config]
  );

  const setFiles = useCallback(
    async (files: Record<string, string>) => {
      if (!threadId) return;
      // TODO: missing a way how to revalidate the internal state
      // I think we do want to have the ability to externally manage the state
      await client.threads.updateState(threadId, { values: { files } });
    },
    [client, threadId]
  );

  const continueStream = useCallback(
    (hasTaskToolCall?: boolean) => {
      stream.submit(undefined, {
        config: {
          ...(activeAssistant?.config || {}),
          recursion_limit: 400,
        },
        ...(hasTaskToolCall
          ? { interruptAfter: ["tools"] }
          : { interruptBefore: ["tools"] }),
      });
      // Update thread list when continuing stream
      onHistoryRevalidate?.();
    },
    [stream, activeAssistant?.config, onHistoryRevalidate]
  );

  const markCurrentThreadAsResolved = useCallback(() => {
    stream.submit(null, { command: { goto: "__end__", update: null } });
    // Update thread list when marking thread as resolved
    onHistoryRevalidate?.();
  }, [stream, onHistoryRevalidate]);

  const resumeInterrupt = useCallback(
    (value: any) => {
      stream.submit(null, { command: { resume: value } });
      // Update thread list when resuming from interrupt
      onHistoryRevalidate?.();
    },
    [stream, onHistoryRevalidate]
  );

  const stopStream = useCallback(() => {
    stream.stop();
  }, [stream]);

  const runError = React.useMemo(() => normalizeRunError(stream.error), [stream.error]);

  // ───────── 自动续跑「80 次工具上限」暂停 ─────────
  // 思路:watch stream.messages 中最后一条 AI 消息。如果它是万用「触及 80 次工具
  // 调用上限 + 回复继续即可」终止话术且当前不在 loading,就自动 send("继续")。
  // send 之后乐观值里会出现一条 "继续" 的 human 消息,最后一条 AI 终止消息不再是
  // 末尾 → watcher 自然不再触发,等新一轮 AI 完成再判断。
  //
  // 兜底:单 thread 内连续触发 AUTO_CONTINUE_MAX_PER_THREAD 次仍未自然结束 → 停止
  // 自动续跑,把决定权还给用户(可能是任务真的太大,或者出 loop 了)。计数器在
  // threadId 变化、或人为 newChat 时清掉。
  const autoContinueCountRef = React.useRef(0);
  const autoContinueThreadIdRef = React.useRef<string | null>(null);
  const autoContinueInFlightRef = React.useRef(false);
  const [autoContinueIterations, setAutoContinueIterations] = React.useState(0);

  // threadId 一切换,计数清零,把保护窗口绑在当前对话上
  React.useEffect(() => {
    if (autoContinueThreadIdRef.current !== threadId) {
      autoContinueThreadIdRef.current = threadId;
      autoContinueCountRef.current = 0;
      autoContinueInFlightRef.current = false;
      setAutoContinueIterations(0);
    }
  }, [threadId]);

  // 把 Message.content (string | ContentComplex[]) 摊平成纯文本,便于正则命中
  const messageToText = React.useCallback((msg: Message | undefined): string => {
    if (!msg) return "";
    const c = (msg as any).content;
    if (typeof c === "string") return c;
    if (Array.isArray(c)) {
      return c
        .map((part: any) => {
          if (typeof part === "string") return part;
          if (part && typeof part === "object" && typeof part.text === "string")
            return part.text;
          return "";
        })
        .join("\n");
    }
    return "";
  }, []);

  React.useEffect(() => {
    // 三个前置:disable 状态/正在流入/没 send 通道 → 都不动作
    if (!stream || stream.isLoading) return;
    if (!activeAssistant?.assistant_id) return;
    if (autoContinueInFlightRef.current) return;

    const last = stream.messages[stream.messages.length - 1] as Message | undefined;
    if (!last || last.type !== "ai") {
      // 最后一条不是 AI(可能是刚乐观 submit 的 human "继续") →
      // 上一轮触发的 inFlight 可以放手了,等下一轮 AI 完成再说。
      autoContinueInFlightRef.current = false;
      return;
    }

    const text = messageToText(last);
    const hitsLimit = AUTO_CONTINUE_LIMIT_PATTERN.test(text);
    const hasContinueHint = AUTO_CONTINUE_HINT_PATTERN.test(text);
    if (!hitsLimit || !hasContinueHint) {
      // 看到自然结束/普通回复 → 清空连续上限计数,允许后续再次触发(新一轮任务)
      if (autoContinueCountRef.current > 0) {
        autoContinueCountRef.current = 0;
        setAutoContinueIterations(0);
      }
      return;
    }

    if (autoContinueCountRef.current >= AUTO_CONTINUE_MAX_PER_THREAD) {
      console.warn(
        `[useChat] auto-continue hit per-thread ceiling ${AUTO_CONTINUE_MAX_PER_THREAD}, giving up`
      );
      return;
    }

    // 触发:标记 inFlight + 计数 + 自动 send
    autoContinueInFlightRef.current = true;
    autoContinueCountRef.current += 1;
    setAutoContinueIterations(autoContinueCountRef.current);
    console.info(
      `[useChat] detected 80-tool-call limit pause on thread ${threadId}, auto-continue #${autoContinueCountRef.current}`
    );

    const newMessage: Message = {
      id: uuidv4(),
      type: "human",
      content: "继续",
    };
    const configurable = (activeAssistant?.config?.configurable ??
      {}) as Record<string, any>;
    const overrides = Object.fromEntries(
      Object.entries(configurable).filter(([, v]) => v !== undefined && v !== "")
    );
    const agentContext: Record<string, any> = {
      ...getDefaultAgentContext(),
      ...overrides,
    };
    const { configurable: _configurable, ...restConfig } =
      (activeAssistant?.config ?? {}) as Record<string, any>;
    stream.submit(
      { messages: [newMessage] },
      {
        optimisticValues: (prev) => ({
          messages: [...(prev.messages ?? []), newMessage],
        }),
        config: { ...restConfig, recursion_limit: 400 },
        context: agentContext,
      }
    );
    onHistoryRevalidate?.();
  }, [stream, stream?.messages, stream?.isLoading, activeAssistant, threadId, messageToText, onHistoryRevalidate]);

  const resetAutoContinue = React.useCallback(() => {
    autoContinueCountRef.current = 0;
    autoContinueInFlightRef.current = false;
    setAutoContinueIterations(0);
  }, []);

  // 用户主动"新建对话":把 SDK 同步 ref 清干净再 setThreadId(null)。
  // 这样 useChat 的 effectiveStreamThreadId 会真正落到 null,useStream 收到
  // threadId prop = null → SDK useEffect[threadId] 检测到变化 → stream.clear()
  // 把 messages 清空。stream.clear 是干净的(它把整个 streaming state reset 到
  // initialValues),等价于 2026-11-11 当初用 key=threadId 强 remount 想达到的效果。
  const newChat = useCallback(() => {
    sdkSyncedThreadIdRef.current = null;
    resetAutoContinue();
    setThreadId(null);
  }, [setThreadId, resetAutoContinue]);

  return {
    stream,
    runError,
    newChat,
    autoContinueIterations,
    resetAutoContinue,
    todos: stream.values.todos ?? [],
    files: stream.values.files ?? {},
    email: stream.values.email,
    ui: stream.values.ui,
    setFiles,
    messages: stream.messages,
    isLoading: stream.isLoading,
    isThreadLoading: stream.isThreadLoading,
    interrupt: stream.interrupt,
    getMessagesMetadata: stream.getMessagesMetadata,
    sendMessage,
    runSingleStep,
    continueStream,
    stopStream,
    markCurrentThreadAsResolved,
    resumeInterrupt,
  };
}
