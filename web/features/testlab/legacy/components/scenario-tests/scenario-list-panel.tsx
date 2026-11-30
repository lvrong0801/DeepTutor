/**
 * 场景列表面板
 * 显示项目中的所有测试场景
 */

"use client";

import * as React from "react";
import { toast } from "sonner";
import {
  Clock,
  CheckCircle2,
  XCircle,
  MoreVertical,
  Trash2,
  Edit,
  Play,
  Loader2,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";

import { listScenarios, deleteScenario, executeScenario } from "@/features/testlab/legacy/lib/api/scenarios";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import type { Scenario } from "@/features/testlab/legacy/types/scenario";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";

interface ScenarioListPanelProps {
  projectId: string;
  selectedScenarioId: string | null;
  onSelectScenario: (scenarioId: string) => void;
  refreshTrigger?: number;
  /** 批量执行回调;不传时内部用 executeScenario(async_mode)逐个启动 */
  onBatchRun?: (scenarioIds: string[]) => Promise<void> | void;
}

export function ScenarioListPanel({
  projectId,
  selectedScenarioId,
  onSelectScenario,
  refreshTrigger,
  onBatchRun,
}: ScenarioListPanelProps) {
  const { t } = useLanguage();
  const [scenarios, setScenarios] = React.useState<Scenario[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [deleteDialogOpen, setDeleteDialogOpen] = React.useState(false);
  const [deletingScenario, setDeletingScenario] = React.useState<Scenario | null>(null);
  // 批量勾选与执行
  const [checkedIds, setCheckedIds] = React.useState<Set<string>>(new Set());
  const [batchRunning, setBatchRunning] = React.useState(false);
  const [batchDone, setBatchDone] = React.useState(0);
  const [batchTotal, setBatchTotal] = React.useState(0);

  // 加载场景列表
  React.useEffect(() => {
    loadScenarios();
  }, [projectId, refreshTrigger]);

  const loadScenarios = async () => {
    try {
      setLoading(true);
      const result = await listScenarios(projectId, { page: 1, page_size: 100 });
      setScenarios(result.items);
    } catch (error) {
      console.error("Failed to load scenarios:", error);
      toast.error(t("scenarioTests.scenarioListLoadFailed"));
    } finally {
      setLoading(false);
    }
  };

  const toggleChecked = (id: string, checked: boolean) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const allChecked = scenarios.length > 0 && scenarios.every((s) => checkedIds.has(s.id));

  const handleBatchRun = async () => {
    const ids = scenarios.filter((s) => checkedIds.has(s.id)).map((s) => s.id);
    if (ids.length === 0 || batchRunning) return;
    setBatchRunning(true);
    setBatchTotal(ids.length);
    setBatchDone(0);
    let ok = 0;
    const failedNames: string[] = [];
    for (let i = 0; i < ids.length; i++) {
      const s = scenarios.find((x) => x.id === ids[i]);
      try {
        if (onBatchRun) {
          await onBatchRun([ids[i]]);
        } else {
          await executeScenario(ids[i], { async_mode: true });
        }
        ok += 1;
      } catch {
        if (s) failedNames.push(s.name);
      }
      setBatchDone(i + 1);
    }
    setBatchRunning(false);
    setCheckedIds(new Set());
    if (ok > 0) toast.success(`已批量启动 ${ok} 个场景执行`);
    if (failedNames.length > 0)
      toast.error(`启动失败 ${failedNames.length} 个:${failedNames.slice(0, 3).join("、")}${failedNames.length > 3 ? " 等" : ""}`);
  };

  const handleDelete = async () => {
    if (!deletingScenario) return;

    try {
      await deleteScenario(deletingScenario.id);
      toast.success(t("scenarioTests.scenarioDeleted"));
      setScenarios(scenarios.filter((s) => s.id !== deletingScenario.id));
      setDeleteDialogOpen(false);
      setDeletingScenario(null);
    } catch (error) {
      console.error("Failed to delete scenario:", error);
      toast.error(t("scenarioTests.scenarioDeleteFailed"));
    }
  };

  const getStatusBadge = (scenario: Scenario) => {
    switch (scenario.status) {
      case "active":
        return <Badge className="bg-green-100 text-green-700">{t("apiTests.active")}</Badge>;
      case "draft":
        return <Badge variant="secondary">{t("apiTests.draft")}</Badge>;
      case "archived":
        return <Badge variant="outline">{t("status.archived")}</Badge>;
      default:
        return <Badge variant="secondary">{scenario.status}</Badge>;
    }
  };

  const getLastRunBadge = (scenario: Scenario) => {
    if (!scenario.last_run_status) {
      return null;
    }

    switch (scenario.last_run_status) {
      case "completed":
        return (
          <div className="flex items-center gap-1 text-xs text-green-600">
            <CheckCircle2 className="h-3 w-3" />
            <span>{t("scenarioTests.lastRunSuccess")}</span>
          </div>
        );
      case "failed":
        return (
          <div className="flex items-center gap-1 text-xs text-red-600">
            <XCircle className="h-3 w-3" />
            <span>{t("scenarioTests.lastRunFailed")}</span>
          </div>
        );
      default:
        return (
          <div className="flex items-center gap-1 text-xs text-muted-foreground">
            <Clock className="h-3 w-3" />
            <span>{t("scenarioTests.lastRunRunning")}</span>
          </div>
        );
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full p-4">
        <div className="text-center text-sm text-muted-foreground">{t("scenarioTests.loadingScenarios")}</div>
      </div>
    );
  }

  if (scenarios.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center h-full p-8 text-center">
        <Workflow className="h-12 w-12 text-muted-foreground mb-3" />
        <p className="text-sm font-medium mb-1">暂无测试场景</p>
        <p className="text-xs text-muted-foreground">
          点击"新建"按钮创建第一个场景
        </p>
      </div>
    );
  }

  return (
    <>
      {/* 批量操作栏 */}
      {checkedIds.size > 0 && (
        <div className="flex items-center gap-3 border-b bg-muted/50 px-4 py-2">
          <span className="text-sm text-muted-foreground">
            已选择 {checkedIds.size} 项
            {batchRunning && ` (${batchDone}/${batchTotal})`}
          </span>
          <Button size="sm" variant="outline" onClick={handleBatchRun} disabled={batchRunning}>
            {batchRunning ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Play className="mr-2 h-4 w-4" />
            )}
            {batchRunning ? "执行中…" : "批量执行"}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setCheckedIds(new Set())} disabled={batchRunning}>
            清空
          </Button>
        </div>
      )}
      {/* 全选 */}
      <label className="flex items-center gap-2 border-b px-4 py-2 text-xs text-muted-foreground">
        <Checkbox
          checked={scenarios.length > 0 && allChecked}
          onCheckedChange={(v) =>
            setCheckedIds(v ? new Set(scenarios.map((s) => s.id)) : new Set())
          }
          onClick={(e) => e.stopPropagation()}
        />
        全选
      </label>
      <div className="h-full overflow-y-auto">
      <div className="divide-y">
        {scenarios.map((scenario) => (
          <div
            key={scenario.id}
            className={`p-4 hover:bg-muted/50 cursor-pointer transition-colors ${
              selectedScenarioId === scenario.id ? "bg-muted" : ""
            }`}
            onClick={() => onSelectScenario(scenario.id)}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2.5 flex-1 min-w-0">
                <Checkbox
                  className="mt-1"
                  checked={checkedIds.has(scenario.id)}
                  onCheckedChange={(v) => toggleChecked(scenario.id, v === true)}
                  onClick={(e) => e.stopPropagation()}
                />
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-1">
                    <span className="text-xs font-mono text-muted-foreground">
                      {scenario.identifier}
                    </span>
                    {getStatusBadge(scenario)}
                  </div>
                  <h4 className="font-medium text-sm truncate">{scenario.name}</h4>
                  {scenario.description && (
                    <p className="text-xs text-muted-foreground mt-1 line-clamp-2">
                      {scenario.description}
                    </p>
                  )}
                  <div className="flex items-center gap-3 mt-2 text-xs text-muted-foreground">
                    <span>{scenario.total_steps}{t("scenarioTests.stepsCount")}</span>
                    {scenario.last_run_at && (
                      <span>
                        {new Date(scenario.last_run_at).toLocaleString()}
                      </span>
                    )}
                  </div>
                  {getLastRunBadge(scenario)}
                </div>
              </div>

              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-8 w-8 p-0"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <MoreVertical className="h-4 w-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    onClick={(e) => {
                      e.stopPropagation();
                      onSelectScenario(scenario.id);
                    }}
                  >
                    <Edit className="mr-2 h-4 w-4" />
                    {t("scenarioTests.edit")}
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    className="text-destructive"
                    onClick={(e) => {
                      e.stopPropagation();
                      setDeletingScenario(scenario);
                      setDeleteDialogOpen(true);
                    }}
                  >
                    <Trash2 className="mr-2 h-4 w-4" />
                    {t("scenarioTests.delete")}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </div>
        ))}
      </div>
    </div>

    {/* 删除确认对话框 */}
      <ConfirmDeleteDialog
        open={deleteDialogOpen}
        onOpenChange={setDeleteDialogOpen}
        title={t("scenarioTests.confirmDeleteScenario")}
        description={t("scenarioTests.confirmDeleteScenarioMessage", { name: deletingScenario?.name || "" })}
        targetLabel={deletingScenario?.name}
        confirmLabel={t("scenarioTests.delete")}
        cancelLabel={t("common.cancel")}
        onConfirm={handleDelete}
      />
    </>
  );
}

// 导入 Workflow 图标（临时解决，实际应该在顶部导入）
function Workflow({ className }: { className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
    >
      <rect width="8" height="8" x="3" y="3" rx="2" />
      <path d="M7 11v4a2 2 0 0 0 2 2h4" />
      <rect width="8" height="8" x="13" y="13" rx="2" />
    </svg>
  );
}
