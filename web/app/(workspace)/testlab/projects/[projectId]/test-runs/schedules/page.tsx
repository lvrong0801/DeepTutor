"use client";

import * as React from "react";
import { useParams, useRouter } from "next/navigation";
import { toast } from "sonner";
import {
  CalendarClock,
  Plus,
  Loader2,
  Trash2,
  Play,
  Pause,
  History,
  Database,
  Globe,
  Gauge,
  Smartphone,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Folder,
  ArrowLeft,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  scheduledTaskApi,
  type ScheduledTask,
  type ScheduledTaskRun,
  type TargetOption,
  type TargetFolder,
} from "@/features/testlab/legacy/lib/api/scheduled-tasks";
import { Assistant } from "@langchain/langgraph-sdk";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { MessageSquare } from "lucide-react";

const MODULE_META: Record<string, { label: string; icon: React.ElementType; color: string }> = {
  api: { label: "API 测试", icon: Database, color: "text-blue-500" },
  web: { label: "Web 测试", icon: Globe, color: "text-emerald-500" },
  perf: { label: "性能测试", icon: Gauge, color: "text-orange-500" },
  android: { label: "Android 测试", icon: Smartphone, color: "text-violet-500" },
};

const TARGET_TYPE_LABEL: Record<string, string> = {
  api_scenarios: "API 场景(用例)",
  test_scenarios: "编排场景(TS)",
  sub_functions: "Web 子功能",
  scenarios: "性能 / Android 测试场景",
};

const STATUS_LABEL: Record<ScheduledTaskRun["status"], { text: string; cls: string }> = {
  passed: { text: "通过", cls: "text-green-600" },
  failed: { text: "失败", cls: "text-red-600" },
  error: { text: "错误", cls: "text-amber-600" },
  running: { text: "运行中", cls: "text-blue-600" },
};

function triggerText(t: ScheduledTask): string {
  const cfg = t.trigger_config || {};
  if (t.trigger_type === "cron") return `cron: ${cfg.cron}`;
  if (t.trigger_type === "once") return `一次: ${cfg.run_at}`;
  if (cfg.minutes) return `每 ${cfg.minutes} 分钟`;
  if (cfg.hours) return `每 ${cfg.hours} 小时`;
  if (cfg.days) return `每 ${cfg.days} 天`;
  return "-";
}

export default function TestRunSchedulesPage() {
  const params = useParams();
  const router = useRouter();
  const projectId = params.projectId as string;
  const { openChat } = useAIChatPanel();
  const buildAssistant = React.useCallback((scheduleId?: string): Assistant => ({
    assistant_id: "scheduler_agent",
    graph_id: "scheduler_agent",
    config: {
      configurable: {
        project_identifier: projectId,
        folder_id: "",
        ...(scheduleId ? { schedule_id: scheduleId } : {}),
      },
    },
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    metadata: {},
    version: 1,
    name: "定时测试任务助手",
    context: {},
  }), [projectId]);

  const [tasks, setTasks] = React.useState<ScheduledTask[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [moduleFilter, setModuleFilter] = React.useState<string>("all");

  const [createOpen, setCreateOpen] = React.useState(false);
  const [submitting, setSubmitting] = React.useState(false);
  const [delTarget, setDelTarget] = React.useState<ScheduledTask | null>(null);
  const [historyTask, setHistoryTask] = React.useState<ScheduledTask | null>(null);

  const load = React.useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await scheduledTaskApi.list(projectId);
      setTasks(res.items || []);
    } catch (e) {
      toast.error("加载定时任务失败: " + (e as Error).message);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [projectId]);

  React.useEffect(() => {
    load();
  }, [load]);

  const shown = tasks.filter((t) => moduleFilter === "all" || t.module === moduleFilter);

  const handleToggle = async (t: ScheduledTask) => {
    try {
      const updated = await scheduledTaskApi.toggle(projectId, t.id);
      toast.success(updated.status === "paused" ? `「${t.name}」已暂停` : `「${t.name}」已恢复`);
      await load(true);
    } catch (e) {
      toast.error((e as Error).message);
    }
  };

  const handleRunNow = async (t: ScheduledTask) => {
    try {
      const r = await scheduledTaskApi.runNow(projectId, t.id);
      toast.success(`已触发第 ${r.round_no} 轮,执行中…`);
      setTimeout(() => load(true), 3000);
    } catch (e) {
      toast.error((e as Error).message);
    }
  };

  const handleDelete = async () => {
    if (!delTarget) return;
    try {
      await scheduledTaskApi.remove(projectId, delTarget.id);
      toast.success(`「${delTarget.name}」已删除`);
      setDelTarget(null);
      await load(true);
    } catch (e) {
      toast.error((e as Error).message);
    }
  };

  return (
    <div className="space-y-4">
      {/* 返回测试运行 */}
      <div className="flex items-center gap-2">
        <Button variant="ghost" size="sm" onClick={() => router.push(`/testlab/projects/${projectId}/test-runs`)}>
          <ArrowLeft className="mr-1 h-4 w-4" />
          返回测试运行
        </Button>
      </div>

      {/* 头部 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <CalendarClock className="h-6 w-6 text-blue-500" />
          <div>
            <h1 className="text-xl font-semibold">定时任务</h1>
            <p className="text-xs text-muted-foreground">
              按 cron/间隔/一次性计划,定时执行各模块场景({tasks.length} 个任务)
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Select value={moduleFilter} onValueChange={setModuleFilter}>
            <SelectTrigger className="w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">全部模块</SelectItem>
              <SelectItem value="api">API 测试</SelectItem>
              <SelectItem value="web">Web 测试</SelectItem>
              <SelectItem value="perf">性能测试</SelectItem>
              <SelectItem value="android">Android 测试</SelectItem>
            </SelectContent>
          </Select>
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="mr-2 h-4 w-4" />
            新建定时任务
          </Button>
          <Button
            variant="outline"
            title="对话式建/查/删定时任务(scheduler_agent)"
            onClick={() => openChat("test-runs", buildAssistant(), "定时测试任务助手", () => load(true), undefined, "split")}
          >
            <MessageSquare className="mr-2 h-4 w-4" />
            AI 助手
          </Button>
        </div>
      </div>

      {/* 列表 */}
      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      ) : shown.length === 0 ? (
        <div className="rounded-lg border-2 border-dashed py-16 text-center">
          <CalendarClock className="mx-auto mb-3 h-12 w-12 text-muted-foreground/40" />
          <p className="font-medium">还没有定时任务</p>
          <p className="mt-1 text-sm text-muted-foreground">
            点击右上角「新建定时任务」,选模块 → 选场景 → 定频率 → 交付给平台自动执行
          </p>
        </div>
      ) : (
        <div className="divide-y rounded-lg border bg-card">
          {shown.map((t) => {
            const meta = MODULE_META[t.module] ?? MODULE_META.api;
            const Icon = meta.icon;
            return (
              <div key={t.id} className="flex items-center gap-4 px-4 py-3 hover:bg-muted/30">
                <Icon className={cn("h-5 w-5 shrink-0", meta.color)} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium">{t.name}</span>
                    <Badge variant="outline" className="text-xs">
                      {TARGET_TYPE_LABEL[t.target_type] ?? t.target_type}
                    </Badge>
                    <Badge
                      variant="outline"
                      className={cn(
                        "text-xs",
                        t.status === "active"
                          ? "border-green-500 text-green-700"
                          : t.status === "completed"
                            ? "border-blue-500 text-blue-700"
                            : "border-gray-400 text-gray-600",
                      )}
                    >
                      {t.status === "active" ? "运行中" : t.status === "completed" ? "已完成" : "已暂停"}
                    </Badge>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                    <span>{triggerText(t)}</span>
                    <span>·</span>
                    <span>
                      轮次 {t.rounds_done}/{t.max_rounds ?? "∞"}
                    </span>
                    {t.next_run_at && (
                      <>
                        <span>·</span>
                        <span>下次 {new Date(t.next_run_at).toLocaleString()}</span>
                      </>
                    )}
                    {t.last_status && (
                      <>
                        <span>·</span>
                        <span className={STATUS_LABEL[t.last_status as ScheduledTaskRun["status"]]?.cls}>
                          上次{STATUS_LABEL[t.last_status as ScheduledTaskRun["status"]]?.text}
                        </span>
                      </>
                    )}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0"
                    title="立即执行一轮"
                    onClick={() => handleRunNow(t)}
                  >
                    <Play className="h-3.5 w-3.5" />
                  </Button>
                  {t.module === "api" && t.target_type === "test_scenarios" && (
                    <Button
                      variant="ghost" size="sm" className="h-7 px-2 text-xs"
                      title="经 Scheduler Agent 执行本任务一轮"
                      disabled={t.status !== "active"}
                      onClick={() => openChat(
                        "test-runs", buildAssistant(t.id), "定时测试任务助手", () => load(true),
                        `请立即执行已选择的定时任务 ${t.id} 一轮。不要替换任务或目标；已触发后请查询第 ${t.rounds_done + 1} 轮的 ScheduledTaskRun 最终状态与 summary，已触发不等于已通过。`, "split",
                      )}
                    >
                      AI 执行
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0"
                    title={t.status === "paused" ? "恢复" : "暂停"}
                    disabled={t.status === "completed"}
                    onClick={() => handleToggle(t)}
                  >
                    <Pause className="h-3.5 w-3.5" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0"
                    title="执行历史"
                    onClick={() => setHistoryTask(t)}
                  >
                    <History className="h-3.5 w-3.5" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0 text-red-600 hover:text-red-700"
                    title="删除"
                    onClick={() => setDelTarget(t)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <CreateTaskDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        projectId={projectId}
        submitting={submitting}
        setSubmitting={setSubmitting}
        onCreated={async () => {
          setCreateOpen(false);
          await load(true);
        }}
      />

      <HistoryDialog task={historyTask} projectId={projectId} onClose={() => setHistoryTask(null)} />

      {/* 删除确认 */}
      <ConfirmDeleteDialog
        open={!!delTarget}
        onOpenChange={(o) => !o && setDelTarget(null)}
        title="删除定时任务"
        description={delTarget ? `将删除任务「${delTarget.name}」及其全部执行历史,此操作不可撤销。` : undefined}
        targetLabel={delTarget?.name}
        cascadeNote="该任务的全部执行历史将一并删除。"
        confirmLabel="确认删除"
        cancelLabel="取消"
        onConfirm={handleDelete}
      />
    </div>
  );
}

// ============================================================ 创建向导

interface CreateDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  submitting: boolean;
  setSubmitting: (v: boolean) => void;
  onCreated: () => Promise<void>;
}

function CreateTaskDialog({ open, onOpenChange, projectId, submitting, setSubmitting, onCreated }: CreateDialogProps) {
  const [module, setModule] = React.useState("api");
  const [targetType, setTargetType] = React.useState("api_scenarios");
  const [name, setName] = React.useState("");
  const [options, setOptions] = React.useState<Record<string, unknown>>({});
  const [optionsLoading, setOptionsLoading] = React.useState(false);
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());
  const [collapsedIds, setCollapsedIds] = React.useState<Set<string>>(new Set());
  const [datasetName, setDatasetName] = React.useState("__none__");
  const [triggerKind, setTriggerKind] = React.useState("minutes");
  const [intervalValue, setIntervalValue] = React.useState("10");
  const [dailyTime, setDailyTime] = React.useState("03:00");
  const [weeklyDay, setWeeklyDay] = React.useState("1");
  const [cronText, setCronText] = React.useState("0 3 * * *");
  const [onceAt, setOnceAt] = React.useState("");
  const [maxRounds, setMaxRounds] = React.useState("");
  const [androidDeviceId, setAndroidDeviceId] = React.useState("");
  const [androidTimeout, setAndroidTimeout] = React.useState("300");

  React.useEffect(() => {
    if (!open) return;
    // 切模块时重置
  }, [open]);

  React.useEffect(() => {
    if (!open) return;
    setTargetType(module === "api" ? "api_scenarios" : module === "web" ? "sub_functions" : "scenarios");
    setSelectedIds(new Set());
    setOptionsLoading(true);
    scheduledTaskApi
      .targets(projectId, module)
      .then((res) => {
        const r = res as Record<string, unknown>;
        setOptions(r);
        // 默认全折叠:把所有文件夹 ID 都塞进 collapsedIds
        const folders = (r.folders as TargetFolder[] | undefined) ?? [];
        setCollapsedIds(new Set(folders.map((f) => f.id)));
      })
      .catch((e) => toast.error("加载目标列表失败: " + (e as Error).message))
      .finally(() => setOptionsLoading(false));
  }, [open, module, projectId]);

  const targetOptions = (options[targetType] as TargetOption[] | undefined) ?? [];
  const datasetOptions = (options.datasets as { name: string; kind: string }[] | undefined) ?? [];

  // ---- 文件夹 → 场景 分组树(参考测试管理页:勾文件夹=全选其下场景,也可单独勾场景) ----
  const folderList = ((options.folders as TargetFolder[] | undefined) ?? []);
  const targetTree = React.useMemo(() => {
    const byId = new Map(folderList.map((f) => [f.id, f] as const));
    const inFolder = new Map<string, TargetOption[]>();
    const unfiled: TargetOption[] = [];
    for (const o of targetOptions) {
      if (o.folder_id && byId.has(o.folder_id)) {
        inFolder.set(o.folder_id, [...(inFolder.get(o.folder_id) ?? []), o]);
      } else {
        unfiled.push(o);
      }
    }
    const childrenOf = new Map<string | null, TargetFolder[]>();
    for (const f of folderList) {
      const key = f.parent_id && byId.has(f.parent_id) ? f.parent_id : null;
      childrenOf.set(key, [...(childrenOf.get(key) ?? []), f]);
    }
    return { inFolder, unfiled, childrenOf, roots: childrenOf.get(null) ?? [] };
  }, [folderList, targetOptions]);

  const collectIdsOf = React.useCallback(
    (f: TargetFolder, into: Set<string>) => {
      for (const o of targetTree.inFolder.get(f.id) ?? []) into.add(o.id);
      for (const c of targetTree.childrenOf.get(f.id) ?? []) collectIdsOf(c, into);
    },
    [targetTree],
  );

  const toggleMany = React.useCallback(
    (ids: Iterable<string>, checked: boolean) => {
      const next = new Set(selectedIds);
      for (const id of ids) {
        if (checked) next.add(id);
        else next.delete(id);
      }
      setSelectedIds(next);
    },
    [selectedIds],
  );

  const renderTargetRow = (opt: TargetOption, depth: number) => (
    <label
      key={opt.id}
      className="flex cursor-pointer items-center gap-2 rounded py-1.5 pr-2 text-sm hover:bg-muted/50"
      style={{ paddingLeft: depth * 18 + 28 }}
    >
      <Checkbox
        checked={selectedIds.has(opt.id)}
        onCheckedChange={(c) => toggleMany([opt.id], c === true)}
      />
      <span className="truncate">{opt.name}</span>
      {matters(opt) && <span className="shrink-0 text-xs text-muted-foreground">({matters(opt)})</span>}
    </label>
  );

  const toggleCollapse = React.useCallback((id: string) => {
    setCollapsedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const renderFolderNode = (f: TargetFolder, depth: number): React.ReactNode => {
    const ids = new Set<string>();
    collectIdsOf(f, ids);
    const idArr = Array.from(ids);
    const checkedN = idArr.filter((id) => selectedIds.has(id)).length;
    const all = idArr.length > 0 && checkedN === idArr.length;
    const some = checkedN > 0 && checkedN < idArr.length;
    const subFolders = targetTree.childrenOf.get(f.id) ?? [];
    if (idArr.length === 0 && subFolders.length === 0) return null;
    const collapsed = collapsedIds.has(f.id);
    return (
      <div key={f.id}>
        <div
          className="flex cursor-pointer items-center gap-1 rounded py-1.5 pr-2 hover:bg-muted/50"
          style={{ paddingLeft: depth * 18 + 4 }}
          onClick={() => toggleCollapse(f.id)}
        >
          {/* 折叠 caret:点行/点 caret 都只切折叠;勾选仍只在 Checkbox 上 */}
          <span className="flex h-4 w-4 shrink-0 items-center justify-center text-muted-foreground">
            {collapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </span>
          <Checkbox
            checked={all ? true : some ? "indeterminate" : false}
            onCheckedChange={(c) => toggleMany(idArr, c === true)}
            onClick={(e) => e.stopPropagation()}
          />
          <Folder className="h-3.5 w-3.5 shrink-0 text-amber-500" />
          <span className="truncate text-sm font-medium">{f.name}</span>
          <span className="shrink-0 text-xs text-muted-foreground">
            {checkedN > 0 ? `${checkedN}/` : ""}{idArr.length} 项
          </span>
        </div>
        {!collapsed && (
          <>
            {(targetTree.inFolder.get(f.id) ?? []).map((o) => renderTargetRow(o, depth))}
            {subFolders.map((c) => renderFolderNode(c, depth + 1))}
          </>
        )}
      </div>
    );
  };

  const buildTrigger = (): { type: string; config: Record<string, unknown> } => {
    if (triggerKind === "minutes") return { type: "interval", config: { minutes: Number(intervalValue) || 10 } };
    if (triggerKind === "hours") return { type: "interval", config: { hours: Number(intervalValue) || 1 } };
    if (triggerKind === "days") return { type: "interval", config: { days: Number(intervalValue) || 1 } };
    if (triggerKind === "daily") {
      const [h, m] = dailyTime.split(":");
      return { type: "cron", config: { cron: `${Number(m)} ${Number(h)} * * *` } };
    }
    if (triggerKind === "weekly") {
      const [h, m] = dailyTime.split(":");
      return { type: "cron", config: { cron: `${Number(m)} ${Number(h)} * * ${weeklyDay}` } };
    }
    if (triggerKind === "once") return { type: "once", config: { run_at: onceAt } };
    return { type: "cron", config: { cron: cronText } };
  };

  const submit = async () => {
    if (!name.trim()) return toast.error("任务名不能为空");
    if (selectedIds.size === 0) return toast.error("至少选择一个执行目标");
    if (triggerKind === "once" && !onceAt) return toast.error("请选择一次执行时间");
    if (module === "android" && (!Number.isInteger(Number(androidTimeout)) || Number(androidTimeout) < 1 || Number(androidTimeout) > 3600)) {
      return toast.error("Android 单场景超时须为 1~3600 秒的整数");
    }
    try {
      setSubmitting(true);
      const trig = buildTrigger();
      const body: Record<string, unknown> = {
        name: name.trim(),
        module,
        target_type: targetType,
        target_ids: Array.from(selectedIds),
        target_config:
          module === "api" && targetType === "test_scenarios" && datasetName !== "__none__"
            ? { dataset_name: datasetName }
            : module === "web"
              ? { headless: true }
              : module === "android"
                ? { device_id: androidDeviceId.trim() || null, timeout: Number(androidTimeout) }
                : {},
        trigger_type: trig.type,
        trigger_config: trig.config,
        max_rounds: maxRounds.trim() ? Number(maxRounds) : null,
      };
      await scheduledTaskApi.create(projectId, body as never);
      toast.success(`「${name}」已创建并开始调度`);
      await onCreated();
      setName("");
      setSelectedIds(new Set());
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>新建定时任务</DialogTitle>
          <DialogDescription>选择模块 → 目标(可多选)→ 触发频率 → 轮次上限(可不限)</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-4 py-2">
          <div className="space-y-2">
            <Label>任务名称</Label>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="如:登录场景每10分钟回归" />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div className="space-y-2">
              <Label>模块</Label>
              <Select value={module} onValueChange={setModule}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="api">API 测试</SelectItem>
                  <SelectItem value="web">Web 测试</SelectItem>
                  <SelectItem value="perf">性能测试</SelectItem>
              <SelectItem value="android">Android 测试</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label>目标类型</Label>
              <Select value={targetType} onValueChange={setTargetType}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {module === "api" && <SelectItem value="api_scenarios">API 场景(用例)</SelectItem>}
                  {module === "api" && <SelectItem value="test_scenarios">编排场景(TS)</SelectItem>}
                  {module === "web" && <SelectItem value="sub_functions">Web 子功能</SelectItem>}
                  {module === "perf" && <SelectItem value="scenarios">压测场景</SelectItem>}
                  {module === "android" && <SelectItem value="scenarios">Android 测试场景</SelectItem>}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="col-span-2 space-y-2">
            <div className="flex items-center justify-between">
              <Label>执行目标(可多选)</Label>
              {targetOptions.length > 0 && (
                <Button
                  variant="link"
                  size="sm"
                  className="h-auto p-0 text-xs"
                  onClick={() => {
                    const allSelected =
                      targetOptions.length > 0 && targetOptions.every((o) => selectedIds.has(o.id));
                    setSelectedIds(allSelected ? new Set() : new Set(targetOptions.map((o) => o.id)));
                  }}
                >
                  {targetOptions.every((o) => selectedIds.has(o.id)) ? "清空选择" : `全选(${targetOptions.length})`}
                </Button>
              )}
            </div>
            <div className="max-h-72 overflow-y-auto rounded-md border p-2">
              {optionsLoading ? (
                <div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" /> 加载目标列表…
                </div>
              ) : targetOptions.length === 0 ? (
                <div className="py-4 text-center text-sm text-muted-foreground">该类型下暂无目标——请先回对应模块生成</div>
              ) : (
                <div className="space-y-0.5">
                  {targetTree.roots.map((f) => renderFolderNode(f, 0))}
                  {targetTree.unfiled.length > 0 && (
                    <div>
                      {targetTree.roots.length > 0 && (
                        <div className="px-2 py-1 text-xs text-muted-foreground">未归档</div>
                      )}
                      {targetTree.unfiled.map((o) => renderTargetRow(o, targetTree.roots.length > 0 ? 0 : -1))}
                    </div>
                  )}
                </div>
              )}
            </div>
            <div className="text-xs text-muted-foreground">已选 {selectedIds.size} 个目标(勾选文件夹=全选其下全部场景)</div>
          </div>
          {module === "api" && targetType === "test_scenarios" && (
            <div className="col-span-2 space-y-2">
              <Label>环境数据集(编排执行读取 url/账号,可选)</Label>
              <Select value={datasetName} onValueChange={setDatasetName}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__none__">不使用(默认)</SelectItem>
                  {datasetOptions.map((d) => (
                    <SelectItem key={d.name} value={d.name}>
                      {d.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          {module === "android" && (
            <div className="col-span-2 grid grid-cols-2 gap-4 rounded-md border p-3">
              <div className="space-y-2">
                <Label htmlFor="android-schedule-device">设备 ID（留空=场景默认）</Label>
                <Input id="android-schedule-device" value={androidDeviceId} onChange={(event) => setAndroidDeviceId(event.target.value)} placeholder="emulator-5554 / adb udid" />
              </div>
              <div className="space-y-2">
                <Label htmlFor="android-schedule-timeout">单场景超时（秒）</Label>
                <Input id="android-schedule-timeout" type="number" min={1} max={3600} step={1} value={androidTimeout} onChange={(event) => setAndroidTimeout(event.target.value)} />
              </div>
              <p className="col-span-2 text-xs text-muted-foreground">无论选择几个场景，本轮只创建一条 Android 父运行和一份汇总报告。</p>
            </div>
          )}
          <div className="space-y-2">
            <Label>触发方式</Label>
            <Select value={triggerKind} onValueChange={setTriggerKind}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="minutes">每 N 分钟</SelectItem>
                <SelectItem value="hours">每 N 小时</SelectItem>
                <SelectItem value="days">每 N 天</SelectItem>
                <SelectItem value="daily">每天定点</SelectItem>
                <SelectItem value="weekly">每周定点</SelectItem>
                <SelectItem value="cron">cron 自定义</SelectItem>
                <SelectItem value="once">仅执行一次</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-2">
            <Label>
              {triggerKind === "minutes"
                ? "N(分钟)"
                : triggerKind === "hours"
                  ? "N(小时)"
                  : triggerKind === "days"
                    ? "N(天)"
                    : triggerKind === "daily" || triggerKind === "weekly"
                      ? "时间"
                      : triggerKind === "once"
                        ? "执行时间"
                        : "cron 表达式"}
            </Label>
            {triggerKind === "minutes" || triggerKind === "hours" || triggerKind === "days" ? (
              <Input type="number" min={1} value={intervalValue} onChange={(e) => setIntervalValue(e.target.value)} />
            ) : triggerKind === "daily" || triggerKind === "weekly" ? (
              <div className="flex gap-2">
                {triggerKind === "weekly" && (
                  <Select value={weeklyDay} onValueChange={setWeeklyDay}>
                    <SelectTrigger className="w-24">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {(["日", "一", "二", "三", "四", "五", "六"] as const).map((d, i) => (
                        <SelectItem key={i} value={String(i)}>
                          周{d}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                )}
                <Input type="time" value={dailyTime} onChange={(e) => setDailyTime(e.target.value)} />
              </div>
            ) : triggerKind === "once" ? (
              <Input type="datetime-local" value={onceAt} onChange={(e) => setOnceAt(e.target.value)} />
            ) : (
              <Input value={cronText} onChange={(e) => setCronText(e.target.value)} placeholder="0 3 * * *" />
            )}
          </div>
          <div className="space-y-2">
            <Label>轮次上限(留空=不限)</Label>
            <Input type="number" min={1} value={maxRounds} onChange={(e) => setMaxRounds(e.target.value)} placeholder="不限" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button onClick={submit} disabled={submitting}>
            {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Plus className="mr-2 h-4 w-4" />}
            创建
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function matters(opt: TargetOption): string {
  if (opt.cases !== undefined) return `${opt.cases} 用例`;
  if (opt.steps !== undefined) return `${opt.steps} 步`;
  if (opt.identifier) return opt.identifier;
  return "";
}

// ============================================================ 执行历史

interface HistoryDialogProps {
  task: ScheduledTask | null;
  projectId: string;
  onClose: () => void;
}

function HistoryDialog({ task, projectId, onClose }: HistoryDialogProps) {
  const [runs, setRuns] = React.useState<ScheduledTaskRun[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [expanded, setExpanded] = React.useState<Set<string>>(new Set());

  React.useEffect(() => {
    if (!task) return;
    setLoading(true);
    scheduledTaskApi
      .runs(projectId, task.id)
      .then((res) => setRuns(res.items || []))
      .catch((e) => toast.error((e as Error).message))
      .finally(() => setLoading(false));
  }, [task, projectId]);

  return (
    <Dialog open={!!task} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>执行历史 · {task?.name}</DialogTitle>
          <DialogDescription>最近 20 轮,点开看每轮各目标的执行明细</DialogDescription>
        </DialogHeader>
        <div className="max-h-[420px] overflow-y-auto rounded-md border">
          {loading ? (
            <div className="flex items-center justify-center py-10">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          ) : runs.length === 0 ? (
            <div className="py-10 text-center text-sm text-muted-foreground">还没有执行过</div>
          ) : (
            <div className="divide-y">
              {runs.map((r) => {
                const meta = STATUS_LABEL[r.status];
                const open = expanded.has(r.id);
                return (
                  <div key={r.id} className="px-3 py-2">
                    <button
                      className="flex w-full items-center gap-2 text-left text-sm"
                      onClick={() => {
                        const next = new Set(expanded);
                        if (next.has(r.id)) next.delete(r.id);
                        else next.add(r.id);
                        setExpanded(next);
                      }}
                    >
                      {r.status === "passed" ? (
                        <CheckCircle2 className="h-4 w-4 text-green-500" />
                      ) : r.status === "running" ? (
                        <Loader2 className="h-4 w-4 animate-spin text-blue-500" />
                      ) : r.status === "failed" ? (
                        <XCircle className="h-4 w-4 text-red-500" />
                      ) : (
                        <AlertTriangle className="h-4 w-4 text-amber-500" />
                      )}
                      <span className="font-mono text-xs">#{r.round_no}</span>
                      <span className={cn("text-sm", meta.cls)}>{meta.text}</span>
                      <span className="text-xs text-muted-foreground">
                        {r.started_at ? new Date(r.started_at).toLocaleString() : "-"}
                      </span>
                      <span className="flex-1" />
                      {open ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                    </button>
                    {open && (
                      <div className="mt-2 space-y-1 rounded bg-muted/40 p-2">
                        {(r.summary || []).map((s, i) => (
                          <div key={i} className="flex items-start gap-2 text-xs">
                            <span
                              className={cn(
                                "mt-0.5 h-2 w-2 shrink-0 rounded-full",
                                s.status === "passed" ? "bg-green-500" : s.status === "failed" ? "bg-red-500" : "bg-amber-500",
                              )}
                            />
                            <span className="font-medium">{s.name}</span>
                            <span className="text-muted-foreground">{s.detail}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
