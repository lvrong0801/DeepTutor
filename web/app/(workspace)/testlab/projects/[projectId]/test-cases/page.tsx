"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  Activity,
  BookOpen,
  CheckCircle2,
  CircleSlash,
  ClipboardCheck,
  Clock,
  FileText,
  Loader2,
  MessageSquare,
  Plus,
  Sparkles,
  XCircle,
} from "lucide-react";
import type { Assistant } from "@langchain/langgraph-sdk";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { PageLoading } from "@/features/testlab/legacy/components/ui/page-loading";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import {
  TASK_KIND_LABELS,
  TASK_STATUS_LABELS,
  testcaseGenApi,
  type AnalysisBatch,
  type GenTask,
} from "@/features/testlab/legacy/lib/api/testcase-gen";

const TASK_LINKS: Record<string, string> = {
  analyze: "/test-cases/review",
  generate: "/test-cases/library",
  expert_review: "/test-cases/review",
};

function TaskStatusIcon({ status }: { status: string }) {
  switch (status) {
    case "done":
      return <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-500" />;
    case "error":
      return <XCircle className="h-3.5 w-3.5 shrink-0 text-destructive" />;
    case "running":
      return <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-primary" />;
    case "pending":
      return <Clock className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
    default:
      return <CircleSlash className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
  }
}

export default function TestCasesWorkbenchPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const href = (p: string) => `/testlab/projects/${projectId}${p}`;
  const { openChat } = useAIChatPanel();

  const buildAssistant = React.useCallback((): Assistant => ({
    assistant_id: "testcase_generator_agent",
    graph_id: "testcase_generator_agent",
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
    name: "测试用例 AI 助手",
    context: {},
  }), [projectId]);

  const [loading, setLoading] = React.useState(true);
  const [caseTotal, setCaseTotal] = React.useState(0);
  const [pendingPoints, setPendingPoints] = React.useState(0);
  const [runningTasks, setRunningTasks] = React.useState(0);
  const [docCount, setDocCount] = React.useState(0);
  const [batches, setBatches] = React.useState<AnalysisBatch[]>([]);
  const [tasks, setTasks] = React.useState<GenTask[]>([]);

  // 加载工作台汇总数据。提取成 useCallback 以便:
  //  - 进入页面时 useEffect 拉首屏
  //  - AI 助手流完成时作为 onTestCreated 回调被软刷
  // 2026-11-12 接入 onTestCreated:openChat 第 4 参不再是 undefined。
  const loadSummary = React.useCallback(async () => {
    const [stats, points, taskRes, batchRes, docRes] = await Promise.allSettled([
      testcaseGenApi.getStats(projectId),
      testcaseGenApi.listPoints(projectId, { review_state: "pending", limit: 1 }),
      testcaseGenApi.listTasks(projectId, 10),
      testcaseGenApi.listBatches(projectId, 6),
      testcaseGenApi.listDocuments(projectId),
    ]);
    if (stats.status === "fulfilled") setCaseTotal(stats.value.total ?? 0);
    if (points.status === "fulfilled") setPendingPoints(points.value.total ?? 0);
    if (taskRes.status === "fulfilled") {
      const items = taskRes.value.tasks ?? [];
      setTasks(items);
      setRunningTasks(items.filter((t) => t.status === "running" || t.status === "pending").length);
    }
    if (batchRes.status === "fulfilled") setBatches(batchRes.value.batches ?? []);
    if (docRes.status === "fulfilled") setDocCount(docRes.value.documents?.length ?? 0);
    setLoading(false);
  }, [projectId]);

  React.useEffect(() => {
    loadSummary();
  }, [loadSummary]);

  // onTestCreated 期望稳定函数身份;loadSummary 已经 useCallback,但仍套一层 ref
  // 以与 web/api/android/pentest 模块保持同一约定。
  const loadSummaryRef = React.useRef(loadSummary);
  React.useEffect(() => {
    loadSummaryRef.current = loadSummary;
  }, [loadSummary]);
  const handleAITestCreated = React.useCallback(() => {
    loadSummaryRef.current();
  }, []);

  const statCards = [
    { label: "测试用例", value: caseTotal, icon: FileText, to: href("/test-cases/library") },
    { label: "待评审测试点", value: pendingPoints, icon: ClipboardCheck, to: href("/test-cases/review") },
    { label: "运行中任务", value: runningTasks, icon: Activity, to: href("/test-cases/design") },
    { label: "用例文档", value: docCount, icon: BookOpen, to: href("/test-cases/documents") },
  ];

  return (
    <>
      <div className="flex flex-col gap-5">
        {/* 页头 */}
        <header className="flex flex-wrap items-center gap-3">
          <div className="min-w-0 flex-1">
            <h1 className="text-lg font-semibold text-foreground">工作台</h1>
            <p className="text-xs text-muted-foreground">
              测试资产、评审队列与运行中的任务，一页尽览。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              onClick={() => openChat("test-cases", buildAssistant(), "测试用例 AI 助手", handleAITestCreated, undefined, "split")}
              className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
            >
              <MessageSquare className="mr-1.5 h-3.5 w-3.5" />
              AI 助手
            </Button>
            <Link href={href("/test-cases/design")}>
              <Button size="sm">
                <Plus className="mr-1.5 h-3.5 w-3.5" />
                新建生成
              </Button>
            </Link>
          </div>
        </header>

        {loading ? (
          <PageLoading text="工作台数据加载中..." />
        ) : (
          <>
            {/* 新手引导(首次无数据时展示) */}
            {batches.length === 0 && tasks.length === 0 && (
              <section className="relative shrink-0 overflow-hidden rounded-2xl border border-primary/30 bg-primary/5 p-5">
                <div className="flex flex-wrap items-center gap-4">
                  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-primary/10 text-primary">
                    <Sparkles className="h-5 w-5" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium text-foreground">
                      第一次来？10 分钟跑通你的第一次 AI 测试生成
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      指引会带你完成:粘贴需求或上传文档,以及「需求 → 测试点 → 用例」完整工作流。
                    </p>
                  </div>
                  <Link href={href("/test-cases/design")}>
                    <Button size="sm">开始生成</Button>
                  </Link>
                </div>
              </section>
            )}

            {/* 统计卡片 */}
            <div className="testlab-stats-grid">
              {statCards.map((card) => (
                <Link
                  key={card.label}
                  href={card.to}
                  className="group rounded-2xl border border-border bg-card p-4 transition-shadow hover:shadow-md"
                >
                  <div className="flex items-center gap-2 text-xs text-muted-foreground">
                    <card.icon className="h-3.5 w-3.5" />
                    {card.label}
                  </div>
                  <div className="mt-2 text-2xl font-semibold tabular-nums text-foreground">
                    {card.value}
                  </div>
                </Link>
              ))}
            </div>

            <div className="testlab-two-col-grid">
              {/* 评审进度 */}
              <section className="rounded-2xl border border-border bg-card p-4">
                <div className="mb-3 flex items-center justify-between gap-2">
                  <h2 className="text-sm font-medium text-foreground">评审进度</h2>
                  <Link
                    href={href("/test-cases/review")}
                    className="text-xs text-muted-foreground transition-colors hover:text-foreground"
                  >
                    全部批次
                  </Link>
                </div>
                {batches.length === 0 ? (
                  <p className="py-4 text-center text-xs text-muted-foreground">
                    还没有分析批次 —— 从「
                    <Link
                      href={href("/test-cases/design")}
                      className="text-primary hover:underline"
                    >
                      用例设计
                    </Link>
                    」开始。
                  </p>
                ) : (
                  <ul className="space-y-1.5">
                    {batches.map((b) => {
                      const total = (b.reviewed_count ?? 0) + (b.pending_count ?? 0);
                      const pct = total > 0 ? Math.round(((b.reviewed_count ?? 0) / total) * 100) : 0;
                      return (
                        <li key={b.id}>
                          <Link
                            href={href("/test-cases/review")}
                            className="block rounded-xl border border-border/60 px-3 py-2 transition-colors hover:bg-muted"
                          >
                            <div className="flex items-center gap-2.5">
                              <span className="min-w-0 flex-1 truncate text-xs text-foreground">
                                {b.objective}
                              </span>
                              <Badge variant="secondary" className="shrink-0 text-[10px]">
                                {TASK_STATUS_LABELS[b.status] ?? b.status}
                              </Badge>
                              <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">
                                {total > 0 ? `${b.reviewed_count ?? 0}/${total}` : `${b.point_count} 点`}
                              </span>
                            </div>
                            {total > 0 && (
                              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted">
                                <div
                                  className="h-full rounded-full bg-primary transition-all"
                                  style={{ width: `${pct}%` }}
                                />
                              </div>
                            )}
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              {/* 最近任务 */}
              <section className="rounded-2xl border border-border bg-card p-4">
                <h2 className="mb-3 text-sm font-medium text-foreground">最近任务</h2>
                {tasks.length === 0 ? (
                  <p className="py-4 text-center text-xs text-muted-foreground">
                    暂无任务 —— 从「
                    <Link
                      href={href("/test-cases/design")}
                      className="text-primary hover:underline"
                    >
                      用例设计
                    </Link>
                    」发起第一次生成。
                  </p>
                ) : (
                  <ul className="space-y-1.5">
                    {tasks.map((t) => {
                      const objective =
                        typeof t.payload?.objective === "string" && t.payload.objective
                          ? t.payload.objective
                          : TASK_KIND_LABELS[t.kind] ?? t.kind;
                      return (
                        <li key={t.id}>
                          <Link
                            href={href(TASK_LINKS[t.kind] ?? "/test-cases/design")}
                            className="flex items-center gap-2.5 rounded-xl border border-border/60 px-3 py-2 transition-colors hover:bg-muted"
                          >
                            <TaskStatusIcon status={t.status} />
                            <span className="min-w-0 flex-1 truncate text-xs text-foreground">
                              {objective}
                            </span>
                            <span className="shrink-0 text-[10px] text-muted-foreground">
                              {TASK_KIND_LABELS[t.kind] ?? t.kind}
                            </span>
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>
            </div>
          </>
        )}
      </div>
    </>
  );
}
