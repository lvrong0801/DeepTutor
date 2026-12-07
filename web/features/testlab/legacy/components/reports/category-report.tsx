"use client";

import * as React from "react";
import {
  CheckCircle2,
  XCircle,
  Clock,
  FileText,
  Download,
  Inbox,
  Loader2,
  Globe,
  Database,
  Smartphone,
  PlayCircle,
  Trash2,
  Gauge,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Tooltip } from "@/shared/ui/Tooltip";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Progress } from "@/features/testlab/legacy/components/ui/progress";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import { apiClient } from "@/features/testlab/legacy/lib/api/client";
import { ApiRunDetailDialog } from "@/features/testlab/legacy/components/reports/api-run-detail-dialog";
import { RunDetailDialog as PerfRunDetailDialog } from "@/features/testlab/legacy/components/perf/run-detail-dialog";
import { toast } from "sonner";
import { Layers, ChevronRight } from "lucide-react";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";

export type ReportCategory = "api" | "web" | "app" | "perf";
type PerfReportFormat = "html" | "markdown" | "json" | "csv";
const REPORT_EXTENSIONS: Record<PerfReportFormat, string> = { html: "html", markdown: "md", json: "json", csv: "csv" };

interface RunStatChild {
  id: string;
  identifier: string;
  name: string;
  category?: string;
  status: string;
  duration_ms: number | null;
  created_at?: string | null;
  has_perf_report?: boolean;
  rps?: number | null;
  p95_ms?: number | null;
  error_rate?: number | null;
}

interface RunStat {
  id: string;
  identifier: string;
  name: string;
  passed: number;
  failed: number;
  skipped: number;
  total: number;
  status: string | null;
  duration_ms: number | null;
  created_at: string | null;
  scope?: string | null;
  can_rerun?: boolean;
  has_report?: boolean;
  has_perf_report?: boolean;
  /** 组态:批量执行合并记录 */
  is_group?: boolean;
  children?: RunStatChild[];
}

interface CategoryReportData {
  total_tests: number;
  total_runs: number;
  pass_rate: number;
  avg_execution_ms: number | null;
  run_stats: RunStat[];
}

interface ReportsSummary {
  range: string;
  categories: Record<ReportCategory, CategoryReportData>;
}

const CATEGORY_CONFIG: Record<
  ReportCategory,
  { label: string; icon: typeof Database; testsLabel: string }
> = {
  api: { label: "API 测试", icon: Database, testsLabel: "接口测试套件" },
  web: { label: "Web 自动化测试", icon: Globe, testsLabel: "Web 测试套件" },
  app: { label: "APP 测试", icon: Smartphone, testsLabel: "测试场景" },
  perf: { label: "性能测试", icon: Gauge, testsLabel: "业务场景" },
};

const RUN_STATUS_CONFIG: Record<string, { label: string; className: string }> = {
  completed: { label: "已完成", className: "border-green-500 text-green-700" },
  failed: { label: "失败", className: "border-red-500 text-red-700" },
  running: { label: "运行中", className: "border-blue-500 text-blue-700" },
  pending: { label: "等待中", className: "border-gray-400 text-gray-600" },
  cancelled: { label: "已取消", className: "border-gray-400 text-gray-600" },
};

function formatDuration(ms: number | null): string {
  if (ms === null || ms === undefined) return "-";
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes ? `${hours}h ${restMinutes}m` : `${hours}h`;
}

function EmptyHint({ text }: { text: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-12 text-muted-foreground">
      <Inbox className="mb-3 h-10 w-10" />
      <p className="text-sm">{text}</p>
    </div>
  );
}

export function CategoryReport({
  projectId,
  category,
  perfCategory,
}: {
  projectId: string;
  category: ReportCategory;
  perfCategory?: "llm" | "business";
}) {
  const [dateRange, setDateRange] = React.useState("7d");
  const [runLimit, setRunLimit] = React.useState(20);
  const [summary, setSummary] = React.useState<ReportsSummary | null>(null);
  // 首屏加载与后台刷新分离:详情/删除/轮询触发的再拉取不再把整块列表打成转圈
  // (2026-10-31 实案:详情弹窗 onRefresh 后页面卡在刷新态)
  const [initialLoading, setInitialLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [reloadKey, setReloadKey] = React.useState(0);
  const [detailRunId, setDetailRunId] = React.useState<string | null>(null);
  const [detailOpen, setDetailOpen] = React.useState(false);
  const [exportingId, setExportingId] = React.useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<RunStat | null>(null);
  const [deletingId, setDeletingId] = React.useState<string | null>(null);
  // 组(批量执行)详情弹窗:外层组记录,内嵌子 run 列表;点击子行再跳单 run 详情
  const [groupDetail, setGroupDetail] = React.useState<RunStat | null>(null);
  const [groupOpen, setGroupOpen] = React.useState(false);
  const [exportFormats, setExportFormats] = React.useState<Record<string, PerfReportFormat>>({});

  const exportRun = async (run: RunStat, format: PerfReportFormat = "html") => {
    setExportingId(run.id);
    try {
      const url =
        category === "perf" && run.has_perf_report
          ? `/api/v2/projects/${projectId}/perf-runs/${run.id}/report?download=true&format=${encodeURIComponent(format)}`
          : `/api/v2/projects/${projectId}/reports/runs/${run.id}/allure?download=true`;
      const resp = await fetch(url, { credentials: "include" });
      if (!resp.ok) {
        const err = await resp.json().catch(() => null);
        throw new Error(err?.detail || `下载失败(${resp.status})`);
      }
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objUrl;
      const extension = category === "perf" ? REPORT_EXTENSIONS[format] : "html";
      a.download = `${run.identifier || "test-report"}.${extension}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objUrl);
      toast.success("报告已下载");
    } catch (e) {
      toast.error("导出失败: " + (e as Error).message);
    } finally {
      setExportingId(null);
    }
  };

  const confirmDeleteRun = async () => {
    const run = deleteTarget;
    if (!run) return;
    setDeletingId(run.id);
    try {
      await apiClient.delete(`/projects/${projectId}/reports/runs/${run.id}`);
      toast.success(`运行记录 ${run.identifier} 已删除`);
      setDeleteTarget(null);
      if (detailRunId === run.id) {
        setDetailOpen(false);
        setDetailRunId(null);
      }
      setReloadKey((k) => k + 1);
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setDeletingId(null);
    }
  };

  React.useEffect(() => {
    let cancelled = false;
    const timeout = new Promise<never>((_, reject) =>
      setTimeout(() => reject(new Error("请求超时(15s),请检查后端 8002")), 15000)
    );
    const load = async () => {
      setRefreshing(true);
      try {
        const data = await Promise.race([
          apiClient.get<ReportsSummary>(`/projects/${projectId}/reports/summary`, {
            params: { range: dateRange, run_limit: runLimit, perf_category: perfCategory },
          }),
          timeout,
        ]);
        if (!cancelled) setSummary(data);
      } catch (e) {
        if (!cancelled && !summary) {
          setSummary(null);
          toast.error("加载报告统计失败: " + (e as Error).message);
        }
      } finally {
        if (!cancelled) {
          setInitialLoading(false);
          setRefreshing(false);
        }
      }
    };
    load();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, dateRange, runLimit, reloadKey, perfCategory]);

  const cfg = CATEGORY_CONFIG[category];
  const report = summary?.categories?.[category] ?? {
    total_tests: 0,
    total_runs: 0,
    pass_rate: 0,
    avg_execution_ms: null,
    run_stats: [],
  };

  return (
    <div className="space-y-6">
      {/* 工具栏 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Select
            value={dateRange}
            onValueChange={(v) => {
              setDateRange(v);
              // 切换时间范围时重置列表加载条数
              setRunLimit(20);
            }}
          >
            <SelectTrigger className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="7d">最近 7 天</SelectItem>
              <SelectItem value="30d">最近 30 天</SelectItem>
              <SelectItem value="90d">最近 90 天</SelectItem>
              <SelectItem value="all">全部时间</SelectItem>
            </SelectContent>
          </Select>
          {refreshing && <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />}
        </div>
      </div>

      <div className="space-y-4">
        {/* 概览卡片 */}
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-center justify-between">
              <span className="text-sm text-muted-foreground">用例总数</span>
              <FileText className="h-4 w-4 text-muted-foreground" />
            </div>
            <div className="mt-2 text-2xl font-bold">{report.total_tests}</div>
            <div className="mt-1 text-xs text-muted-foreground">{cfg.testsLabel}</div>
          </div>

          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-center justify-between">
              <span className="text-sm text-muted-foreground">运行次数</span>
              <PlayCircle className="h-4 w-4 text-muted-foreground" />
            </div>
            <div className="mt-2 text-2xl font-bold">{report.total_runs}</div>
            <div className="mt-1 text-xs text-muted-foreground">所选时间范围内</div>
          </div>

          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-center justify-between">
              <span className="text-sm text-muted-foreground">通过率</span>
              <CheckCircle2 className="h-4 w-4 text-green-500" />
            </div>
            <div className="mt-2 text-2xl font-bold">{report.pass_rate}%</div>
            <Progress value={report.pass_rate} className="mt-2" />
          </div>

          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-center justify-between">
              <span className="text-sm text-muted-foreground">平均执行时间</span>
              <Clock className="h-4 w-4 text-muted-foreground" />
            </div>
            <div className="mt-2 text-2xl font-bold">
              {formatDuration(report.avg_execution_ms)}
            </div>
            <div className="mt-1 text-xs text-muted-foreground">所选时间范围内</div>
          </div>
        </div>

        {/* 最近运行记录 */}
        <div className="rounded-lg border bg-card">
          <div className="flex items-center justify-between border-b p-4">
            <h3 className="font-medium">最近运行记录</h3>
            <span className="text-xs text-muted-foreground">
              范围内共 {report.total_runs} 条，已显示 {report.run_stats.length} 条
            </span>
          </div>
          {initialLoading ? (
            <div className="flex items-center justify-center py-12">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            </div>
          ) : report.run_stats.length === 0 ? (
            <EmptyHint text="所选时间范围内暂无测试运行记录" />
          ) : (
            <div className="divide-y">
              {report.run_stats.map((run) => {
                const passRate = run.total
                  ? Math.round((run.passed / run.total) * 100)
                  : 0;
                const statusCfg = run.status ? RUN_STATUS_CONFIG[run.status] : undefined;
                return (
                  <div key={run.id} className="flex flex-col gap-4 p-4 xl:flex-row xl:items-center">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="break-words font-medium" title={run.name}>
                          {run.name}
                        </span>
                        {run.is_group && (
                          <Badge
                            variant="outline"
                            className="shrink-0 text-xs border-violet-400 text-violet-700"
                            title={`本批共执行 ${run.total} 个场景,已合并为一条记录`}
                          >
                            <Layers className="mr-1 h-3 w-3" />
                            批量×{run.total}
                          </Badge>
                        )}
                        <span className="shrink-0 text-xs text-muted-foreground font-mono">
                          {run.identifier}
                        </span>
                        {statusCfg && (
                          <Badge
                            variant="outline"
                            className={`shrink-0 text-xs ${statusCfg.className}`}
                          >
                            {statusCfg.label}
                          </Badge>
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
                        <span className="flex shrink-0 items-center gap-1 whitespace-nowrap text-green-600">
                          <CheckCircle2 className="h-4 w-4" />
                          {run.passed} 通过
                        </span>
                        <span className="flex shrink-0 items-center gap-1 whitespace-nowrap text-red-600">
                          <XCircle className="h-4 w-4" />
                          {run.failed} 失败
                        </span>
                        {run.skipped > 0 && (
                          <span className="text-muted-foreground">{run.skipped} 跳过</span>
                        )}
                        <span className="text-muted-foreground">共 {run.total} 个用例</span>
                        {run.duration_ms != null && (
                          <span className="flex items-center gap-1 text-muted-foreground">
                            <Clock className="h-3.5 w-3.5" />
                            {formatDuration(run.duration_ms)}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 xl:shrink-0">
                      <div className="hidden w-40 items-center gap-2 sm:flex">
                        <Progress value={passRate} className="w-28" />
                        <span className="w-10 text-right text-sm">{passRate}%</span>
                      </div>
                      <>
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => {
                              if (category === "perf" && run.is_group) {
                                setGroupDetail(run);
                                setGroupOpen(true);
                              } else {
                                setDetailRunId(run.id);
                                setDetailOpen(true);
                              }
                            }}
                          >
                            详情
                          </Button>
                          {category === "perf" && run.has_perf_report && (
                            <Tooltip label="在新标签页查看该次运行的性能报告">
                              <Button variant="outline" size="sm" asChild>
                                <a
                                  href={`/api/v2/projects/${projectId}/perf-runs/${run.id}/report`}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  aria-label={`查看 ${run.identifier} 性能测试报告`}
                                >
                                  <Gauge className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                                  测试报告
                                </a>
                              </Button>
                            </Tooltip>
                          )}
                          {run.has_report && (
                            <div className="flex items-center gap-1">
                            <Button
                              variant="outline"
                              size="sm"
                              title={
                                category === "perf" && run.has_perf_report
                                  ? "下载该次运行的性能单文件 HTML 报告"
                                  : category === "app"
                                    ? "下载该次运行的 Android 汇总 HTML 报告"
                                    : "下载该次运行的 Allure 单文件 HTML 报告"
                              }
                              disabled={exportingId === run.id}
                              onClick={() => exportRun(run, exportFormats[run.id] || "html")}
                            >
                              {exportingId === run.id ? (
                                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <Download className="mr-1.5 h-3.5 w-3.5" />
                              )}
                              {category === "perf" ? "下载报告" : "导出报告"}
                            </Button>
                            {category === "perf" && run.has_perf_report && (
                              <select
                                aria-label={`选择 ${run.identifier} 报告导出格式`}
                                className="h-8 rounded-md border bg-background px-1.5 text-xs"
                                value={exportFormats[run.id] || "html"}
                                disabled={exportingId === run.id}
                                onChange={(event) => setExportFormats((current) => ({ ...current, [run.id]: event.target.value as PerfReportFormat }))}
                                title="选择报告格式后点击“导出报告”；HTML 报告内也可打印为 PDF"
                              >
                                <option value="html">HTML</option>
                                <option value="markdown">Markdown</option>
                                <option value="json">JSON</option>
                                <option value="csv">19项 CSV</option>
                              </select>
                            )}
                            </div>
                          )}
                          {run.is_group && (
                            <Button
                              variant="outline"
                              size="sm"
                              disabled
                              title="请在批量详情中逐条查看场景；批量行提供整体报告，不提供直接删除"
                            >
                              <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                              删除
                            </Button>
                          )}
                          {!run.is_group && (
                          <Button
                            variant="outline"
                            size="sm"
                            title={
                              category === "perf"
                                ? "删除该次运行记录及其性能报告"
                                : category === "app"
                                  ? "删除该次运行记录及其 Android 汇总报告"
                                  : "删除该次运行记录及其 Allure 报告"
                            }
                            disabled={deletingId === run.id || run.status === "running" || run.status === "pending"}
                            onClick={() => setDeleteTarget(run)}
                            className="text-red-600 hover:bg-red-50 hover:text-red-700"
                          >
                            {deletingId === run.id ? (
                              <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                            )}
                            删除
                          </Button>
                          )}
                      </>
                    </div>
                  </div>
                );
              })}
              {report.run_stats.length < report.total_runs && (
                <div className="flex justify-center p-4">
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={refreshing}
                    onClick={() => setRunLimit((n) => n + 20)}
                  >
                    {refreshing && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                    加载更多（还有 {report.total_runs - report.run_stats.length} 条）
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {(category === "api" || category === "web" || category === "app") && (
        <ApiRunDetailDialog
          projectId={projectId}
          runId={detailRunId}
          open={detailOpen}
          onOpenChange={setDetailOpen}
          onRefresh={() => setReloadKey((k) => k + 1)}
          category={category}
        />
      )}

      {category === "perf" && (
        <PerfRunDetailDialog
          projectId={projectId}
          runId={detailRunId}
          open={detailOpen}
          onOpenChange={setDetailOpen}
          onRefresh={() => setReloadKey((k) => k + 1)}
        />
      )}

      {/* 批量执行组详情弹窗:列出组内每个场景,逐条可下载/进单 run 详情 */}
      {category === "perf" && groupDetail && (
        <Dialog open={groupOpen} onOpenChange={setGroupOpen}>
          <DialogContent className="max-h-[90vh] w-[92vw] max-w-4xl overflow-hidden flex flex-col">
            <DialogHeader>
              <DialogTitle className="flex flex-wrap items-center gap-2">
                <Layers className="h-4 w-4 text-violet-600" />
                <span>{groupDetail.name}</span>
                <Badge
                  variant="outline"
                  className="text-xs border-violet-400 text-violet-700"
                >
                  批量×{groupDetail.total}
                </Badge>
              </DialogTitle>
              <DialogDescription className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span>组内运行 {groupDetail.total} 条</span>
                <span className="text-green-600">{groupDetail.passed} 完成</span>
                {groupDetail.failed > 0 && (
                  <span className="text-red-600">{groupDetail.failed} 失败</span>
                )}
                {groupDetail.skipped > 0 && (
                  <span className="text-muted-foreground">{groupDetail.skipped} 跳过</span>
                )}
              </DialogDescription>
            </DialogHeader>
            <div className="overflow-y-auto pr-1">
              <div className="divide-y rounded-md border">
                {(groupDetail.children || []).map((c) => {
                  const cStatus =
                    RUN_STATUS_CONFIG[c.status || "" as keyof typeof RUN_STATUS_CONFIG];
                  return (
                    <div key={c.id} className="flex items-center gap-3 p-3">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-sm">{c.name}</span>
                          <span className="font-mono text-xs text-muted-foreground">
                            {c.identifier}
                          </span>
                          {cStatus && (
                            <Badge variant="outline" className={`text-xs ${cStatus.className}`}>
                              {cStatus.label}
                            </Badge>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                          {c.rps != null && <span>{c.rps.toFixed(1)} req/s</span>}
                          {c.p95_ms != null && <span>p95 {c.p95_ms.toFixed(0)}ms</span>}
                          {c.error_rate != null && (
                            <span>错误率 {c.error_rate.toFixed(2)}%</span>
                          )}
                          {c.duration_ms != null && <span>{formatDuration(c.duration_ms)}</span>}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        {c.has_perf_report && (
                          <Tooltip label="在新标签页查看该子运行的性能报告">
                            <Button variant="ghost" size="sm" asChild>
                              <a
                                href={`/api/v2/projects/${projectId}/perf-runs/${c.id}/report`}
                                target="_blank"
                                rel="noopener noreferrer"
                                aria-label={`查看 ${c.identifier} 性能测试报告`}
                              >
                                <Gauge className="h-3.5 w-3.5" aria-hidden="true" />
                              </a>
                            </Button>
                          </Tooltip>
                        )}
                        <Button
                          variant="ghost"
                          size="sm"
                          title="打开场景运行详情"
                          onClick={() => {
                            setGroupOpen(false);
                            setDetailRunId(c.id);
                            setDetailOpen(true);
                          }}
                        >
                          <ChevronRight className="h-4 w-4" />
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </DialogContent>
        </Dialog>
      )}

      <ConfirmDeleteDialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletingId) setDeleteTarget(null);
        }}
        title="删除这条运行记录吗?"
        description={
          deleteTarget
            ? `${deleteTarget.name} (${deleteTarget.identifier}) — 通过 ${deleteTarget.passed} / 失败 ${deleteTarget.failed} / 共 ${deleteTarget.total} 个用例。`
            : undefined
        }
        targetLabel={deleteTarget?.name}
        cascadeNote={
          category === "perf"
            ? "将同时删除该次运行的压测产物与性能 HTML 报告文件,此操作无法撤销。"
            : category === "app"
              ? "将同时删除该次运行的 Android 原子附件、JUnit 与 HTML 汇总报告,此操作无法撤销。"
              : "将同时删除该次运行的 Allure 原始结果与 HTML 报告文件,此操作无法撤销。"
        }
        confirmLabel="确认删除"
        cancelLabel="取消"
        busy={!!deletingId}
        busyLabel="删除中…"
        onConfirm={confirmDeleteRun}
      />
    </div>
  );
}
