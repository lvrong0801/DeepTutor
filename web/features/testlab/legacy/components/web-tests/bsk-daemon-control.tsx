"use client";

import * as React from "react";
import { Globe, Loader2, Play } from "lucide-react";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/features/testlab/legacy/components/ui/tooltip";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { daemonErrorDetail } from "./bsk-daemon-error";
import { cn } from "@/features/testlab/legacy/lib/utils";

/**
 * BrowserSkill daemon 与 Chrome 扩展的状态/启动控制。
 *
 * 行为约定(2026-11-17 调整)：
 * - `kind=ready` 或 `unavailable`：点击刷新状态，不重启 daemon，不动用户 Chrome。
 * - `kind=down`（52800 socket 不通／查询失败／daemon 未启动）：点击走
 *   `POST /api/v2/bsk-daemon/start` 启动；启动期间按钮变 `starting`。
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

interface StatusResult {
  alive: boolean;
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
}

const API_BASE = "/api/v2/bsk-daemon";

// Final-line extraction stays separately testable; a React render is not
// needed to validate diagnostics returned by the daemon controller.
export function BskDaemonControl() {
  const { t } = useLanguage();
  const [state, setState] = React.useState<DaemonState>({ kind: "loading" });
  const mountedRef = React.useRef(true);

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
      if (!j.alive) {
        setState({ kind: "down", reason: j.message || j.stdout || "" });
      } else if (j.ready) {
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
      action = (await res.json()) as ActionResult;
      if (!res.ok) {
        fatal = `HTTP ${res.status}`;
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
    if (action.returncode === 3) {
      setState({
        kind: "error",
        message: t("webTests.bskDaemonStartFailed"),
        hint: t("webTests.bskDaemonSandboxGuide"),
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
    // error 状态下，点击重试 start；如原因是 backend 在沙箱，hint 会显示本机 PowerShell 指引。
    icon = <Play className="h-4 w-4" />;
    tooltipText = `${displayMessage}${state.kind === "error" && state.hint ? ` · ${state.hint}` : ""} · 点击重试`;
    onClick = () => void start();
    variantClass = "text-amber-600 border-amber-300 hover:bg-amber-50 dark:text-amber-400";
  }

  return (
    <TooltipProvider delayDuration={300}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            variant="outline"
            onClick={onClick}
            disabled={!onClick || isBusy}
            className={cn("shrink-0", variantClass)}
            aria-label={tooltipText}
          >
            <span className="mr-2 inline-flex items-center">{icon}</span>
            <span>BrowserSkill</span>
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-xs">
          <div className="text-xs">
            <div className="font-medium">{t("webTests.bskDaemonTooltip")}</div>
            <div className="text-muted-foreground">{tooltipText}</div>
            {state.kind === "down" && state.reason && (
              <div className="text-muted-foreground mt-1 break-words opacity-80">{state.reason.slice(0, 200)}</div>
            )}
            {isError && state.kind === "error" && state.hint && (
              <div className="text-muted-foreground mt-1">{state.hint}</div>
            )}
            {rawStatus && (
              <pre className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap text-[10px] leading-tight opacity-80">
                {rawStatus.slice(0, 500)}
              </pre>
            )}
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
