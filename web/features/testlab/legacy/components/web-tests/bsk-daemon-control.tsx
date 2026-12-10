"use client";

import * as React from "react";
import { Globe, Loader2, Play } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/features/testlab/legacy/components/ui/tooltip";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { daemonErrorDetail, readActionError } from "./bsk-daemon-error";
import { cn } from "@/features/testlab/legacy/lib/utils";

/**
 * BrowserSkill daemon 与 Chrome 扩展的状态/启动控制。
 *
 * 行为约定(2026-11-17 调整)：
 * - `kind=ready` 或 `unavailable`：点击刷新状态，不重启 daemon，不动用户 Chrome。
 * - `kind=down`（辅助监听无异常且未发现 daemon，确认未启动）：点击走
 *   `POST /api/v2/bsk-daemon/start` 启动；启动期间按钮变 `starting`。
 *   监听或状态查询失败都不能推断 daemon 已停止，只能只读重试状态查询。
 * - 后端 `/start` 在受限沙箱会返回 rc=3，前端在 tooltip 给出本机 PowerShell 指引。
 * - 任何路径都不会 stop/restart daemon，绝不接管用户正在使用的 Chrome。
 *
 * 后端入口：deeptutor.testlab_backend.api.v2.bsk_daemon
 */

type DaemonState =
  | { kind: "loading" }
  | { kind: "down"; reason?: string }
  | { kind: "starting"; message?: string }
  | { kind: "ready"; message: string; rawStatus: string }
  | { kind: "unavailable"; message: string; rawStatus: string }
  | { kind: "refreshing"; previous: DaemonState }
  | { kind: "error"; message: string; hint?: string };

interface RuntimeAcceptance {
  status: string;
  detail?: string;
  started_at?: string;
  finished_at?: string;
  model?: string;
  run_id?: string;
  run_status?: string;
  browser_acceptance_channel?: string;
  failure_stage?: string;
  cancellation_status?: string;
  error?: string;
  evidence_file?: string;
}

interface StatusResult {
  alive: boolean | null;
  ready?: boolean;
  message?: string;
  status_error?: string;
  browsers?: Array<Record<string, unknown>>;
  returncode: number;
  stdout?: string;
  stderr?: string;
}

interface ActionResult {
  action: string;
  returncode: number;
  ok: boolean;
  stdout?: string;
  stderr?: string;
  recovery_required?: boolean;
  recovery_command?: string;
}

const API_BASE = "/api/v2/bsk-daemon";

// 错误详情提取由独立的 Node 测试覆盖，React 测试专注于按钮行为。
export function BskDaemonControl() {
  const { t } = useLanguage();
  const [state, setState] = React.useState<DaemonState>({ kind: "loading" });
  const mountedRef = React.useRef(true);
  const [acceptance, setAcceptance] = React.useState<RuntimeAcceptance | null>(null);
  const [acceptanceRunning, setAcceptanceRunning] = React.useState(false);

  const refreshAcceptance = React.useCallback(async () => {
    const response = await fetch("/api/v2/bsk-daemon/runtime-acceptance", {
      credentials: "include", cache: "no-store",
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const result = (await response.json()) as RuntimeAcceptance;
    if (mountedRef.current) setAcceptance(result);
  }, []);

  React.useEffect(() => {
    void refreshAcceptance().catch(() => {
      if (mountedRef.current) setAcceptance({ status: "读取失败", error: "业务验收状态暂不可读，不影响服务健康检查" });
    });
  }, [refreshAcceptance]);

  const runAcceptance = React.useCallback(async () => {
    setAcceptanceRunning(true);
    try {
      const response = await fetch("/api/v2/bsk-daemon/runtime-acceptance/run", {
        method: "POST", credentials: "include",
      });
      const result = (await response.json()) as RuntimeAcceptance;
      if (mountedRef.current) setAcceptance(result);
      if (!response.ok || result.status !== "passed") {
        throw new Error(result.error || result.detail || `HTTP ${response.status}`);
      }
      toast.success("真实模型、Worker 与实际浏览器通道验收通过");
    } catch (error) {
      const message = error instanceof Error ? error.message : "未知错误";
      if (mountedRef.current) setAcceptance((current) => {
        if (current?.status === "failed") return current;
        return { ...(current || {}), status: "请求失败", error: message };
      });
      toast.error(`验收请求失败：${message}`);
    } finally {
      if (mountedRef.current) setAcceptanceRunning(false);
    }
  }, []);

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refresh = React.useCallback(async (opts?: { showRefreshing?: boolean }) => {
    if (mountedRef.current && opts?.showRefreshing !== false) {
      setState((current) => (
        current.kind === "loading" || current.kind === "starting"
          ? current
          : { kind: "refreshing", previous: current }
      ));
    }
    try {
      const res = await fetch(`${API_BASE}/status`, {
        credentials: "include",
        cache: "no-store",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const j = (await res.json()) as StatusResult;
      if (!mountedRef.current) return;
      if (j.alive === false) {
        setState({ kind: "down", reason: j.message || j.stdout || "" });
      } else if (j.alive === true && j.ready) {
        setState({
          kind: "ready",
          message: j.message || "BrowserSkill 与 Chrome 扩展已就绪",
          rawStatus: j.status_error ? [j.stdout, j.stderr].filter(Boolean).join("\n") : j.stdout || "",
        });
      } else {
        setState({
          kind: "unavailable",
          message: j.message || "BrowserSkill 进程存在，但 Chrome 扩展尚不可操作",
          rawStatus: j.status_error ? [j.stdout, j.stderr].filter(Boolean).join("\n") : j.stdout || "",
        });
      }
    } catch (err) {
      if (!mountedRef.current) return;
      // 查询失败不能证明 daemon 未运行，更不能把点击变成启动操作。
      setState({
        kind: "unavailable",
        message: "BrowserSkill 状态查询失败，请检查网络后点击重试",
        rawStatus: err instanceof Error ? err.message : "状态查询请求失败",
      });
    }
  }, []);

  // 首挂载拉一次。不轮询——daemon 仍多由 MCP 页面或这里手动控制。
  React.useEffect(() => {
    void refresh({ showRefreshing: false });
  }, [refresh]);

  React.useEffect(() => {
    if (state.kind !== "error") return;
    const detail = `${state.message}${state.hint ? `\n${state.hint}` : ""}`;
    toast.error(detail, { duration: 12_000 });
  }, [state]);

  const start = React.useCallback(async () => {
    if (!mountedRef.current) return;
    setState({ kind: "starting", message: "正在启动 BrowserSkill daemon…" });
    let action: ActionResult | null = null;
    let fatal: string | null = null;
    try {
      const res = await fetch(`${API_BASE}/start`, {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) {
        fatal = await readActionError(res);
      } else {
        action = (await res.json()) as ActionResult;
        if (!action.ok && !(action.stderr || "").trim() && !(action.stdout || "").trim()) {
          fatal = `启动接口未返回可执行的错误详情（返回码 ${action.returncode}，ok=${String(action.ok)}）`;
        }
      }
    } catch (err) {
      fatal = err instanceof Error ? err.message : "请求失败";
    }
    if (!mountedRef.current) return;
    if (fatal || !action) {
      setState({
        kind: "error",
        message: `${t("webTests.bskDaemonStartFailed")}: ${fatal || "未知错误"}`,
      });
      return;
    }
    if (action.returncode === 3 || action.returncode === 4 || action.recovery_required) {
      setState({
        kind: "error",
        message: `${t("webTests.bskDaemonStartFailed")}: ${daemonErrorDetail(action)}`,
        hint: action.recovery_command
          ? `请在独立登录终端运行: ${action.recovery_command}`
          : t("webTests.bskDaemonSandboxGuide"),
      });
      return;
    }
    if (!action.ok) {
      setState({
        kind: "error",
        message: `${t("webTests.bskDaemonStartFailed")}: ${daemonErrorDetail(action)}`,
      });
      return;
    }
    // 启动 rc=0：daemon 进程已 detached，52800 通常即时挂上。立即查一次，给用户即时反馈。
    void refresh({ showRefreshing: false });
  }, [refresh, t]);

  const isLoading = state.kind === "loading";
  const isStarting = state.kind === "starting";
  const isBusy = state.kind === "refreshing" || isStarting;
  const isReady = state.kind === "ready";
  const isUnavailable = state.kind === "unavailable";
  const isDown = state.kind === "down";
  const isError = state.kind === "error";
  const rawStatus =
    state.kind === "ready" || state.kind === "unavailable" ? state.rawStatus : "";
  const displayMessage =
    state.kind === "ready" || state.kind === "unavailable"
      ? state.message
      : state.kind === "error"
        ? state.message
        : state.kind === "starting"
          ? state.message || "正在启动…"
          : "";

  let icon: React.ReactNode;
  let tooltipText: string;
  let onClick: (() => void) | undefined;
  let variantClass: string;

  if (isLoading) {
    icon = <Loader2 className="h-4 w-4 animate-spin" />;
    tooltipText = t("webTests.bskDaemonTooltip");
    onClick = undefined;
    variantClass = "text-muted-foreground";
  } else if (isStarting) {
    icon = <Loader2 className="h-4 w-4 animate-spin" />;
    tooltipText = t("webTests.bskDaemonStarting") || "正在启动 BrowserSkill daemon";
    onClick = undefined;
    variantClass = "text-blue-600 border-blue-300";
  } else if (state.kind === "refreshing") {
    icon = <Loader2 className="h-4 w-4 animate-spin" />;
    tooltipText = "正在查询 BrowserSkill 与 Chrome 扩展状态";
    onClick = undefined;
    variantClass = "text-muted-foreground";
  } else if (isReady || isUnavailable) {
    icon = (
      <span className="relative inline-flex">
        <Globe className="h-4 w-4" />
        <span
          className={cn(
            "absolute -top-0.5 -right-0.5 h-2 w-2 rounded-full ring-1 ring-background",
            isReady ? "bg-emerald-500" : "bg-amber-500",
          )}
        />
      </span>
    );
    tooltipText = `${displayMessage}${isUnavailable && rawStatus ? ` · ${rawStatus}` : ""} · 点击重试状态查询，不会停止或重启浏览器服务`;
    onClick = () => void refresh();
    variantClass = isReady
      ? "text-emerald-600 border-emerald-300 hover:bg-emerald-50 dark:text-emerald-400 dark:border-emerald-600 dark:hover:bg-emerald-950/40"
      : "text-amber-600 border-amber-300 hover:bg-amber-50 dark:text-amber-400 dark:border-amber-600 dark:hover:bg-amber-950/40";
  } else if (isDown) {
    icon = <Play className="h-4 w-4" />;
    tooltipText = t("webTests.bskDaemonStartTooltip") || "启动 BrowserSkill 浏览器服务";
    onClick = () => void start();
    variantClass = "text-blue-600 border-blue-300 hover:bg-blue-50 dark:text-blue-400 dark:border-blue-600 dark:hover:bg-blue-950/40";
  } else {
    // 上次启动结果不等于当前 daemon 已停机；先只读核对，避免误发第二次 start。
    icon = <Globe className="h-4 w-4" />;
    tooltipText = `${displayMessage}${state.kind === "error" && state.hint ? ` · ${state.hint}` : ""} · 点击重新核对状态，不会停止或重启浏览器服务`;
    onClick = () => void refresh();
    variantClass = "text-amber-600 border-amber-300 hover:bg-amber-50 dark:text-amber-400";
  }

  const acceptanceRunningNow = acceptanceRunning || acceptance?.status === "running";

  return (
    <div className="flex shrink-0 flex-col items-end gap-1">
    <div className="flex shrink-0 items-center gap-2">
    <TooltipProvider delayDuration={300}>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="shrink-0">
            <Button
              variant="outline"
              size="sm"
              onClick={onClick}
              disabled={!onClick || isBusy}
              className={cn("shrink-0", variantClass)}
              aria-label={tooltipText}
            >
              <span className="mr-2 inline-flex items-center">{icon}</span>
              <span>BrowserSkill</span>
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-xs">
          <div className="text-xs">
            <div className="font-medium">{t("webTests.bskDaemonTooltip")}</div>
            <div className="text-muted-foreground">{tooltipText}</div>
            {state.kind === "down" && state.reason && (
              <div className="text-muted-foreground mt-1 break-words opacity-80">{state.reason.slice(0, 200)}</div>
            )}
            {rawStatus && (
              <pre className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap text-[10px] leading-tight opacity-80">
                {rawStatus.slice(0, 500)}
              </pre>
            )}
            {isError && state.kind === "error" && (
              <div role="status" className="mt-1 whitespace-normal font-medium">
                {state.message}
                {state.hint ? ` ${state.hint}` : ""}
              </div>
            )}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
    <TooltipProvider delayDuration={300}>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="shrink-0">
            <Button
              size="sm" variant="outline"
              disabled={acceptanceRunningNow}
              onClick={() => void runAcceptance()}
              aria-label="运行真实业务验收；仅新建 Agent 任务标签页，不借用用户标签页"
            >
              {acceptanceRunningNow ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
              {acceptanceRunningNow ? "验收中" : "运行验收"}
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-sm">
          <div className="space-y-1 text-xs">
            <div className="font-medium">
              {acceptance?.status === "passed" ? "真实业务验收通过" :
                acceptance?.status === "running" ? "真实业务验收运行中" :
                acceptance?.status === "failed" ? "真实业务验收失败" : "尚未执行真实业务验收"}
            </div>
            <div>服务健康与真实业务验收分别记录；点击会新建一次真实模型和浏览器任务。</div>
            <div>只操作本次 Agent 任务标签页，不借用用户标签页或关闭扩展确认。</div>
            {acceptance?.model && <div>模型：{acceptance.model} · Run：{acceptance.run_id || "等待分配"}</div>}
            {acceptance?.browser_acceptance_channel && <div>浏览器：{acceptance.browser_acceptance_channel === "browserskill" ? "BrowserSkill 主链" : "Playwright 互补（需审查通道错误）"}</div>}
            {acceptance?.failure_stage && <div>失败阶段：{acceptance.failure_stage}</div>}
            {acceptance?.cancellation_status && <div>运行中断：{acceptance.cancellation_status}</div>}
            {acceptance?.finished_at && <div>完成：{acceptance.finished_at}</div>}
            {acceptance?.error && <div className="whitespace-normal text-amber-600">{acceptance.error.slice(0, 600)}</div>}
            {acceptance?.evidence_file && <div>证据：{acceptance.evidence_file}</div>}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
    </div>
    {(acceptanceRunningNow || acceptance) && (
      <div
        role="status"
        aria-live="polite"
        className={cn(
          "max-w-md break-words text-right text-xs",
          acceptance?.status === "passed" ? "text-emerald-600 dark:text-emerald-400" :
            acceptance?.status === "failed" || acceptance?.status === "读取失败" || acceptance?.status === "请求失败" ?
              "text-amber-600 dark:text-amber-400" : "text-muted-foreground",
        )}
      >
        {acceptanceRunningNow ? "真实模型与浏览器验收运行中…" :
          acceptance?.status === "passed" ? "真实模型、Worker 与浏览器通道验收通过" :
            acceptance?.status === "failed" ? "真实业务验收失败" :
              acceptance?.status === "读取失败" ? "业务验收状态读取失败" :
                `验收状态：${acceptance?.status || "等待响应"}`}
        {acceptance?.failure_stage && ` · ${acceptance.failure_stage}`}
        {acceptance?.error && ` · ${acceptance.error.slice(0, 240)}`}
      </div>
    )}
    </div>
  );
}
