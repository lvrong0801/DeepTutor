"use client";

import * as React from "react";
import type { Assistant } from "@langchain/langgraph-sdk";
import {
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  FileBarChart,
  Loader2,
  MinusCircle,
  RotateCcw,
  XCircle,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { apiClient } from "@/features/testlab/legacy/lib/api/client";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { toast } from "sonner";

interface RunCaseDetail {
  name: string;
  classname?: string;
  status: string;
  duration_ms: number;
  message?: string;
  trace?: string;
}

interface RunDetail {
  id: string;
  identifier: string;
  name: string;
  status: string;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration_ms: number | null;
  created_at: string | null;
  error_message: string | null;
  execution_config: {
    case_no?: string;
    script_path?: string;
    cases?: RunCaseDetail[];
    scope?: string;
    scenarios?: {
      scenario_id?: string;
      web_test_id?: string;
      name?: string;
      scenario_name?: string;
      status?: string;
      total?: number;
      passed?: number;
      failed?: number;
      skipped?: number;
      error_message?: string;
    }[];
    [key: string]: unknown;
  };
  has_report: boolean;
  has_junit?: boolean;
  can_rerun?: boolean;
}

const CASE_STATUS_CONFIG: Record<
  string,
  { label: string; icon: typeof CheckCircle2; className: string }
> = {
  passed: { label: "通过", icon: CheckCircle2, className: "text-green-600" },
  failed: { label: "失败", icon: XCircle, className: "text-red-600" },
  error: { label: "错误", icon: XCircle, className: "text-red-600" },
  skipped: { label: "跳过", icon: MinusCircle, className: "text-muted-foreground" },
};

const RUN_STATUS_CONFIG: Record<string, { label: string; className: string }> = {
  completed: { label: "已完成", className: "border-green-500 text-green-700" },
  failed: { label: "失败", className: "border-red-500 text-red-700" },
  running: { label: "运行中", className: "border-blue-500 text-blue-700" },
};

function formatDuration(ms: number | null): string {
  if (ms === null || ms === undefined) return "-";
  if (ms < 1000) return `${ms}ms`;
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

function formatTime(iso: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { hour12: false });
}

function CaseItem({ item }: { item: RunCaseDetail }) {
  const [expanded, setExpanded] = React.useState(item.status === "failed" || item.status === "error");
  const cfg = CASE_STATUS_CONFIG[item.status] ?? CASE_STATUS_CONFIG.skipped;
  const Icon = cfg.icon;
  const hasDetail = Boolean(item.message || item.trace);

  return (
    <div className="rounded-md border">
      <button
        type="button"
        className="flex w-full items-center gap-2 p-3 text-left"
        onClick={() => hasDetail && setExpanded((v) => !v)}
      >
        <Icon className={`h-4 w-4 shrink-0 ${cfg.className}`} />
        <span className="flex-1 truncate font-mono text-xs">
          {item.classname ? `${item.classname}::${item.name}` : item.name}
        </span>
        <Badge variant="outline" className={`text-xs ${cfg.className}`}>
          {cfg.label}
        </Badge>
        <span className="flex items-center gap-1 text-xs text-muted-foreground">
          <Clock className="h-3 w-3" />
          {formatDuration(item.duration_ms)}
        </span>
        {hasDetail &&
          (expanded ? (
            <ChevronDown className="h-4 w-4 text-muted-foreground" />
          ) : (
            <ChevronRight className="h-4 w-4 text-muted-foreground" />
          ))}
      </button>
      {expanded && hasDetail && (
        <div className="space-y-2 border-t p-3">
          {item.message && (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-red-50 p-2 text-xs text-red-800 dark:bg-red-950/40 dark:text-red-300">
              {item.message}
            </pre>
          )}
          {item.trace && (
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-xs text-muted-foreground">
              {item.trace}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

function buildInterventionPrompt(detail: RunDetail, category: string): string {
  const cfg = detail.execution_config;
  const failedCases = (cfg.cases ?? []).filter(
    (c) => c.status === "failed" || c.status === "error"
  );
  const failedLines = failedCases
    .map((c) => {
      const msg = (c.message ?? "").split("\n")[0].slice(0, 300);
      return `- ${c.classname ? `${c.classname}::${c.name}` : c.name}: ${msg}`;
    })
    .join("\n");
  const errorTail = (detail.error_message ?? "").slice(-800);

  const intro =
    category === "web"
      ? "该次 Web 用例执行存在失败,请协助我人工介入排查(重点判断是否为定位器/断言/页面变更问题),确认原因后帮我修复脚本。"
      : category === "app"
        ? "该次 Android 用例执行存在失败,请协助我人工介入排查(重点判断是否为设备、页面元素或 Midscene 断言问题),确认原因后帮我修复脚本。"
        : "该次 API 用例执行存在失败,请协助我人工介入排查(重点判断是否为参数/断言问题),确认原因后帮我修改用例参数或脚本。";

  return [
    intro,
    "",
    `# 运行信息`,
    `- 运行标识: ${detail.identifier}`,
    cfg.case_no ? `- 用例编号: ${cfg.case_no}` : null,
    cfg.script_path ? `- 脚本: ${cfg.script_path}` : null,
    `- 结果: ${detail.passed} 通过 / ${detail.failed} 失败 / ${detail.skipped} 跳过(共 ${detail.total})`,
    "",
    "# 失败用例明细",
    failedLines || "(无逐用例明细)",
    errorTail ? `\n# 执行输出(尾部)\n${errorTail}` : "",
    "",
    "请先分析失败原因并给出定位结论;若属参数问题,请列出建议修改项,与我确认后再调整用例或脚本。调整完成后我会重新执行验证。",
  ]
    .filter((line): line is string => line !== null)
    .join("\n");
}

export function ApiRunDetailDialog({
  projectId,
  runId,
  open,
  onOpenChange,
  onRefresh,
  category = "api",
}: {
  projectId: string;
  runId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRefresh: () => void;
  category?: string;
}) {
  const [detail, setDetail] = React.useState<RunDetail | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [rerunning, setRerunning] = React.useState(false);
  const [reportOpen, setReportOpen] = React.useState(false);

  const { openChat } = useAIChatPanel();

  React.useEffect(() => {
    if (!open || !runId) return;
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setDetail(null);
      try {
        const data = await apiClient.get<RunDetail>(
          `/projects/${projectId}/reports/runs/${runId}`
        );
        if (!cancelled) setDetail(data);
      } catch (e) {
        if (!cancelled) {
          toast.error("加载运行详情失败: " + (e as Error).message);
          onOpenChange(false);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, [open, runId, projectId]);

  const refreshRef = React.useRef(onRefresh);
  React.useEffect(() => {
    refreshRef.current = onRefresh;
  }, [onRefresh]);

  const handleRerun = async () => {
    if (!detail) return;
    setRerunning(true);
    try {
      const result = await apiClient.post<{
        identifier: string;
        status: string;
        passed: number;
        failed: number;
        error?: string;
      }>(`/projects/${projectId}/reports/runs/${detail.id}/rerun`);
      if (result.status === "running" || result.status === "pending") {
        toast.success(`已创建新的父运行 ${result.identifier}，正在执行；明细稍后在报告中刷新`);
      } else if (result.status === "completed") {
        toast.success(
          `重新执行完成(${result.identifier}): ${result.passed} 通过 / ${result.failed} 失败`
        );
      } else {
        toast.warning(
          `重新执行结束(${result.identifier}),状态 ${result.status}: ${result.failed} 失败${result.error ? " — " + result.error : ""}`
        );
      }
      refreshRef.current();
      onOpenChange(false);
    } catch (e) {
      toast.error("重新执行失败: " + (e as Error).message);
    } finally {
      setRerunning(false);
    }
  };

  const handleIntervene = () => {
    if (!detail) return;
    // 每类助手使用各自能力命名空间，不以共享执行协议串用工具。
    const isWeb = category === "web";
    const isAndroid = category === "app";
    const graphId = isWeb ? "web_agent" : isAndroid ? "android_agent" : "api_agent";
    const title = isWeb ? "Web 功能助手" : isAndroid ? "Android 测试助手" : "用例库 AI 助手";
    const assistant: Assistant = {
      assistant_id: graphId,
      graph_id: graphId,
      config: {
        configurable: {
          project_identifier: projectId,
          folder_id: "",
        },
      },
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      metadata: {},
      version: 1,
      name: title,
      context: {},
    };
    openChat(
      isWeb ? "web-tests" : isAndroid ? "android-tests" : "api-tests",
      assistant,
      title,
      () => onRefresh(),
      buildInterventionPrompt(detail, category),
      "split"
    );
  };

  const cfg = detail?.execution_config;
  const cases = cfg?.cases ?? [];
  const statusCfg = detail?.status ? RUN_STATUS_CONFIG[detail.status] : undefined;

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="flex max-h-[85vh] max-w-3xl flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              运行详情
              {statusCfg && (
                <Badge variant="outline" className={`text-xs ${statusCfg.className}`}>
                  {statusCfg.label}
                </Badge>
              )}
            </DialogTitle>
            <DialogDescription asChild>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
                {detail && (
                  <>
                    <span className="font-mono">{detail.identifier}</span>
                    <span className="truncate">{detail.name}</span>
                    <span>{formatTime(detail.created_at)}</span>
                    <span className="flex items-center gap-1">
                      <Clock className="h-3 w-3" />
                      {formatDuration(detail.duration_ms)}
                    </span>
                  </>
                )}
              </div>
            </DialogDescription>
          </DialogHeader>

          {loading || !detail ? (
            <div className="flex items-center justify-center py-16">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            </div>
          ) : (
            <>
              <div className="flex items-center gap-4 rounded-md bg-muted/50 px-3 py-2 text-sm">
                <span className="text-green-600">{detail.passed} 通过</span>
                <span className="text-red-600">{detail.failed} 失败</span>
                {detail.skipped > 0 && (
                  <span className="text-muted-foreground">{detail.skipped} 跳过</span>
                )}
                <span className="text-muted-foreground">共 {detail.total} 个用例</span>
                {cfg?.case_no && (
                  <span className="ml-auto font-mono text-xs text-muted-foreground">
                    用例 {cfg.case_no}
                  </span>
                )}
              </div>

              <div className="min-h-0 flex-1 space-y-2 overflow-y-auto pr-1">
                {cfg?.scope === "operation" && (cfg.scenarios?.length ?? 0) > 0 && (
                  <section className="space-y-2 rounded-md border p-3" aria-label="逐场景结果">
                    <h3 className="text-sm font-medium">逐场景结果（同一父运行）</h3>
                    {cfg.scenarios?.map((scenario, index) => (
                      <div key={`${scenario.scenario_id ?? scenario.web_test_id ?? "scene"}-${index}`} className="rounded bg-muted/40 px-3 py-2 text-xs">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-medium">{scenario.name ?? scenario.scenario_name ?? `场景 ${index + 1}`}</span>
                          <span>{scenario.status ?? "-"}</span>
                        </div>
                        <div className="mt-1 text-muted-foreground">
                          共 {scenario.total ?? 0} 项，{scenario.passed ?? 0} 通过 / {scenario.failed ?? 0} 失败 / {scenario.skipped ?? 0} 跳过
                        </div>
                        {scenario.error_message && <p className="mt-1 text-red-600">{scenario.error_message}</p>}
                      </div>
                    ))}
                  </section>
                )}
                {cases.length > 0 ? (
                  cases.map((item, idx) => (
                    <CaseItem key={`${item.classname}::${item.name}-${idx}`} item={item} />
                  ))
                ) : (
                  <div className="py-8 text-center text-sm text-muted-foreground">
                    该运行没有逐用例明细(可能执行早期即中断)
                  </div>
                )}
                {detail.error_message && (
                  <div className="space-y-1">
                    <div className="text-xs font-medium text-muted-foreground">
                      执行输出(尾部)
                    </div>
                    <pre className="max-h-56 overflow-auto whitespace-pre-wrap rounded border bg-muted p-2 text-xs text-muted-foreground">
                      {detail.error_message}
                    </pre>
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center justify-end gap-2 border-t pt-4">
                <Button
                  variant="outline"
                  onClick={() => setReportOpen(true)}
                  disabled={!detail.has_report}
                  title={detail.has_report ? undefined : "该次运行没有汇总报告"}
                >
                  <FileBarChart className="mr-2 h-4 w-4" />
                  查看测试报告
                </Button>
                {(category === "web" || category === "app") && (
                  <Button
                    variant="outline"
                    disabled={!detail.has_junit}
                    title={detail.has_junit ? "下载该次运行的 JUnit XML" : "该次运行没有 JUnit 报告"}
                    onClick={() => {
                      window.location.assign(`/api/v2/projects/${projectId}/reports/runs/${detail.id}/junit`);
                    }}
                  >
                    <Download className="mr-2 h-4 w-4" />
                    下载 JUnit
                  </Button>
                )}
                <Button variant="outline" onClick={handleIntervene}>
                  <Bot className="mr-2 h-4 w-4" />
                  AI 介入排查
                </Button>
                <Button onClick={handleRerun} disabled={rerunning || detail.can_rerun !== true}>
                  {rerunning ? (
                    <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  ) : (
                    <RotateCcw className="mr-2 h-4 w-4" />
                  )}
                  重新执行
                </Button>
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={reportOpen} onOpenChange={setReportOpen}>
        <DialogContent className="flex h-[90vh] max-w-[95vw] flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {category === "app" ? "Android 汇总测试报告" : "测试报告"}
              {detail && (
                <span className="font-mono text-xs font-normal text-muted-foreground">
                  {detail.identifier}
                </span>
              )}
              {detail && (
                <a
                  href={`/api/v2/projects/${projectId}/reports/runs/${detail.id}/allure`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ml-auto text-xs font-normal text-muted-foreground underline-offset-4 hover:underline"
                >
                  新窗口打开
                </a>
              )}
            </DialogTitle>
            <DialogDescription className="sr-only">本次父运行的汇总测试报告</DialogDescription>
          </DialogHeader>
          <div className="min-h-0 flex-1 overflow-hidden rounded-md border">
            {detail && (
              <iframe
                title="汇总测试报告"
                src={`/api/v2/projects/${projectId}/reports/runs/${detail.id}/allure`}
                className="h-full w-full"
              />
            )}
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
