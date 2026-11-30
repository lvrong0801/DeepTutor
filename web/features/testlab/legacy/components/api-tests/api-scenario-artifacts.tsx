"use client";

/**
 * API 场景成果物:测试计划 / 测试用例 / 测试脚本 三个可折叠分区
 *
 * 视觉与交互完全对齐 web-tests EnhancedTestArtifactsPanel:
 * - 顶部 4 张统计卡(grid-cols-2 sm:grid-cols-4,点击切展开/折叠)
 * - 每个分区一张 rounded-xl border-2 卡片
 * - cases 段:卡片化(每条用例一张卡,title+Badges+步骤数+纵向小按钮)
 * - scripts 段:Monaco 编辑器 + 保存 + 执行(右侧 slide-in 终端结果面板)
 *
 * 数据流仍走 apiCaseGenApi(api_cases 表),不强行统一 attachment 模型。
 */

import * as React from "react";
import {
  FileText,
  ScrollText,
  Code,
  ChevronDown,
  ChevronRight,
  Loader2,
  Eye,
  Play,
  Pencil,
  Trash2,
  RefreshCw,
  CheckCircle2,
  XCircle,
  Save,
  Terminal,
  Clock,
  FileCode2,
  Plug,
  AlertTriangle,
  Circle,
  MinusCircle,
} from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { MonacoCodeEditor } from "@/features/testlab/legacy/components/editor/MonacoCodeEditor";
import {
  apiCaseGenApi,
  API_CASE_STATUS_LABELS,
  API_CASE_TYPES,
  API_PRIORITIES,
  type APICase,
  type RunResult,
} from "@/features/testlab/legacy/lib/api/api-case-gen";

interface APIScenarioArtifactsProps {
  projectId: string;
  scenarioName: string;
  onChanged?: () => void;
}

type SectionKey = "plan" | "cases" | "scripts";

const sectionConfig: Record<
  SectionKey,
  {
    icon: React.ComponentType<{ className?: string }>;
    label: string;
    color: string;
    bgColor: string;
    borderColor: string;
    hoverGradient: string;
  }
> = {
  plan: {
    icon: FileText,
    label: "测试计划",
    color: "text-blue-500",
    bgColor: "bg-blue-50 dark:bg-blue-950",
    borderColor: "border-blue-200 dark:border-blue-800",
    hoverGradient: "hover:from-blue-50/50 hover:to-blue-100/50",
  },
  cases: {
    icon: ScrollText,
    label: "测试用例",
    color: "text-green-500",
    bgColor: "bg-green-50 dark:bg-green-950",
    borderColor: "border-green-200 dark:border-green-800",
    hoverGradient: "hover:from-green-50/50 hover:to-green-100/50",
  },
  scripts: {
    icon: Code,
    label: "测试脚本",
    color: "text-purple-500",
    bgColor: "bg-purple-50 dark:bg-purple-950",
    borderColor: "border-purple-200 dark:border-purple-800",
    hoverGradient: "hover:from-purple-50/50 hover:to-purple-100/50",
  },
};

// 优先级样式:与 web casePriorityClass 一致(P0 红/P1 橙/P2 黄/P3 绿)
const PRIORITY_BADGE: Record<string, string> = {
  P0: "bg-red-500 text-white",
  P1: "bg-orange-500 text-white",
  P2: "bg-yellow-500 text-white",
  P3: "bg-green-500 text-white",
};

const PRIORITY_OUTLINE: Record<string, string> = {
  P0: "border-red-500 text-red-700",
  P1: "border-orange-500 text-orange-700",
  P2: "border-blue-500 text-blue-700",
  P3: "border-gray-400 text-gray-600",
};

interface EditingScript {
  case: APICase;
  content: string;
  language: string;
}

interface ExecutionResult {
  status: "success" | "error" | "running" | null;
  output: string;
  duration?: number;
  runResult?: RunResult & { case_no?: string | null };
}

export function APIScenarioArtifacts({
  projectId,
  scenarioName,
  onChanged,
}: APIScenarioArtifactsProps) {
  const [cases, setCases] = React.useState<APICase[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [expanded, setExpanded] = React.useState<Set<SectionKey>>(
    new Set(["plan", "cases", "scripts"])
  );

  // 用例操作状态
  const [detail, setDetail] = React.useState<APICase | null>(null);
  const [editing, setEditing] = React.useState<APICase | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [deletingCase, setDeletingCase] = React.useState<APICase | null>(null);
  const [deleteBusy, setDeleteBusy] = React.useState(false);
  const [regeneratingId, setRegeneratingId] = React.useState<string | null>(null);

  // 脚本编辑/执行
  const [editScript, setEditScript] = React.useState<EditingScript | null>(null);
  const [scriptLoading, setScriptLoading] = React.useState<string | null>(null);
  const [scriptSaving, setScriptSaving] = React.useState(false);
  const [runningId, setRunningId] = React.useState<string | null>(null);
  const [executionResult, setExecutionResult] = React.useState<ExecutionResult>({
    status: null,
    output: "",
  });

  // 批量执行
  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [batchRunning, setBatchRunning] = React.useState(false);

  // ---------- 数据加载 ----------

  const reload = React.useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiCaseGenApi.listCases(projectId, {
        scenario: scenarioName,
        page_size: 300,
      });
      setCases(res.items || []);
    } catch (error) {
      console.error("Failed to load scenario cases:", error);
      toast.error("加载场景用例失败");
    } finally {
      setLoading(false);
    }
  }, [projectId, scenarioName]);

  React.useEffect(() => {
    reload();
  }, [reload]);

  // 场景切换重置选择
  React.useEffect(() => {
    setSelected(new Set());
  }, [scenarioName]);

  const mutateDone = React.useCallback(() => {
    reload();
    onChanged?.();
  }, [reload, onChanged]);

  // ---------- 聚合统计(给顶部统计卡 + plan 段用) ----------

  const scriptCases = cases.filter((c) => c.script_path);
  const endpoints = Array.from(
    new Set(cases.map((c) => c.related_interface).filter(Boolean))
  ) as string[];
  const priorityCount = cases.reduce<Record<string, number>>((acc, c) => {
    acc[c.priority] = (acc[c.priority] || 0) + 1;
    return acc;
  }, {});
  const caseTypeCount = cases.reduce<Record<string, number>>((acc, c) => {
    if (c.case_type) acc[c.case_type] = (acc[c.case_type] || 0) + 1;
    return acc;
  }, {});

  // 顶部统计条 4 卡(2026-11-15 去掉「采纳」:plan/cases/scripts/case-type,所有用例生效均可执行)
  const statCards: Array<{
    key: SectionKey | "case-type";
    icon: React.ComponentType<{ className?: string }>;
    label: string;
    count: number | string;
    color: string;
    bgColor: string;
    borderColor: string;
    onClick?: () => void;
  }> = [
    {
      key: "plan",
      icon: FileText,
      label: "接口覆盖",
      count: endpoints.length,
      color: "text-blue-500",
      bgColor: "bg-blue-50 dark:bg-blue-950",
      borderColor: "border-blue-200 dark:border-blue-800",
      onClick: () => toggle("plan"),
    },
    {
      key: "cases",
      icon: ScrollText,
      label: "测试用例",
      count: cases.length,
      color: "text-green-500",
      bgColor: "bg-green-50 dark:bg-green-950",
      borderColor: "border-green-200 dark:border-green-800",
      onClick: () => toggle("cases"),
    },
    {
      key: "scripts",
      icon: Code,
      label: "测试脚本",
      count: scriptCases.length,
      color: "text-purple-500",
      bgColor: "bg-purple-50 dark:bg-purple-950",
      borderColor: "border-purple-200 dark:border-purple-800",
      onClick: () => toggle("scripts"),
    },
    {
      key: "case-type",
      icon: Plug,
      label: "用例类型",
      count: Object.keys(caseTypeCount).length,
      color: "text-pink-500",
      bgColor: "bg-pink-50 dark:bg-pink-950",
      borderColor: "border-pink-200 dark:border-pink-800",
    },
  ];

  // ---------- 操作 handlers ----------

  function toggle(key: SectionKey) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  const openScriptInEditor = async (c: APICase) => {
    setScriptLoading(c.id);
    try {
      const res = await apiCaseGenApi.getScript(projectId, c.id);
      setEditScript({
        case: c,
        content: res.content,
        language: "python",
      });
      setExecutionResult({ status: null, output: "" });
    } catch (e: any) {
      toast.error(e?.message || "加载脚本失败");
    } finally {
      setScriptLoading(null);
    }
  };

  const saveScript = async () => {
    if (!editScript) return;
    setScriptSaving(true);
    try {
      await apiCaseGenApi.updateScript(projectId, editScript.case.id, editScript.content);
      toast.success("脚本保存成功");
      // 更新本地 cases 状态:script_stale -> false
      setCases((prev) =>
        prev.map((c) => (c.id === editScript.case.id ? { ...c, script_stale: false } : c))
      );
      // 更新 editScript.case 让头部状态对齐
      setEditScript((p) => (p ? { ...p, case: { ...p.case, script_stale: false } } : p));
    } catch (e: any) {
      toast.error(e?.message || "保存失败");
    } finally {
      setScriptSaving(false);
    }
  };

  const runScript = async (c?: APICase) => {
    const target = c || editScript?.case;
    if (!target) return;
    setRunningId(target.id);
    setExecutionResult({ status: "running", output: "正在执行 pytest 脚本...\n" });
    const startTime = Date.now();
    try {
      const res = await apiCaseGenApi.runCase(projectId, target.id);
      const duration = (Date.now() - startTime) / 1000;
      const isPass = res.status === "completed";
      const output =
        `${isPass ? "✓" : "✗"} 用例 ${target.case_no} 执行${isPass ? "通过" : "未通过"}\n\n` +
        `执行摘要:\n` +
        `  通过: ${res.passed}\n` +
        `  失败: ${res.failed}\n` +
        `  跳过: ${res.skipped}\n` +
        `  合计: ${res.total}\n` +
        `  耗时: ${duration.toFixed(2)}s\n\n` +
        `${res.output_tail ? `输出尾部:\n${res.output_tail}` : ""}`;
      setExecutionResult({
        status: isPass ? "success" : "error",
        output,
        duration,
        runResult: { ...res, case_no: target.case_no },
      });
      if (isPass) toast.success(`${target.case_no} 执行通过 (${res.passed}/${res.total})`);
      else toast.error(`${target.case_no} 执行未通过 (${res.failed} 失败)`);
    } catch (e: any) {
      const duration = (Date.now() - startTime) / 1000;
      const msg = e?.message || "执行失败";
      setExecutionResult({
        status: "error",
        output: `✗ 执行失败\n\n${msg}`,
        duration,
      });
      toast.error(`执行失败: ${msg}`);
    } finally {
      setRunningId(null);
    }
  };

  const regenerateScript = async (c: APICase) => {
    setRegeneratingId(c.id);
    try {
      await apiCaseGenApi.regenerateScript(projectId, c.id);
      toast.success(`${c.case_no} 脚本已重新生成`);
      mutateDone();
    } catch (e: any) {
      toast.error("重新生成失败: " + (e?.message || ""));
    } finally {
      setRegeneratingId(null);
    }
  };

  const handleConfirmDeleteCase = async () => {
    if (!deletingCase) return;
    setDeleteBusy(true);
    try {
      await apiCaseGenApi.deleteCases(projectId, [deletingCase.id]);
      toast.success("已删除");
      setDeletingCase(null);
      mutateDone();
    } catch (e: any) {
      toast.error("删除失败: " + (e?.message || ""));
    } finally {
      setDeleteBusy(false);
    }
  };

  const saveEdit = async () => {
    if (!editing) return;
    setSaving(true);
    try {
      await apiCaseGenApi.updateCase(projectId, editing.id, {
        title: editing.title,
        module: editing.module,
        sub_module: editing.sub_module,
        scenario: editing.scenario?.trim() || null,
        feature_point: editing.feature_point,
        case_type: editing.case_type,
        priority: editing.priority,
        preconditions: editing.preconditions,
        steps: (editing.steps || []).filter((s) => s.action.trim()),
        expected_result: editing.expected_result,
        test_data: editing.test_data,
        related_interface: editing.related_interface,
        remarks: editing.remarks,
        status: editing.status,
      });
      toast.success("已保存" + (editing.script_path ? ",脚本已标记待更新" : ""));
      setEditing(null);
      mutateDone();
    } catch (e: any) {
      toast.error("保存失败: " + (e?.message || ""));
    } finally {
      setSaving(false);
    }
  };

  // 批量执行勾选用例
  const runBatch = async () => {
    const targets = cases.filter((c) => selected.has(c.id));
    if (targets.length === 0) return;
    setBatchRunning(true);
    let passed = 0,
      failed = 0,
      skipped = 0;
    try {
      for (const t of targets) {
        if (!t.script_path) {
          skipped++;
          continue;
        }
        try {
          const res = await apiCaseGenApi.runCase(projectId, t.id);
          if (res.status === "completed") passed++;
          else failed++;
        } catch {
          failed++;
        }
      }
      toast.success(`批量执行完成: ${passed} 通过 / ${failed} 未通过 / ${skipped} 跳过`);
      mutateDone();
    } finally {
      setBatchRunning(false);
    }
  };

  // ---------- 渲染 ----------

  const renderSectionHeader = (key: SectionKey) => {
    const config = sectionConfig[key];
    const Icon = config.icon;
    const isExpanded = expanded.has(key);
    const subtitle =
      key === "plan"
        ? "实时聚合,随用例变化"
        : key === "cases"
          ? `${cases.length} 条用例`
          : `${scriptCases.length} 个脚本`;

    return (
      <button
        onClick={() => toggle(key)}
        className={cn(
          "w-full px-4 py-3 transition-all flex items-center justify-between",
          "hover:bg-gradient-to-r",
          config.hoverGradient
        )}
      >
        <div className="flex items-center gap-3">
          <div className={cn("p-2 rounded-lg", config.bgColor)}>
            <Icon className={cn("h-5 w-5", config.color)} />
          </div>
          <div className="text-left">
            <span className="font-semibold text-sm block">{config.label}</span>
            <span className="text-xs text-muted-foreground">{subtitle}</span>
          </div>
        </div>
        {isExpanded ? (
          <ChevronDown className="h-5 w-5 text-muted-foreground transition-transform" />
        ) : (
          <ChevronRight className="h-5 w-5 text-muted-foreground transition-transform" />
        )}
      </button>
    );
  };

  const renderSection = (key: SectionKey, content: React.ReactNode) => {
    const config = sectionConfig[key];
    const isExpanded = expanded.has(key);
    return (
      <div
        className={cn(
          "rounded-xl border-2 bg-card shadow-sm overflow-hidden transition-all",
          config.borderColor,
          isExpanded && "shadow-lg"
        )}
      >
        {renderSectionHeader(key)}
        {isExpanded && (
          <div className="border-t border-border/50 p-3 space-y-2 bg-gradient-to-br from-background to-muted/20">
            {content}
          </div>
        )}
      </div>
    );
  };

  if (loading) {
    return (
      <div className="flex flex-col items-center justify-center py-12">
        <Loader2 className="h-8 w-8 animate-spin text-primary mb-3" />
        <p className="text-sm text-muted-foreground">加载场景成果物中...</p>
      </div>
    );
  }

  const allPageSelected = cases.length > 0 && cases.every((c) => selected.has(c.id));
  const somePageSelected = cases.some((c) => selected.has(c.id));
  const toggleAll = () => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allPageSelected) cases.forEach((c) => next.delete(c.id));
      else cases.forEach((c) => next.add(c.id));
      return next;
    });
  };
  const toggleOne = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const changedCount = cases.filter((c) => c.endpoint_changed).length;

  return (
    <div className="space-y-3">
      {/* 顶部统计卡条 — 与 web EnhancedTestArtifactsPanel 完全同 pattern */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-4">
        {statCards.map((card) => {
          const Icon = card.icon;
          const isActive =
            card.key === "plan" || card.key === "cases" || card.key === "scripts"
              ? expanded.has(card.key as SectionKey)
              : false;
          return (
            <div
              key={`stat-${card.key}`}
              className={cn(
                "rounded-lg p-3 border-2 cursor-pointer transition-all hover:shadow-md",
                card.borderColor,
                card.bgColor,
                isActive && "ring-2 ring-offset-2 ring-primary/50"
              )}
              onClick={card.onClick}
            >
              <div className="flex items-center gap-2 mb-1">
                <Icon className={cn("h-4 w-4", card.color)} />
                <span className="text-xs font-medium text-muted-foreground truncate">
                  {card.label}
                </span>
              </div>
              <div className="text-2xl font-bold">{card.count}</div>
            </div>
          );
        })}
      </div>

      {/* 测试计划 */}
      {renderSection(
        "plan",
        cases.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            该场景暂无用例,先用上方「AI 智能生成」或「AI 助手」生成,计划将随用例自动聚合。
          </p>
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-2 lg:grid-cols-3 gap-2">
              <div className="rounded-lg border bg-muted/30 p-3">
                <div className="text-xs text-muted-foreground mb-1">用例总数</div>
                <div className="text-2xl font-bold">{cases.length}</div>
              </div>
              <div className="rounded-lg border bg-muted/30 p-3">
                <div className="text-xs text-muted-foreground mb-1">已生成脚本</div>
                <div className="text-2xl font-bold">{scriptCases.length}</div>
              </div>
              <div className="rounded-lg border bg-muted/30 p-3">
                <div className="text-xs text-muted-foreground mb-1">覆盖接口</div>
                <div className="text-2xl font-bold">{endpoints.length}</div>
              </div>
            </div>

            <div>
              <div className="text-xs font-medium text-muted-foreground mb-2">优先级分布</div>
              <div className="flex flex-wrap gap-2">
                {Object.entries(priorityCount)
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([p, n]) => (
                    <Badge
                      key={p}
                      className={cn("text-xs", PRIORITY_BADGE[p] ?? "bg-gray-500 text-white")}
                    >
                      {p} × {n}
                    </Badge>
                  ))}
              </div>
            </div>

            {Object.keys(caseTypeCount).length > 0 && (
              <div>
                <div className="text-xs font-medium text-muted-foreground mb-2">
                  用例类型分布
                </div>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(caseTypeCount).map(([t, n]) => (
                    <Badge key={t} variant="outline" className="text-xs font-normal">
                      {t} × {n}
                    </Badge>
                  ))}
                </div>
              </div>
            )}

            {endpoints.length > 0 && (
              <div>
                <div className="text-xs font-medium text-muted-foreground mb-2">
                  覆盖接口({endpoints.length})
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {endpoints.map((ep) => (
                    <code key={ep} className="rounded bg-muted px-1.5 py-0.5 text-xs">
                      {ep}
                    </code>
                  ))}
                </div>
              </div>
            )}
          </div>
        )
      )}

      {/* 测试用例 — 卡片化(对齐 web) */}
      {renderSection(
        "cases",
        <>
          {/* 接口已变更警告条 */}
          {changedCount > 0 && (
            <div className="flex items-center gap-2 rounded-md border border-orange-300 bg-orange-50 px-3 py-2 text-sm text-orange-800 mb-2">
              <AlertTriangle className="h-4 w-4" />
              本场景有 {changedCount} 条用例关联的接口规格已变更,建议重新生成脚本
            </div>
          )}

          {/* 全选 + 批量操作条 */}
          {cases.length > 0 && (
            <div className="flex items-center gap-3 rounded-md border bg-muted/30 px-3 py-2 text-sm mb-2">
              <label className="flex items-center gap-2 cursor-pointer">
                <Checkbox
                  checked={allPageSelected ? true : somePageSelected ? "indeterminate" : false}
                  onCheckedChange={toggleAll}
                  aria-label="全选"
                />
                <span className="text-xs text-muted-foreground">
                  {selected.size > 0 ? `已选 ${selected.size}/${cases.length}` : "全选"}
                </span>
              </label>
              {selected.size > 0 && (
                <>
                  <Button
                    variant="link"
                    size="sm"
                    className="h-auto p-0 text-xs text-muted-foreground"
                    onClick={() => setSelected(new Set())}
                    disabled={batchRunning}
                  >
                    清空选择
                  </Button>
                  <div className="flex-1" />
                  <Button size="sm" onClick={runBatch} disabled={batchRunning}>
                    {batchRunning ? (
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                    ) : (
                      <Play className="mr-2 h-4 w-4" />
                    )}
                    批量执行({selected.size})
                  </Button>
                </>
              )}
            </div>
          )}

          {/* 用例卡片列表 */}
          {cases.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              该场景暂无用例,可通过 AI 助手生成
            </p>
          ) : (
            <div className="space-y-2">
              {cases.map((c) => {
                const isSelected = selected.has(c.id);
                const stepsCount = Array.isArray(c.steps) ? c.steps.length : 0;
                return (
                  <div
                    key={c.id}
                    className={cn(
                      "group rounded-lg border bg-background p-4 hover:shadow-lg transition-all",
                      "hover:border-primary/50",
                      isSelected && "border-primary bg-primary/5"
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      {/* 左:checkbox + title + meta */}
                      <div className="flex items-start gap-3 flex-1 min-w-0">
                        <Checkbox
                          checked={isSelected}
                          onCheckedChange={() => toggleOne(c.id)}
                          aria-label={`选择 ${c.case_no}`}
                          className="mt-1"
                        />
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 mb-2 flex-wrap">
                            <span className="font-mono text-xs text-muted-foreground">
                              {c.case_no}
                            </span>
                            <p className="text-sm font-semibold truncate group-hover:text-primary transition-colors">
                              {c.title}
                            </p>
                            <Badge
                              className={cn(
                                "text-xs shrink-0",
                                PRIORITY_BADGE[c.priority] ?? "bg-gray-500 text-white"
                              )}
                            >
                              {c.priority}
                            </Badge>
                            {c.is_scenario && (
                              <Badge
                                variant="outline"
                                className="border-purple-500 text-[10px] text-purple-700"
                              >
                                场景
                              </Badge>
                            )}
                            {c.endpoint_changed && (
                              <Badge
                                variant="outline"
                                className="border-orange-500 text-[10px] text-orange-700"
                                title="关联接口规格已变更"
                              >
                                接口已变更
                              </Badge>
                            )}
                            {c.script_stale && (
                              <Badge
                                variant="outline"
                                className="border-yellow-500 text-[10px] text-yellow-700"
                                title="用例已修改,脚本待更新"
                              >
                                脚本待更新
                              </Badge>
                            )}
                          </div>
                          <div className="flex items-center gap-3 text-xs text-muted-foreground flex-wrap">
                            {c.case_type && <span>{c.case_type}</span>}
                            {c.related_interface && (
                              <code className="rounded bg-muted px-1 py-0.5 font-mono text-[11px]">
                                {c.related_interface}
                              </code>
                            )}
                            {stepsCount > 0 && <span>{stepsCount} 个步骤</span>}
                            <span>
                              {API_CASE_STATUS_LABELS[c.status] ?? c.status}
                            </span>
                            {c.created_at && (
                              <span className="flex items-center gap-1">
                                <Clock className="h-3 w-3" />
                                {new Date(c.created_at).toLocaleString("zh-CN")}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>

                      {/* 右:操作按钮列(对齐 web 段落按钮风格;2026-11-15 去掉「采纳」:生成即可执行) */}
                      <div className="flex items-center gap-1 shrink-0">
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-blue-50 hover:text-blue-600"
                          title="查看用例详情"
                          onClick={() => setDetail(c)}
                        >
                          <Eye className="h-4 w-4" />
                          <span className="text-xs">查看</span>
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-emerald-50 hover:text-emerald-600"
                          title="执行测试"
                          disabled={!c.script_path || runningId === c.id || batchRunning}
                          onClick={() => runScript(c)}
                        >
                          {runningId === c.id ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <Play className="h-4 w-4" />
                          )}
                          <span className="text-xs">执行</span>
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-purple-50 hover:text-purple-600"
                          title="编辑脚本"
                          disabled={!c.script_path || scriptLoading === c.id}
                          onClick={() => openScriptInEditor(c)}
                        >
                          {scriptLoading === c.id ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <FileCode2 className="h-4 w-4" />
                          )}
                          <span className="text-xs">脚本</span>
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-amber-50 hover:text-amber-600"
                          title="重新生成脚本"
                          disabled={regeneratingId === c.id}
                          onClick={() => regenerateScript(c)}
                        >
                          {regeneratingId === c.id ? (
                            <Loader2 className="h-4 w-4 animate-spin" />
                          ) : (
                            <RefreshCw className="h-4 w-4" />
                          )}
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-sky-50 hover:text-sky-600"
                          title="编辑用例"
                          onClick={() => setEditing({ ...c })}
                        >
                          <Pencil className="h-4 w-4" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-red-50 hover:text-red-600"
                          title="删除"
                          onClick={() => setDeletingCase(c)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </>
      )}

      {/* 测试脚本 — 列表 + Monaco 编辑(对齐 web attachment 模式) */}
      {renderSection(
        "scripts",
        scriptCases.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            该场景暂无用例生成脚本;在上方「测试用例」区可重新生成。
          </p>
        ) : (
          <div className="space-y-2">
            {scriptCases.map((c) => (
              <div
                key={c.id}
                className="group rounded-lg border bg-background p-4 hover:shadow-lg transition-all hover:border-primary/50"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 mb-2 flex-wrap">
                      <span className="font-mono text-xs text-muted-foreground">
                        {c.case_no}
                      </span>
                      <p className="text-sm font-semibold truncate group-hover:text-primary transition-colors">
                        {c.title}
                      </p>
                      <Badge
                        className={cn(
                          "text-xs shrink-0",
                          PRIORITY_BADGE[c.priority] ?? "bg-gray-500 text-white"
                        )}
                      >
                        {c.priority}
                      </Badge>
                      {c.script_stale && (
                        <Badge
                          variant="outline"
                          className="border-yellow-500 text-[10px] text-yellow-700"
                        >
                          脚本待更新
                        </Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-3 text-xs text-muted-foreground">
                      <code className="rounded bg-muted px-1.5 py-0.5 font-mono truncate">
                        {c.script_path}
                      </code>
                    </div>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-9 px-3 gap-2 hover:bg-blue-50 hover:text-blue-600"
                      title="编辑脚本"
                      disabled={scriptLoading === c.id}
                      onClick={() => openScriptInEditor(c)}
                    >
                      {scriptLoading === c.id ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Pencil className="h-4 w-4" />
                      )}
                      <span className="text-xs">编辑</span>
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-9 px-3 gap-2 hover:bg-green-50 hover:text-green-600"
                      title="执行测试"
                      disabled={runningId === c.id || batchRunning}
                      onClick={() => runScript(c)}
                    >
                      {runningId === c.id ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Play className="h-4 w-4" />
                      )}
                      <span className="text-xs">执行</span>
                    </Button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )
      )}

      {/* 用例详情 Dialog */}
      <Dialog open={!!detail} onOpenChange={(open) => !open && setDetail(null)}>
        <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <span className="font-mono text-sm">{detail?.case_no}</span>
              {detail?.is_scenario && (
                <Badge variant="outline" className="border-purple-500 text-purple-700">
                  场景
                </Badge>
              )}
            </DialogTitle>
          </DialogHeader>
          {detail && (
            <div className="space-y-3 text-sm">
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">测试目的</div>
                <p>{detail.title}</p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    用例类型
                  </div>
                  <p>{detail.case_type}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">优先级</div>
                  <p>{detail.priority}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    模块 / 二级菜单
                  </div>
                  <p>
                    {detail.module || "-"} / {detail.sub_module || "-"}
                  </p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    测试场景
                  </div>
                  <p>{detail.scenario || "-"}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    关联接口
                  </div>
                  <p className="font-mono text-xs">{detail.related_interface || "-"}</p>
                </div>
              </div>
              {detail.preconditions && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    前置条件
                  </div>
                  <p className="whitespace-pre-wrap">{detail.preconditions}</p>
                </div>
              )}
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">
                  测试步骤({(detail.steps || []).length} 步)
                </div>
                <div className="space-y-1.5">
                  {(detail.steps || []).map((s, i) => (
                    <div key={i} className="rounded border p-2">
                      <div className="font-mono text-xs">
                        {i + 1}. {s.action}
                      </div>
                      {s.expected && (
                        <div className="mt-1 text-xs text-muted-foreground">
                          预期:{s.expected}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
              {detail.expected_result && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    预期结果
                  </div>
                  <p className="whitespace-pre-wrap">{detail.expected_result}</p>
                </div>
              )}
              {detail.test_data && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    测试数据
                  </div>
                  <p className="whitespace-pre-wrap font-mono text-xs">{detail.test_data}</p>
                </div>
              )}
              {detail.remarks && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">备注</div>
                  <p className="whitespace-pre-wrap text-xs">{detail.remarks}</p>
                </div>
              )}
              {detail.script_path && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">脚本</div>
                  <p className="font-mono text-xs">{detail.script_path}</p>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 用例编辑 Dialog(同 APIScenarioCasesPanel) */}
      <Dialog open={!!editing} onOpenChange={(open) => !open && setEditing(null)}>
        <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>编辑用例 {editing?.case_no}</DialogTitle>
          </DialogHeader>
          {editing && (
            <div className="space-y-3 text-sm">
              <div>
                <Label className="text-xs">测试目的</Label>
                <Input
                  value={editing.title}
                  onChange={(e) =>
                    setEditing((p) => (p ? { ...p, title: e.target.value } : p))
                  }
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label className="text-xs">用例类型</Label>
                  <Select
                    value={editing.case_type}
                    onValueChange={(v) => setEditing((p) => (p ? { ...p, case_type: v } : p))}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {API_CASE_TYPES.map((t) => (
                        <SelectItem key={t} value={t}>
                          {t}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <Label className="text-xs">优先级</Label>
                  <Select
                    value={editing.priority}
                    onValueChange={(v) => setEditing((p) => (p ? { ...p, priority: v } : p))}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {API_PRIORITIES.map((p) => (
                        <SelectItem key={p} value={p}>
                          {p}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <Label className="text-xs">所属模块</Label>
                  <Input
                    value={editing.module ?? ""}
                    onChange={(e) =>
                      setEditing((p) => (p ? { ...p, module: e.target.value } : p))
                    }
                  />
                </div>
                <div>
                  <Label className="text-xs">二级菜单</Label>
                  <Input
                    value={editing.sub_module ?? ""}
                    onChange={(e) =>
                      setEditing((p) => (p ? { ...p, sub_module: e.target.value } : p))
                    }
                  />
                </div>
                <div>
                  <Label className="text-xs">测试场景</Label>
                  <Input
                    placeholder="如 登录场景"
                    value={editing.scenario ?? ""}
                    onChange={(e) =>
                      setEditing((p) => (p ? { ...p, scenario: e.target.value } : p))
                    }
                  />
                </div>
                <div>
                  <Label className="text-xs">功能点</Label>
                  <Input
                    value={editing.feature_point ?? ""}
                    onChange={(e) =>
                      setEditing((p) => (p ? { ...p, feature_point: e.target.value } : p))
                    }
                  />
                </div>
                <div>
                  <Label className="text-xs">状态</Label>
                  <Select
                    value={editing.status}
                    onValueChange={(v) => setEditing((p) => (p ? { ...p, status: v } : p))}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {Object.entries(API_CASE_STATUS_LABELS).map(([k, v]) => (
                        <SelectItem key={k} value={k}>
                          {v}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div>
                <Label className="text-xs">前置条件</Label>
                <Textarea
                  rows={2}
                  value={editing.preconditions ?? ""}
                  onChange={(e) =>
                    setEditing((p) => (p ? { ...p, preconditions: e.target.value } : p))
                  }
                />
              </div>
              <div>
                <Label className="text-xs">测试步骤(<kbd>{(editing.steps || []).length}</kbd>) —
                  编辑步骤请用「API 用例管理」页</Label>
              </div>
              <div>
                <Label className="text-xs">预期结果</Label>
                <Textarea
                  rows={2}
                  value={editing.expected_result ?? ""}
                  onChange={(e) =>
                    setEditing((p) => (p ? { ...p, expected_result: e.target.value } : p))
                  }
                />
              </div>
              <div>
                <Label className="text-xs">测试数据</Label>
                <Textarea
                  rows={2}
                  value={editing.test_data ?? ""}
                  onChange={(e) =>
                    setEditing((p) => (p ? { ...p, test_data: e.target.value } : p))
                  }
                />
              </div>
              <div>
                <Label className="text-xs">关联接口</Label>
                <Input
                  value={editing.related_interface ?? ""}
                  onChange={(e) =>
                    setEditing((p) =>
                      p ? { ...p, related_interface: e.target.value } : p
                    )
                  }
                />
              </div>
              <div>
                <Label className="text-xs">备注</Label>
                <Textarea
                  rows={2}
                  value={editing.remarks ?? ""}
                  onChange={(e) =>
                    setEditing((p) => (p ? { ...p, remarks: e.target.value } : p))
                  }
                />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" onClick={() => setEditing(null)}>
                  取消
                </Button>
                <Button onClick={saveEdit} disabled={saving || !editing.title.trim()}>
                  {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  保存
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 删除用例确认 */}
      <ConfirmDeleteDialog
        open={!!deletingCase}
        onOpenChange={(v) => {
          if (!v) setDeletingCase(null);
        }}
        title="删除用例"
        description={
          deletingCase
            ? `确认删除用例 ${deletingCase.case_no}「${deletingCase.title}」?该操作不可撤销。`
            : undefined
        }
        targetLabel={deletingCase ? `${deletingCase.case_no} ${deletingCase.title}` : undefined}
        onConfirm={handleConfirmDeleteCase}
        busy={deleteBusy}
      />

      {/* Monaco 脚本编辑器 — 完全对齐 web EnhancedTestArtifactsPanel 的弹窗样式 */}
      {editScript && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
          <div className="bg-background rounded-xl shadow-2xl w-full max-w-7xl h-[90vh] flex flex-col border-2 border-border">
            {/* 头部 */}
            <div
              className={cn(
                "flex items-center justify-between px-6 py-4 border-b shrink-0",
                "bg-gradient-to-r from-purple-50/50 to-blue-50/50 dark:from-purple-950/20 dark:to-blue-950/20"
              )}
            >
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg bg-purple-100 dark:bg-purple-900">
                  <Code className="h-5 w-5 text-purple-600 dark:text-purple-400" />
                </div>
                <div>
                  <h3 className="text-lg font-bold">编辑测试脚本</h3>
                  <p className="text-sm text-muted-foreground flex items-center gap-2">
                    <span className="font-mono text-xs">{editScript.case.case_no}</span>
                    <span className="truncate max-w-lg">{editScript.case.title}</span>
                    {editScript.case.script_stale && (
                      <Badge
                        variant="outline"
                        className="text-xs border-yellow-500 text-yellow-700"
                      >
                        待更新
                      </Badge>
                    )}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    openScriptInEditor(editScript.case);
                    setExecutionResult({ status: null, output: "" });
                    toast.success("已重置为服务端最新内容");
                  }}
                  disabled={scriptLoading === editScript.case.id || scriptSaving || runningId === editScript.case.id}
                  className="gap-2"
                >
                  <RefreshCw className="h-4 w-4" />
                  重置
                </Button>
                <Button
                  variant="default"
                  size="sm"
                  onClick={saveScript}
                  disabled={scriptSaving || runningId === editScript.case.id}
                  className="gap-2"
                >
                  {scriptSaving ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Save className="h-4 w-4" />
                  )}
                  保存
                </Button>
                <Button
                  variant="default"
                  size="sm"
                  onClick={() => runScript()}
                  disabled={runningId === editScript.case.id || scriptSaving}
                  className="gap-2 bg-gradient-to-r from-green-600 to-emerald-600 hover:from-green-700 hover:to-emerald-700"
                >
                  {runningId === editScript.case.id ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Play className="h-4 w-4" />
                  )}
                  执行测试
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => {
                    setEditScript(null);
                    setExecutionResult({ status: null, output: "" });
                  }}
                  disabled={scriptSaving || runningId === editScript.case.id}
                  className="hover:bg-red-50 hover:text-red-600"
                >
                  <XCircle className="h-5 w-5" />
                </Button>
              </div>
            </div>

            {/* 主内容区:编辑器 + 执行结果面板 */}
            <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
              {/* 编辑器 */}
              <div
                className={cn(
                  "flex-1 min-h-0 overflow-hidden bg-background relative border-r",
                  executionResult.status && "lg:w-1/2"
                )}
              >
                <div className="h-full w-full">
                  <MonacoCodeEditor
                    key={`script-${editScript.case.id}`}
                    value={editScript.content}
                    onChange={(v) =>
                      setEditScript((p) => (p ? { ...p, content: v } : p))
                    }
                    language="python"
                    readOnly={scriptSaving || runningId === editScript.case.id}
                    height="100%"
                    minimap={true}
                    fontSize={14}
                    onSave={saveScript}
                  />
                </div>
              </div>

              {/* 执行结果 */}
              {executionResult.status && (
                <div
                  className={cn(
                    "flex-1 min-h-0 flex flex-col bg-slate-50 dark:bg-slate-950",
                    "lg:w-1/2"
                  )}
                >
                  <div
                    className={cn(
                      "px-4 py-3 border-b flex items-center justify-between",
                      executionResult.status === "success" &&
                        "bg-green-50 dark:bg-green-950/20 border-green-200",
                      executionResult.status === "error" &&
                        "bg-red-50 dark:bg-red-950/20 border-red-200",
                      executionResult.status === "running" &&
                        "bg-blue-50 dark:bg-blue-950/20 border-blue-200"
                    )}
                  >
                    <div className="flex items-center gap-2">
                      <Terminal
                        className={cn(
                          "h-4 w-4",
                          executionResult.status === "success" && "text-green-600",
                          executionResult.status === "error" && "text-red-600",
                          executionResult.status === "running" && "text-blue-600"
                        )}
                      />
                      <span className="font-semibold text-sm">
                        {executionResult.status === "success" && "执行成功"}
                        {executionResult.status === "error" && "执行失败"}
                        {executionResult.status === "running" && "执行中..."}
                      </span>
                      {executionResult.duration !== undefined && (
                        <Badge variant="outline" className="text-xs">
                          {executionResult.duration.toFixed(2)}s
                        </Badge>
                      )}
                      {executionResult.runResult && (
                        <Badge variant="outline" className="text-xs">
                          {executionResult.runResult.passed}/{executionResult.runResult.total}{" "}
                          通过
                        </Badge>
                      )}
                    </div>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setExecutionResult({ status: null, output: "" })}
                      className="h-7 px-2"
                    >
                      <XCircle className="h-4 w-4" />
                    </Button>
                  </div>
                  <ScrollArea className="flex-1 p-4">
                    <pre
                      className={cn(
                        "text-xs font-mono whitespace-pre-wrap",
                        executionResult.status === "success" &&
                          "text-green-800 dark:text-green-200",
                        executionResult.status === "error" &&
                          "text-red-800 dark:text-red-200",
                        executionResult.status === "running" &&
                          "text-blue-800 dark:text-blue-200"
                      )}
                    >
                      {executionResult.output}
                    </pre>
                  </ScrollArea>
                </div>
              )}
            </div>

            {/* 底部状态栏 */}
            <div className="px-6 py-3 border-t bg-muted/30 shrink-0 flex items-center justify-between">
              <div className="flex items-center gap-4 text-xs text-muted-foreground">
                <div className="flex items-center gap-1">
                  <FileCode2 className="h-3 w-3" />
                  <span>Python (pytest)</span>
                </div>
                <div className="flex items-center gap-1">
                  <Plug className="h-3 w-3" />
                  <span className="font-mono truncate max-w-md">
                    {editScript.case.script_path}
                  </span>
                </div>
                {editScript.case.created_at && (
                  <div className="flex items-center gap-1">
                    <Clock className="h-3 w-3" />
                    <span>
                      创建于 {new Date(editScript.case.created_at).toLocaleString("zh-CN")}
                    </span>
                  </div>
                )}
              </div>
              <div className="text-xs text-muted-foreground">
                <span>按 Ctrl+S 保存 • 点击"执行测试"运行 pytest</span>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 全局执行结果(从列表点执行时也用同一个面板,只是不开 Monaco) */}
      {!editScript && executionResult.status && (
        <div className="fixed bottom-4 right-4 z-40 w-[480px] max-w-[90vw] bg-background border-2 rounded-lg shadow-xl">
          <div
            className={cn(
              "px-4 py-2 border-b flex items-center justify-between",
              executionResult.status === "success" &&
                "bg-green-50 dark:bg-green-950/20 border-green-200",
              executionResult.status === "error" &&
                "bg-red-50 dark:bg-red-950/20 border-red-200",
              executionResult.status === "running" &&
                "bg-blue-50 dark:bg-blue-950/20 border-blue-200"
            )}
          >
            <div className="flex items-center gap-2">
              <Terminal
                className={cn(
                  "h-4 w-4",
                  executionResult.status === "success" && "text-green-600",
                  executionResult.status === "error" && "text-red-600",
                  executionResult.status === "running" && "text-blue-600"
                )}
              />
              <span className="font-semibold text-sm">
                {executionResult.status === "success" && "执行成功"}
                {executionResult.status === "error" && "执行失败"}
                {executionResult.status === "running" && "执行中..."}
              </span>
              {executionResult.duration !== undefined && (
                <Badge variant="outline" className="text-xs">
                  {executionResult.duration.toFixed(2)}s
                </Badge>
              )}
            </div>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setExecutionResult({ status: null, output: "" })}
              className="h-6 px-2"
            >
              <XCircle className="h-4 w-4" />
            </Button>
          </div>
          <ScrollArea className="max-h-72 p-3">
            <pre
              className={cn(
                "text-xs font-mono whitespace-pre-wrap",
                executionResult.status === "success" &&
                  "text-green-800 dark:text-green-200",
                executionResult.status === "error" && "text-red-800 dark:text-red-200",
                executionResult.status === "running" && "text-blue-800 dark:text-blue-200"
              )}
            >
              {executionResult.output}
            </pre>
          </ScrollArea>
        </div>
      )}
    </div>
  );
}
