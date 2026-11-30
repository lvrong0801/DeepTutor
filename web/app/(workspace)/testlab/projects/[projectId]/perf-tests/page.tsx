"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  Brain,
  Server,
  Loader2,
  Settings2,
  Activity,
  Inbox,
} from "lucide-react";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  getPerfOverview,
  type PerfCategory,
  type PerfOverview,
  type PerfOverviewModule,
} from "@/features/testlab/legacy/lib/api/perf-tests";
import { toast } from "sonner";

const CATEGORY_META: Record<
  PerfCategory,
  { icon: typeof Brain; description: string }
> = {
  llm: {
    icon: Brain,
    description: "大模型推理:TTFT、生成速率与并发承载",
  },
  agent: {
    icon: Brain,
    description: "历史智能体数据仅保留",
  },  business: {
    icon: Server,
    description: "常规业务接口的 TPS、时延与错误率",
  },
};

const CATEGORY_ORDER: PerfCategory[] = ["llm", "business"];

const STATUS_CONFIG: Record<string, { label: string; className: string }> = {
  completed: { label: "已完成", className: "border-green-500 text-green-700" },
  failed: { label: "失败", className: "border-red-500 text-red-700" },
  running: { label: "运行中", className: "border-blue-500 text-blue-700" },
  pending: { label: "等待中", className: "border-gray-400 text-gray-600" },
  cancelled: { label: "已取消", className: "border-gray-400 text-gray-600" },
  error: { label: "错误", className: "border-red-500 text-red-700" },
};

function fmt(v: number | null | undefined, digits = 1, suffix = ""): string {
  if (v === null || v === undefined) return "-";
  return `${v.toFixed(digits)}${suffix}`;
}

function StatusBadge({ status }: { status: string }) {
  const cfg = STATUS_CONFIG[status];
  if (!cfg) return null;
  return (
    <Badge variant="outline" className={`text-xs ${cfg.className}`}>
      {cfg.label}
    </Badge>
  );
}

function LastRunMetrics({
  category,
  run,
}: {
  category: PerfCategory;
  run: NonNullable<PerfOverviewModule["last_run"]>;
}) {
  // 2026-11-08 笔记本紧凑响应式: 数字大字在 lg-xl 降一档, 2xl 起大号
  const NUM = "text-base 2xl:text-lg font-semibold";
  const LBL = "text-[11px] 2xl:text-xs text-muted-foreground";
  if (category === "llm") {
    return (
      <div className="grid grid-cols-3 gap-1.5 2xl:gap-2 text-center">
        <div>
          <div className={NUM}>{fmt(run.ttft_avg_ms, 0)}</div>
          <div className={LBL}>平均 TTFT (ms)</div>
        </div>
        <div>
          <div className={NUM}>{fmt(run.tokens_per_sec_avg, 1)}</div>
          <div className={LBL}>生成速率 (tok/s)</div>
        </div>
        <div>
          <div className={NUM}>{fmt(run.error_rate, 1, "%")}</div>
          <div className={LBL}>错误率</div>
        </div>
      </div>
    );
  }
  return (
    <div className="grid grid-cols-3 gap-1.5 2xl:gap-2 text-center">
      <div>
        <div className={NUM}>{fmt(run.rps, 1)}</div>
        <div className={LBL}>吞吐 (req/s)</div>
      </div>
      <div>
        <div className={NUM}>{fmt(run.p95_ms, 0)}</div>
        <div className={LBL}>P95 时延 (ms)</div>
      </div>
      <div>
        <div className={NUM}>{fmt(run.error_rate, 1, "%")}</div>
        <div className={LBL}>错误率</div>
      </div>
    </div>
  );
}

function ModuleCard({
  projectId,
  category,
  data,
}: {
  projectId: string;
  category: PerfCategory;
  data: PerfOverviewModule;
}) {
  const meta = CATEGORY_META[category];
  const Icon = meta.icon;
  return (
    <div className="flex flex-col rounded-lg border bg-card">
      {/* 2026-11-08 笔记本紧凑响应式: 笔记本(lg-xl)卡片整体小一号, 2xl(≥1536 视口)起宽松 */}
      <div className="flex items-start justify-between p-3 pb-2 2xl:p-4 2xl:pb-3">
        <div className="flex items-center gap-2 2xl:gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-primary/10 2xl:h-9 2xl:w-9">
            <Icon className="h-4 w-4 text-primary 2xl:h-5 2xl:w-5" />
          </div>
          <div>
            <div className="text-sm 2xl:text-base font-medium leading-tight">{data.label}</div>
            <div className="mt-0.5 text-[11px] 2xl:text-xs text-muted-foreground leading-snug">{meta.description}</div>
          </div>
        </div>
        {data.running_count > 0 && (
          <Badge variant="outline" className="border-blue-500 text-blue-700 text-[11px] 2xl:text-xs">
            <Activity className="mr-1 h-3 w-3 animate-pulse" />
            {data.running_count} 运行中
          </Badge>
        )}
      </div>

      <div className="flex items-center gap-3 2xl:gap-4 px-3 2xl:px-4 pb-2 2xl:pb-3 text-[13px] 2xl:text-sm text-muted-foreground">
        <span>{data.scenario_count} 个场景</span>
        <span>{data.total_runs} 次运行</span>
      </div>

      <div className="border-t px-3 2xl:px-4 py-2 2xl:py-3">
        {data.last_run ? (
          <div className="space-y-1.5 2xl:space-y-2">
            <div className="flex items-center gap-1.5 2xl:gap-2">
              <span className="truncate text-[13px] 2xl:text-sm font-medium">{data.last_run.name}</span>
              <StatusBadge status={data.last_run.status} />
              <span className="font-mono text-[11px] 2xl:text-xs text-muted-foreground">
                {data.last_run.identifier}
              </span>
            </div>
            <LastRunMetrics category={category} run={data.last_run} />
          </div>
        ) : (
          <div className="flex flex-col items-center py-2 2xl:py-3 text-muted-foreground">
            <Inbox className="mb-1 2xl:mb-1.5 h-5 w-5 2xl:h-6 2xl:w-6" />
            <span className="text-[11px] 2xl:text-xs">暂无已完成运行</span>
          </div>
        )}
      </div>

      <div className="mt-auto flex justify-end gap-2 border-t p-2 2xl:p-3">
        <Button variant="outline" size="sm" asChild>
          <Link href={`/testlab/projects/${projectId}/perf-tests/${category}/scenarios`}>
            <Settings2 className="mr-1 2xl:mr-1.5 h-3 w-3 2xl:h-3.5 2xl:w-3.5" />
            管理场景
          </Link>
        </Button>
      </div>
    </div>
  );
}

export default function PerfTestsPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const [overview, setOverview] = React.useState<PerfOverview | null>(null);
  const [loading, setLoading] = React.useState(true);

  const load = React.useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      try {
        const data = await getPerfOverview(projectId);
        setOverview(data);
      } catch (e) {
        if (!silent) toast.error("加载性能测试看板失败: " + (e as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [projectId]
  );

  React.useEffect(() => {
    load();
  }, [load]);

  // 有压测在跑时轮询看板
  const hasRunning = Object.values(overview?.modules ?? {}).some(
    (m) => (m?.running_count ?? 0) > 0
  );
  React.useEffect(() => {
    if (!hasRunning) return;
    const timer = window.setInterval(() => load(true), 3000);
    return () => window.clearInterval(timer);
  }, [hasRunning, load]);

  if (loading && !overview) {
    return (
      <div className="flex items-center justify-center py-24">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  return (
    <div className="space-y-3 2xl:space-y-4">
      <div>
        <h2 className="text-base 2xl:text-lg font-semibold">性能测试</h2>
        <p className="text-[13px] 2xl:text-sm text-muted-foreground">
          大模型与常规业务的压测看板
        </p>
      </div>
      <div className="grid gap-3 2xl:gap-4 lg:grid-cols-3">
        {CATEGORY_ORDER.map((cat) =>
          overview?.modules?.[cat] ? (
            <ModuleCard
              key={cat}
              projectId={projectId}
              category={cat}
              data={overview.modules[cat]}
            />
          ) : null
        )}
      </div>
    </div>
  );
}
