"use client";

import * as React from "react";
import {
  CheckCircle2,
  Clock,
  ExternalLink,
  Loader2,
  XCircle,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Progress } from "@/features/testlab/legacy/components/ui/progress";
import {
  getPerfRun,
  type PerfRun,
  type PerfMetrics,
  type PerfSweepTierResult,
  type PerfOperationScenario,
} from "@/features/testlab/legacy/lib/api/perf-tests";

function fmt(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined) return "-";
  return String(Number(v.toFixed(digits)));
}

function fmtElapsed(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "-";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return rs ? `${m}m ${rs}s` : `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? `${h}h ${rm}m` : `${h}h`;
}

function fmtSec(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `约 ${s}s`;
  const m = Math.floor(s / 60);
  return `约 ${m}m ${s % 60}s`;
}

const RUN_STATUS_LABEL: Record<string, string> = {
  pending: "等待中",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  error: "错误",
};

function MetricCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border bg-muted/30 px-3 py-2">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-sm font-semibold">{value}</div>
    </div>
  );
}

function MetricsGrid({ metrics, category }: { metrics: PerfMetrics; category: string }) {
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-6">
      <MetricCell label="总请求" value={fmt(metrics.total_requests, 0)} />
      <MetricCell label="成功" value={fmt(metrics.success, 0)} />
      <MetricCell label="失败" value={fmt(metrics.failed, 0)} />
      <MetricCell label="错误率 (%)" value={fmt(metrics.error_rate, 2)} />
      <MetricCell label="吞吐 (req/s)" value={fmt(metrics.rps, 2)} />
      <MetricCell label="平均时延 (ms)" value={fmt(metrics.avg_ms, 1)} />
      <MetricCell label="P50 (ms)" value={fmt(metrics.p50_ms, 1)} />
      <MetricCell label="P95 (ms)" value={fmt(metrics.p95_ms, 1)} />
      <MetricCell label="P99 (ms)" value={fmt(metrics.p99_ms, 1)} />
      <MetricCell label="最小 (ms)" value={fmt(metrics.min_ms, 1)} />
      <MetricCell label="最大 (ms)" value={fmt(metrics.max_ms, 1)} />
      {metrics.sampled ? (
        <MetricCell label="采样" value="水库采样中" />
      ) : null}
      {category === "llm" && (
        <>
          <MetricCell label="平均 TTFT (ms)" value={fmt(metrics.ttft_avg_ms, 1)} />
          <MetricCell label="P95 TTFT (ms)" value={fmt(metrics.ttft_p95_ms, 1)} />
          <MetricCell
            label="生成速率 (tok/s)"
            value={fmt(metrics.tokens_per_sec_avg, 2)}
          />
          <MetricCell
            label="生成 tokens"
            value={fmt(metrics.completion_tokens_total, 0)}
          />
          {metrics.engine === "evalscope" && (
            <>
              <MetricCell label="平均 TPOT (ms)" value={fmt(metrics.tpot_avg_ms, 1)} />
              <MetricCell label="平均 ITL (ms)" value={fmt(metrics.itl_avg_ms, 1)} />
              <MetricCell
                label="总吞吐 (tok/s)"
                value={fmt(metrics.total_throughput_tok_s, 2)}
              />
              <MetricCell
                label="KV 缓存命中 (%)"
                value={fmt(metrics.kv_cache_hit_rate_pct, 2)}
              />
            </>
          )}
        </>
      )}
    </div>
  );
}

interface TierPlan {
  /** 规划的档位(并发数列表);非扫荡场景视为单档 */
  tiers: number[];
  done: PerfSweepTierResult[];
  current: number | null;
}

function buildTierPlan(run: PerfRun): TierPlan {
  const cfg = (run.config ?? {}) as {
    sweep?: { tiers?: number[] };
    concurrency?: number | number[];
  };
  const m: PerfMetrics = run.metrics ?? ({} as PerfMetrics);
  const done = m.sweep_tiers ?? [];
  const planned =
    (Array.isArray(cfg.sweep?.tiers) && cfg.sweep!.tiers!.length > 0
      ? cfg.sweep!.tiers!
      : Array.isArray(cfg.concurrency)
        ? (cfg.concurrency as number[])
        : null) ??
    (m.tiers_planned && m.tiers_planned > 0
      ? done.map((t) => t.concurrency).concat(
          m.current_tier ? [m.current_tier] : [],
        )
      : typeof cfg.concurrency === "number"
        ? [cfg.concurrency as number]
        : []);
  return { tiers: planned, done, current: m.current_tier ?? null };
}

function TierProgressSection({ run }: { run: PerfRun }) {
  const plan = buildTierPlan(run);
  if (plan.tiers.length === 0) return null;

  const cfg = run.config as { duration_seconds?: number; cooldown_seconds?: number };
  const perTierSec = typeof cfg.duration_seconds === "number" ? cfg.duration_seconds : 0;
  const cooldown = typeof cfg.cooldown_seconds === "number" ? cfg.cooldown_seconds : 0;

  const doneConc = new Set(plan.done.map((t) => t.concurrency));
  const finishedCount = plan.tiers.filter((t) => doneConc.has(t)).length;
  const isRunning = run.status === "running";
  const remainingAfterCurrent = plan.tiers.length - finishedCount - (plan.current ? 1 : 0);
  // 预估剩余:当前档按剩余一半估,之后每档 时长+冷却
  const etaSec = isRunning
    ? (plan.current ? perTierSec / 2 : 0) +
      Math.max(0, remainingAfterCurrent) * (perTierSec + cooldown) -
      cooldown // 首档前无冷却
    : 0;

  const pct = plan.tiers.length ? (finishedCount / plan.tiers.length) * 100 : 0;

  return (
    <div className="rounded-md border p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm font-medium">
          脚本执行进度
          <span className="ml-2 font-normal text-muted-foreground">
            {finishedCount}/{plan.tiers.length} 条
            {plan.current ? `,正在执行并发 ${plan.current}` : ""}
          </span>
        </div>
        {isRunning && etaSec > 0 && (
          <Badge variant="outline" className="text-xs">
            预计剩余 {fmtSec(etaSec)}
          </Badge>
        )}
      </div>
      <Progress value={pct} className="h-1.5" />
      <div className="mt-3 space-y-1.5">
        {plan.tiers.map((tier, i) => {
          const result = plan.done.find((t) => t.concurrency === tier);
          const isCurrent = isRunning && plan.current === tier;
          return (
            <div
              key={`${tier}-${i}`}
              className={`flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm ${
                isCurrent
                  ? "border border-blue-200 bg-blue-50/60"
                  : result
                    ? "bg-muted/40"
                    : ""
              }`}
            >
              {result?.status === "completed" ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-green-600" />
              ) : result && ["error", "failed"].includes(result.status) ? (
                <XCircle className="h-4 w-4 shrink-0 text-red-600" />
              ) : isCurrent ? (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-blue-600" />
              ) : (
                <Clock className="h-4 w-4 shrink-0 text-muted-foreground/50" />
              )}
              <span className="font-medium">
                第 {i + 1} 条脚本 · 并发 {tier}
              </span>
              <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                {result?.status === "completed"
                  ? [
                      result.metrics?.rps != null
                        ? `${fmt(result.metrics.rps, 1)} req/s`
                        : null,
                      result.metrics?.p95_ms != null
                        ? `p95 ${fmt(result.metrics.p95_ms, 0)}ms`
                        : null,
                      result.metrics?.error_rate != null
                        ? `错误率 ${fmt(result.metrics.error_rate, 2)}%`
                        : null,
                    ]
                      .filter(Boolean)
                      .join(" · ") || "已完成"
                  : result && ["error", "failed"].includes(result.status)
                    ? [
                        result.error_message ?? result.error ?? "执行失败",
                        ...(result.failure_reasons ?? []),
                        ...(result.metrics?.aborted_by_thresholds ?? []),
                      ].filter(Boolean).join("；")
                    : isCurrent
                      ? "执行中…"
                      : "待执行"}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function OperationScenarioSection({ scenario }: { scenario: PerfOperationScenario }) {
  const [expanded, setExpanded] = React.useState(false);
  const m = scenario.metrics;
  const reasons = [
    ...(scenario.failure_reasons ?? []),
    ...(m?.aborted_by_thresholds ?? []),
  ];
  return (
    <section className="rounded-md border" aria-label={`场景 ${scenario.name ?? scenario.scenario_name ?? scenario.scenario_identifier}`}>
      <button type="button" className="flex w-full flex-wrap items-center gap-2 p-3 text-left" onClick={() => setExpanded((value) => !value)}>
        <span className="font-medium">{scenario.name ?? scenario.scenario_name ?? scenario.scenario_identifier}</span>
        <Badge variant="outline" className="text-xs">{scenario.category}</Badge>
        <Badge variant="outline" className="text-xs">{RUN_STATUS_LABEL[scenario.status] ?? scenario.status}</Badge>
        <span className="ml-auto text-xs text-muted-foreground">{expanded ? "收拢明细" : "展开指标与档位"}</span>
      </button>
      <div className="flex flex-wrap gap-x-4 gap-y-1 border-t px-3 py-2 text-xs text-muted-foreground">
        <span>{fmt(m?.total_requests, 0)} 请求</span>
        <span>{fmt(m?.success, 0)} 成功 / {fmt(m?.failed, 0)} 失败</span>
        <span>RPS {fmt(m?.rps, 2)}</span>
        <span>P95 {fmt(m?.p95_ms, 1)}ms</span>
        <span>TTFT P95 {fmt(m?.ttft_p95_ms, 1)}ms</span>
      </div>
      {scenario.error_message && <p className="border-t px-3 py-2 text-xs text-red-600">{scenario.error_message}</p>}
      {expanded && (
        <div className="space-y-3 border-t p-3">
          {m && <MetricsGrid metrics={m} category={scenario.category} />}
          {reasons.length > 0 && (
            <ul className="list-disc pl-5 text-xs text-red-600">
              {reasons.map((reason, index) => <li key={`${reason}-${index}`}>{reason}</li>)}
            </ul>
          )}
          {scenario.thresholds && Object.keys(scenario.thresholds).length > 0 && (
            <div>
              <div className="mb-1 text-xs font-medium">场景阈值</div>
              <pre className="overflow-auto rounded bg-muted p-2 text-xs">{JSON.stringify(scenario.thresholds, null, 2)}</pre>
            </div>
          )}
          {(scenario.sweep_tiers ?? []).length > 0 ? (
            <div className="space-y-2">
              <div className="text-xs font-medium">Sweep 档位（保留每档独立指标）</div>
              {scenario.sweep_tiers?.map((tier, index) => (
                <div key={`${tier.concurrency}-${index}`} className="rounded border p-2 text-xs">
                  <div className="flex justify-between gap-2"><span>并发 {tier.concurrency}</span><span>{RUN_STATUS_LABEL[tier.status] ?? tier.status}</span></div>
                  {tier.metrics && <div className="mt-1 text-muted-foreground">RPS {fmt(tier.metrics.rps, 2)} · P95 {fmt(tier.metrics.p95_ms, 1)}ms · TTFT P95 {fmt(tier.metrics.ttft_p95_ms, 1)}ms · {fmt(tier.metrics.success, 0)} 成功 / {fmt(tier.metrics.failed, 0)} 失败</div>}
                  {(tier.error_message ?? tier.error) && <p className="mt-1 text-red-600">{tier.error_message ?? tier.error}</p>}
                  {(tier.failure_reasons ?? []).map((reason, i) => <p key={i} className="mt-1 text-red-600">{reason}</p>)}
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">本场景为单档执行；具体并发见脱敏配置。</p>
          )}
          {scenario.config && Object.keys(scenario.config).length > 0 && (
            <details><summary className="cursor-pointer text-xs text-muted-foreground">查看场景脱敏配置</summary><pre className="mt-1 max-h-40 overflow-auto rounded bg-muted p-2 text-xs">{JSON.stringify(scenario.config, null, 2)}</pre></details>
          )}
        </div>
      )}
    </section>
  );
}

export function RunDetailDialog({
  projectId,
  runId,
  open,
  onOpenChange,
  onRefresh,
}: {
  projectId: string;
  runId: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRefresh?: () => void;
}) {
  const [run, setRun] = React.useState<PerfRun | null>(null);
  const refreshRef = React.useRef(onRefresh);
  React.useEffect(() => {
    refreshRef.current = onRefresh;
  }, [onRefresh]);

  React.useEffect(() => {
    if (!open || !runId) {
      setRun(null);
      return;
    }
    let cancelled = false;
    const statusRef = { current: "running" };
    const load = async () => {
      try {
        const data = await getPerfRun(projectId, runId);
        statusRef.current = data.status;
        if (!cancelled) setRun(data);
        if (data.status !== "running" && data.status !== "pending" && !cancelled) {
          refreshRef.current?.();
        }
      } catch {
        /* 列表已提示 */
      }
    };
    load();
    // 仅运行中轮询;结束后不再刷(原无条件 2s 轮询叠加历史会话曾触发 8002 限流)
    const timer = window.setInterval(() => {
      if (!["running", "pending"].includes(statusRef.current)) return;
      load();
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, runId, projectId]);

  const metrics = run?.live?.progress ?? run?.metrics ?? null;
  const errorsByType = metrics?.errors_by_type ?? {};

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[90vh] w-[92vw] max-w-5xl flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2">
            {run ? (
              <>
                <span>{run.name}</span>
                <span className="font-mono text-sm text-muted-foreground">
                  {run.identifier}
                </span>
                <Badge variant="outline" className="text-xs">
                  {run.category_label}
                </Badge>
              </>
            ) : (
              "运行详情"
            )}
          </DialogTitle>
          <DialogDescription className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span>状态:{run ? (RUN_STATUS_LABEL[run.status] ?? run.status) : "-"}</span>
            {run?.status === "running" && (
              <>
                <span>已运行 {fmtElapsed(run.live?.elapsed_ms)}</span>
                <span>在途请求 {run.live?.in_flight ?? 0}</span>
                {run.live?.engine && <span>引擎 {run.live.engine}</span>}
              </>
            )}
            {run?.started_at && (
              <span>
                发起于 {new Date(run.started_at).toLocaleString("zh-CN", { hour12: false })}
              </span>
            )}
          </DialogDescription>
        </DialogHeader>

        {!run ? (
          <div className="flex items-center justify-center py-10">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <div className="space-y-4 overflow-y-auto pr-1">
            {run.scope === "operation" ? (
              <section className="space-y-3">
                <div className="rounded-md bg-muted/40 p-3 text-sm">
                  本次选择 {run.scenario_count ?? run.scenarios?.length ?? 0} 个场景，对应这一份父运行汇总报告；
                  速率、时延与阈值结论仅在各自场景或档位内解释。
                </div>
                {(run.scenarios ?? []).map((scenario, index) => (
                  <OperationScenarioSection key={`${scenario.scenario_id}-${index}`} scenario={scenario} />
                ))}
                {run.status === "running" && (run.scenarios ?? []).length === 0 && (
                  <p className="text-sm text-muted-foreground">父运行已启动，正在等待第一个原子场景结果。</p>
                )}
              </section>
            ) : (
              <TierProgressSection run={run} />
            )}

            {metrics && metrics.total_requests !== undefined && (
              <MetricsGrid metrics={metrics} category={run.category} />
            )}

            {run.status === "running" &&
              (run.live?.engine === "evalscope" || run.live?.engine === "locust") && (
                <div>
                  <div className="mb-1.5 text-sm font-medium">
                    {run.live.engine === "evalscope" ? "EvalScope 输出" : "Locust 输出"}
                  </div>
                  <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs">
                    {(run.live.progress?.tail ?? []).join("\n") || "等待压测脚本输出…"}
                  </pre>
                </div>
              )}

            {Object.keys(errorsByType).length > 0 && (
              <div>
                <div className="mb-1.5 text-sm font-medium">错误分布</div>
                <div className="flex flex-wrap gap-1.5">
                  {Object.entries(errorsByType).map(([type, count]) => (
                    <Badge key={type} variant="outline" className="text-xs">
                      {type}: {count}
                    </Badge>
                  ))}
                </div>
              </div>
            )}

            {run.failure_reasons && run.failure_reasons.length > 0 && (
              <div>
                <div className="mb-1.5 text-sm font-medium text-red-600">
                  阈值未达标
                </div>
                <ul className="list-disc space-y-1 pl-5 text-sm text-red-600">
                  {run.failure_reasons.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              </div>
            )}

            {run.error_message && (
              <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm break-all text-red-700">
                {run.error_message}
              </div>
            )}

            <div>
              <div className="mb-1.5 text-sm font-medium">执行配置</div>
              <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs">
                {JSON.stringify(run.config, null, 2)}
              </pre>
            </div>

            {run.has_report && (
              <a
                href={`/api/v2/projects/${projectId}/perf-runs/${run.id}/report`}
                target="_blank"
                rel="noopener noreferrer"
                className="flex items-center justify-center gap-1.5 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 hover:bg-blue-100"
              >
                <ExternalLink className="h-4 w-4" />
                查看完整性能报告(新标签页)
              </a>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
