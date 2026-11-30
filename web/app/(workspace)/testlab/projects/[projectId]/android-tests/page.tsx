"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  Smartphone,
  Database,
  Workflow,
  BarChart3,
  Loader2,
  Settings2,
  Activity,
  Inbox,
  RefreshCw,
} from "lucide-react";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { apiClient } from "@/features/testlab/legacy/lib/api/client";
import {
  listAndroidDevices,
} from "@/features/testlab/legacy/lib/api/android-devices";
import { toast } from "sonner";

interface AndroidRunStat {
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
}

interface AndroidCategoryReport {
  total_tests: number;
  total_runs: number;
  pass_rate: number;
  avg_execution_ms: number | null;
  run_stats: AndroidRunStat[];
}

interface ReportsSummary {
  range: string;
  categories: { app?: AndroidCategoryReport; android?: AndroidCategoryReport };
}

const STATUS_CONFIG: Record<string, { label: string; className: string }> = {
  completed: { label: "已完成", className: "border-green-500 text-green-700" },
  failed: { label: "失败", className: "border-red-500 text-red-700" },
  running: { label: "运行中", className: "border-blue-500 text-blue-700" },
  pending: { label: "等待中", className: "border-gray-400 text-gray-600" },
  cancelled: { label: "已取消", className: "border-gray-400 text-gray-600" },
  error: { label: "错误", className: "border-red-500 text-red-700" },
};

function StatusBadge({ status }: { status: string }) {
  const cfg = STATUS_CONFIG[status];
  if (!cfg) return null;
  return (
    <Badge variant="outline" className={`text-xs ${cfg.className}`}>
      {cfg.label}
    </Badge>
  );
}

interface ModuleCardProps {
  title: string;
  description: string;
  icon: typeof Smartphone;
  stats: string[];
  runningCount: number;
  lastRun: AndroidRunStat | null;
  href: string;
  cta: string;
}

function ModuleCard({
  title,
  description,
  icon: Icon,
  stats,
  runningCount,
  lastRun,
  href,
  cta,
}: ModuleCardProps) {
  return (
    <div className="flex flex-col rounded-lg border bg-card">
      {/* 2026-11-08 笔记本紧凑响应式: 笔记本(lg-xl)卡片整体小一号, 2xl(≥1536 视口)起宽松 */}
      <div className="flex items-start justify-between p-3 pb-2 2xl:p-4 2xl:pb-3">
        <div className="flex items-center gap-2 2xl:gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-primary/10 2xl:h-9 2xl:w-9">
            <Icon className="h-4 w-4 text-primary 2xl:h-5 2xl:w-5" />
          </div>
          <div>
            <div className="text-sm 2xl:text-base font-medium leading-tight">{title}</div>
            <div className="mt-0.5 text-[11px] 2xl:text-xs text-muted-foreground leading-snug">{description}</div>
          </div>
        </div>
        {runningCount > 0 && (
          <Badge variant="outline" className="border-blue-500 text-blue-700 text-[11px] 2xl:text-xs">
            <Activity className="mr-1 h-3 w-3 animate-pulse" />
            {runningCount} 运行中
          </Badge>
        )}
      </div>

      <div className="flex items-center gap-3 2xl:gap-4 px-3 2xl:px-4 pb-2 2xl:pb-3 text-[13px] 2xl:text-sm text-muted-foreground">
        {stats.map((s) => (
          <span key={s}>{s}</span>
        ))}
      </div>

      <div className="border-t px-3 2xl:px-4 py-2 2xl:py-3">
        {lastRun ? (
          <div className="space-y-1.5 2xl:space-y-2">
            <div className="flex items-center gap-1.5 2xl:gap-2">
              <span className="truncate text-[13px] 2xl:text-sm font-medium">{lastRun.name}</span>
              {lastRun.status ? <StatusBadge status={lastRun.status} /> : null}
              <span className="font-mono text-[11px] 2xl:text-xs text-muted-foreground">
                {lastRun.identifier}
              </span>
            </div>
            <div className="grid grid-cols-3 gap-1.5 2xl:gap-2 text-center">
              <div>
                <div className="text-base 2xl:text-lg font-semibold">{lastRun.total}</div>
                <div className="text-[11px] 2xl:text-xs text-muted-foreground">用例总数</div>
              </div>
              <div>
                <div className="text-base 2xl:text-lg font-semibold text-green-700">{lastRun.passed}</div>
                <div className="text-[11px] 2xl:text-xs text-muted-foreground">通过</div>
              </div>
              <div>
                <div className="text-base 2xl:text-lg font-semibold text-red-700">{lastRun.failed}</div>
                <div className="text-[11px] 2xl:text-xs text-muted-foreground">失败</div>
              </div>
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-center py-2 2xl:py-3 text-muted-foreground">
            <Inbox className="mb-1 2xl:mb-1.5 h-5 w-5 2xl:h-6 2xl:w-6" />
            <span className="text-[11px] 2xl:text-xs">暂无运行记录</span>
          </div>
        )}
      </div>

      <div className="mt-auto flex justify-end gap-2 border-t p-2 2xl:p-3">
        <Button variant="outline" size="sm" asChild>
          <Link href={href}>
            <Settings2 className="mr-1 2xl:mr-1.5 h-3 w-3 2xl:h-3.5 2xl:w-3.5" />
            {cta}
          </Link>
        </Button>
      </div>
    </div>
  );
}

export default function AndroidTestsPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const [report, setReport] = React.useState<AndroidCategoryReport | null>(null);
  const [deviceCount, setDeviceCount] = React.useState(0);
  const [deviceOnline, setDeviceOnline] = React.useState(0);
  const [loading, setLoading] = React.useState(true);

  const load = React.useCallback(async () => {
    try {
      const data = await apiClient.get<ReportsSummary>(
        `/projects/${projectId}/reports/summary`,
        { params: { range: "all" } }
      );
      const payload = data.categories?.app ?? data.categories?.android ?? null;
      setReport(payload);
    } catch (e) {
      toast.error("加载 APP 测试看板失败: " + (e as Error).message);
    }
  }, [projectId]);

  const loadDevices = React.useCallback(async () => {
    try {
      const payload = await listAndroidDevices();
      setDeviceCount(payload.devices.length);
      setDeviceOnline(payload.devices.filter((d) => d.state === "device").length);
    } catch {
      /* 静默:设备列表主要用于卡片数字,失败不影响首屏 */
    }
  }, []);

  React.useEffect(() => {
    setLoading(true);
    Promise.all([load(), loadDevices()]).finally(() => setLoading(false));
    const timer = window.setInterval(loadDevices, 5000);
    return () => window.clearInterval(timer);
  }, [load, loadDevices]);

  const runningCount = (report?.run_stats ?? []).filter(
    (r) => r.status === "running" || r.status === "pending"
  ).length;
  React.useEffect(() => {
    if (runningCount === 0) return;
    const timer = window.setInterval(load, 3000);
    return () => window.clearInterval(timer);
  }, [runningCount, load]);

  if (loading && !report) {
    return (
      <div className="flex items-center justify-center py-24">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  const lastRun = report?.run_stats?.[0] ?? null;

  return (
    <div className="space-y-3 2xl:space-y-4">
      <div className="flex items-start justify-between">
        <div>
          <h2 className="text-base 2xl:text-lg font-semibold">Android 测试</h2>
          <p className="text-[13px] 2xl:text-sm text-muted-foreground">
            Appium + Midscene 双驱动 · ADB 设备接入 · AI 生成场景与报告
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            void load();
            void loadDevices();
          }}
        >
          <RefreshCw className="mr-1 2xl:mr-1.5 h-3 w-3 2xl:h-3.5 2xl:w-3.5" />
          刷新
        </Button>
      </div>

      <div className="testlab-card-grid">
        <ModuleCard
          title="设备列表"
          description="ADB 实时扫描、设备状态、序列号管理"
          icon={Smartphone}
          stats={[`${deviceCount} 台设备`, `${deviceOnline} 台在线`]}
          runningCount={0}
          lastRun={null}
          href={`/testlab/projects/${projectId}/android-tests/devices`}
          cta="查看设备"
        />
        <ModuleCard
          title="测试集"
          description="Android 模块数据集(JSON / 表格 / 文档)"
          icon={Database}
          stats={["数据集管理", "上传 Excel / JSON / 文本"]}
          runningCount={0}
          lastRun={null}
          href={`/testlab/projects/${projectId}/android-tests/library`}
          cta="进入测试集"
        />
        <ModuleCard
          title="场景设计"
          description="Appium 主驱动,Midscene 视觉兜底"
          icon={Workflow}
          stats={[
            `${report?.total_tests ?? 0} 个场景`,
            `${report?.total_runs ?? 0} 次运行`,
          ]}
          runningCount={runningCount}
          lastRun={lastRun}
          href={`/testlab/projects/${projectId}/android-tests/scenarios`}
          cta="进入场景设计"
        />
        <ModuleCard
          title="测试报告"
          description="历史运行通过率、失败明细与回放"
          icon={BarChart3}
          stats={[
            `${report?.total_runs ?? 0} 次运行`,
            `通过率 ${report?.pass_rate ?? 0}%`,
          ]}
          runningCount={0}
          lastRun={lastRun}
          href={`/testlab/projects/${projectId}/android-tests/reports`}
          cta="查看报告"
        />
      </div>

      <div className="grid gap-2.5 2xl:gap-3 lg:grid-cols-2">
        <div className="rounded-lg border bg-card p-3 2xl:p-4">
          <div className="mb-1.5 2xl:mb-2 text-[13px] 2xl:text-sm font-medium">驱动链说明</div>
          <ul className="space-y-1 2xl:space-y-1.5 text-[11px] 2xl:text-xs leading-relaxed text-muted-foreground">
            <li>· 场景默认走 <strong>Appium + UiAutomator2</strong>,通过 appium-mcp 调起会话</li>
            <li>· 同一元素连续 3 次定位失败自动降级到 <strong>Midscene 视觉驱动</strong>完成当前步骤</li>
            <li>· 此降级模式同样可复用在 Web 测试(Playwright 定位失败 → 视觉模型)</li>
          </ul>
        </div>
        <div className="rounded-lg border bg-card p-3 2xl:p-4">
          <div className="mb-1.5 2xl:mb-2 text-[13px] 2xl:text-sm font-medium">接入要点</div>
          <ul className="space-y-1 2xl:space-y-1.5 text-[11px] 2xl:text-xs leading-relaxed text-muted-foreground">
            <li>· 设备列表通过 <code>adb devices -l</code> 实时拉取,5 秒轮询</li>
            <li>· 场景执行时需启用 appium-mcp 并启动本地 Appium Server(:4723)</li>
            <li>· Midscene 走模型调用,确保 <code>OPENAI_API_KEY</code> 已配置</li>
          </ul>
        </div>
      </div>
    </div>
  );
}
