/**
 * API 场景用例面板
 *
 * 场景详情区:该场景下的用例表格(承接原用例库页的 执行/脚本/重新生成/编辑/删除 + 批量执行),
 * 数据按 api_cases.scenario = 场景名过滤
 */
"use client";

import * as React from "react";
import {
  PlayCircle,
  FileCode2,
  Pencil,
  Trash2,
  RefreshCw,
  Loader2,
  AlertTriangle,
  CheckCircle2,
  XCircle,
  Plus,
  Circle,
  MinusCircle,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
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
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { toast } from "sonner";
import {
  apiCaseGenApi,
  API_CASE_STATUS_LABELS,
  API_CASE_TYPES,
  API_PRIORITIES,
  type APICase,
  type RunResult,
} from "@/features/testlab/legacy/lib/api/api-case-gen";

const PRIORITY_COLORS: Record<string, string> = {
  P0: "border-red-500 text-red-700",
  P1: "border-orange-500 text-orange-700",
  P2: "border-blue-500 text-blue-700",
  P3: "border-gray-400 text-gray-600",
};

interface BatchRow {
  id: string;
  case_no: string;
  state: "pending" | "running" | "passed" | "failed" | "error" | "skipped";
  message?: string;
}

interface APIScenarioCasesPanelProps {
  projectId: string;
  /** 场景名(api_cases.scenario 关联键) */
  scenarioName: string;
  /** 用例数/脚本数发生变化后回调,刷新上层场景统计 */
  onChanged?: () => void;
}

export function APIScenarioCasesPanel({
  projectId,
  scenarioName,
  onChanged,
}: APIScenarioCasesPanelProps) {
  const [items, setItems] = React.useState<APICase[]>([]);
  const [total, setTotal] = React.useState(0);
  const [page, setPage] = React.useState(1);
  const [pageSize] = React.useState(50);
  const [loading, setLoading] = React.useState(true);

  const [detail, setDetail] = React.useState<APICase | null>(null);
  const [editing, setEditing] = React.useState<APICase | null>(null);
  const [saving, setSaving] = React.useState(false);

  const [scriptView, setScriptView] = React.useState<{ path: string; content: string } | null>(null);
  const [scriptLoading, setScriptLoading] = React.useState<string | null>(null);

  const [runningId, setRunningId] = React.useState<string | null>(null);
  const [runResult, setRunResult] = React.useState<(RunResult & { case_no?: string | null }) | null>(null);
  const [regeneratingId, setRegeneratingId] = React.useState<string | null>(null);

  const [deletingCase, setDeletingCase] = React.useState<APICase | null>(null);
  const [deleteBusy, setDeleteBusy] = React.useState(false);

  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [batchRunning, setBatchRunning] = React.useState(false);
  const [batchProgress, setBatchProgress] = React.useState<BatchRow[] | null>(null);
  const batchCancelRef = React.useRef(false);
  const caseCache = React.useRef(new Map<string, APICase>());

  const load = React.useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await apiCaseGenApi.listCases(projectId, {
        p: page,
        page_size: pageSize,
        scenario: scenarioName,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (e) {
      toast.error("加载场景用例失败: " + (e as Error).message);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [projectId, scenarioName, page, pageSize]);

  // 场景切换重置
  React.useEffect(() => {
    setPage(1);
    setSelected(new Set());
  }, [scenarioName]);

  React.useEffect(() => {
    load();
  }, [load]);

  React.useEffect(() => {
    items.forEach((i) => caseCache.current.set(i.id, i));
  }, [items]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  const mutateDone = () => {
    load(true);
    onChanged?.();
  };

  const openScript = async (item: APICase) => {
    setScriptLoading(item.id);
    try {
      const res = await apiCaseGenApi.getScript(projectId, item.id);
      setScriptView({ path: res.script_path, content: res.content });
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setScriptLoading(null);
    }
  };

  const runCase = async (item: APICase) => {
    setRunningId(item.id);
    try {
      const res = await apiCaseGenApi.runCase(projectId, item.id);
      setRunResult({ ...res, case_no: item.case_no });
      if (res.status === "completed") toast.success(`${item.case_no} 执行通过(${res.passed}/${res.total})`);
      else toast.error(`${item.case_no} 执行未通过(${res.failed} 失败)`);
    } catch (e) {
      toast.error("执行失败: " + (e as Error).message);
    } finally {
      setRunningId(null);
    }
  };

  const regenerateScript = async (item: APICase) => {
    setRegeneratingId(item.id);
    try {
      await apiCaseGenApi.regenerateScript(projectId, item.id);
      toast.success(`${item.case_no} 脚本已重新生成`);
      mutateDone();
    } catch (e) {
      toast.error("重新生成失败: " + (e as Error).message);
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
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setDeleteBusy(false);
    }
  };

  const adoptCase = async (item: APICase) => {
    try {
      await apiCaseGenApi.updateCase(projectId, item.id, { status: "adopted" });
      toast.success(`${item.case_no} 已采纳`);
      mutateDone();
    } catch (e) {
      toast.error("采纳失败: " + (e as Error).message);
    }
  };

  const adoptBatch = async () => {
    const targets = items.filter((i) => selected.has(i.id) && i.status !== "adopted");
    if (targets.length === 0) {
      toast.info("所选均已是「已采纳」");
      return;
    }
    setBatchRunning(true);
    let ok = 0;
    try {
      for (const t of targets) {
        try {
          await apiCaseGenApi.updateCase(projectId, t.id, { status: "adopted" });
          ok += 1;
        } catch {
          // 单条失败继续抓剩下的
        }
      }
      if (ok === targets.length) toast.success(`已采纳 ${ok} 条`);
      else toast.error(`采纳 ${ok}/${targets.length} 条成功`);
      mutateDone();
    } finally {
      setBatchRunning(false);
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
    } catch (e) {
      toast.error("保存失败: " + (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  // ---------- 批量执行 ----------

  const pageIds = items.map((i) => i.id);
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const somePageSelected = pageIds.some((id) => selected.has(id));

  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const togglePageSelection = () => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allPageSelected) pageIds.forEach((id) => next.delete(id));
      else pageIds.forEach((id) => next.add(id));
      return next;
    });
  };

  const patchBatchRow = (index: number, patch: Partial<BatchRow>) => {
    setBatchProgress((prev) =>
      prev ? prev.map((row, j) => (j === index ? { ...row, ...patch } : row)) : prev
    );
  };

  const runBatch = async () => {
    const queue = Array.from(selected).map((id) => {
      const c = caseCache.current.get(id);
      return { id, case_no: c?.case_no ?? id.slice(0, 8), hasScript: !!c?.script_path };
    });
    if (queue.length === 0) return;
    batchCancelRef.current = false;
    setBatchProgress(queue.map((q) => ({ id: q.id, case_no: q.case_no, state: "pending" })));
    setBatchRunning(true);
    let passed = 0;
    let failed = 0;
    let skipped = 0;
    for (let i = 0; i < queue.length; i++) {
      if (batchCancelRef.current) break;
      const q = queue[i];
      if (!q.hasScript) {
        skipped++;
        patchBatchRow(i, { state: "skipped", message: "无脚本" });
        continue;
      }
      patchBatchRow(i, { state: "running" });
      try {
        const res = await apiCaseGenApi.runCase(projectId, q.id);
        const ok = res.status === "completed";
        if (ok) passed++;
        else failed++;
        patchBatchRow(i, {
          state: ok ? "passed" : "failed",
          message: `${res.passed}/${res.total} 通过`,
        });
      } catch (e) {
        failed++;
        patchBatchRow(i, { state: "error", message: (e as Error).message });
      }
    }
    setBatchRunning(false);
    if (batchCancelRef.current) toast.info("已取消剩余用例");
    toast.success(`批量执行完成:${passed} 通过 / ${failed} 未通过 / ${skipped} 跳过`);
  };

  const batchDoneCount = (batchProgress ?? []).filter(
    (r) => r.state !== "pending" && r.state !== "running"
  ).length;

  const changedCount = items.filter((i) => i.endpoint_changed).length;

  return (
    <div className="space-y-3">
      {changedCount > 0 && (
        <div className="flex items-center gap-2 rounded-md border border-orange-300 bg-orange-50 px-3 py-2 text-sm text-orange-800">
          <AlertTriangle className="h-4 w-4" />
          本场景有 {changedCount} 条用例关联的接口规格已变更,建议重新生成脚本
        </div>
      )}

      {/* 批量操作栏 */}
      {selected.size > 0 && (
        <div className="flex items-center gap-3 rounded-md border bg-muted/40 px-3 py-2 text-sm">
          <span>
            已选 <span className="font-medium">{selected.size}</span> 条
          </span>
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
          <Button
            variant="outline"
            size="sm"
            onClick={adoptBatch}
            disabled={batchRunning}
          >
            <CheckCircle2 className="mr-2 h-4 w-4" />
            批量采纳
          </Button>
          <Button size="sm" onClick={runBatch} disabled={batchRunning}>
            {batchRunning ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <PlayCircle className="mr-2 h-4 w-4" />
            )}
            批量执行({selected.size})
          </Button>
        </div>
      )}

      {/* 表格 */}
      <div className="rounded-lg border bg-card">
        {loading ? (
          <div className="flex items-center justify-center py-16">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        ) : items.length === 0 ? (
          <div className="py-16 text-center text-sm text-muted-foreground">
            该场景暂无用例,可通过 AI 助手生成
          </div>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                <th className="w-10 px-3 py-2">
                  <Checkbox
                    checked={allPageSelected ? true : somePageSelected ? "indeterminate" : false}
                    onCheckedChange={togglePageSelection}
                    aria-label="全选本页"
                  />
                </th>
                <th className="px-3 py-2 font-medium">编号</th>
                <th className="px-3 py-2 font-medium">测试目的</th>
                <th className="px-3 py-2 font-medium">类型</th>
                <th className="px-3 py-2 font-medium">优先级</th>
                <th className="px-3 py-2 font-medium">关联接口</th>
                <th className="px-3 py-2 font-medium">状态</th>
                <th className="px-3 py-2 font-medium">标记</th>
                <th className="px-3 py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {items.map((item) => (
                <tr
                  key={item.id}
                  className={`hover:bg-muted/40 ${selected.has(item.id) ? "bg-muted/30" : ""}`}
                >
                  <td className="px-3 py-2">
                    <Checkbox
                      checked={selected.has(item.id)}
                      onCheckedChange={() => toggleSelect(item.id)}
                      aria-label={`选择 ${item.case_no}`}
                    />
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">{item.case_no}</td>
                  <td
                    className="max-w-64 cursor-pointer truncate px-3 py-2 hover:text-primary"
                    title={item.title}
                    onClick={() => setDetail(item)}
                  >
                    <span className="flex items-center gap-1.5">
                      {item.is_scenario && (
                        <Badge variant="outline" className="border-purple-500 text-[10px] text-purple-700">
                          场景
                        </Badge>
                      )}
                      <span className="truncate">{item.title}</span>
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-xs">{item.case_type}</td>
                  <td className="px-3 py-2">
                    <Badge variant="outline" className={`text-xs ${PRIORITY_COLORS[item.priority] ?? ""}`}>
                      {item.priority}
                    </Badge>
                  </td>
                  <td className="max-w-44 truncate px-3 py-2 font-mono text-xs text-muted-foreground" title={item.related_interface ?? ""}>
                    {item.related_interface}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-xs">
                    {API_CASE_STATUS_LABELS[item.status] ?? item.status}
                  </td>
                  <td className="px-3 py-2">
                    <div className="flex flex-wrap gap-1">
                      {item.endpoint_changed && (
                        <Badge variant="outline" className="border-orange-500 text-[10px] text-orange-700" title="关联接口规格已变更">
                          接口已变更
                        </Badge>
                      )}
                      {item.script_stale && (
                        <Badge variant="outline" className="border-yellow-500 text-[10px] text-yellow-700" title="用例已修改,脚本待更新">
                          脚本待更新
                        </Badge>
                      )}
                    </div>
                  </td>
                  <td className="px-3 py-2">
                    <div className="flex items-center justify-end gap-1">
                      {item.status !== "adopted" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-7 w-7 p-0 text-green-600 hover:text-green-700"
                          title="采纳该用例"
                          disabled={batchRunning}
                          onClick={() => adoptCase(item)}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        title="执行脚本"
                        disabled={!item.script_path || runningId === item.id || batchRunning}
                        onClick={() => runCase(item)}
                      >
                        {runningId === item.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <PlayCircle className="h-3.5 w-3.5" />
                        )}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        title="查看脚本"
                        disabled={!item.script_path || scriptLoading === item.id}
                        onClick={() => openScript(item)}
                      >
                        {scriptLoading === item.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <FileCode2 className="h-3.5 w-3.5" />
                        )}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        title="重新生成脚本"
                        disabled={regeneratingId === item.id}
                        onClick={() => regenerateScript(item)}
                      >
                        {regeneratingId === item.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RefreshCw className="h-3.5 w-3.5" />
                        )}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0"
                        title="编辑"
                        onClick={() => setEditing({ ...item })}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 w-7 p-0 text-red-600 hover:text-red-700"
                        title="删除"
                        onClick={() => setDeletingCase(item)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* 分页 */}
      {total > pageSize && (
        <div className="flex items-center justify-between text-sm text-muted-foreground">
          <span>
            共 {total} 条 · 第 {page}/{totalPages} 页
          </span>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
              上一页
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => p + 1)}
            >
              下一页
            </Button>
          </div>
        </div>
      )}

      {/* 批量执行进度 */}
      <Dialog
        open={!!batchProgress}
        onOpenChange={(open) => {
          if (!open && !batchRunning) setBatchProgress(null);
        }}
      >
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle>
              批量执行({batchDoneCount}/{batchProgress?.length ?? 0})
            </DialogTitle>
          </DialogHeader>
          <div className="max-h-80 divide-y overflow-y-auto rounded border">
            {(batchProgress ?? []).map((row) => (
              <div key={row.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                {row.state === "pending" && <Circle className="h-4 w-4 text-muted-foreground" />}
                {row.state === "running" && <Loader2 className="h-4 w-4 animate-spin text-blue-500" />}
                {row.state === "passed" && <CheckCircle2 className="h-4 w-4 text-green-500" />}
                {row.state === "failed" && <XCircle className="h-4 w-4 text-orange-500" />}
                {row.state === "error" && <XCircle className="h-4 w-4 text-red-500" />}
                {row.state === "skipped" && <MinusCircle className="h-4 w-4 text-gray-400" />}
                <span className="font-mono text-xs">{row.case_no}</span>
                <span className="flex-1 truncate text-xs text-muted-foreground" title={row.message}>
                  {row.message ?? (row.state === "pending" ? "等待执行" : row.state === "running" ? "执行中…" : "")}
                </span>
              </div>
            ))}
          </div>
          <div className="flex justify-end gap-2">
            {batchRunning ? (
              <Button variant="destructive" size="sm" onClick={() => (batchCancelRef.current = true)}>
                取消剩余
              </Button>
            ) : (
              <Button size="sm" onClick={() => setBatchProgress(null)}>
                关闭
              </Button>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* 详情 */}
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
                  <div className="mb-1 text-xs font-medium text-muted-foreground">用例类型</div>
                  <p>{detail.case_type}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">优先级</div>
                  <p>{detail.priority}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">模块 / 二级菜单</div>
                  <p>
                    {detail.module || "-"} / {detail.sub_module || "-"}
                  </p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">测试场景</div>
                  <p>{detail.scenario || "-"}</p>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">关联接口</div>
                  <p className="font-mono text-xs">{detail.related_interface || "-"}</p>
                </div>
              </div>
              {detail.preconditions && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">前置条件</div>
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
                      {s.expected && <div className="mt-1 text-xs text-muted-foreground">预期:{s.expected}</div>}
                    </div>
                  ))}
                </div>
              </div>
              {detail.expected_result && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">预期结果</div>
                  <p className="whitespace-pre-wrap">{detail.expected_result}</p>
                </div>
              )}
              {detail.test_data && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">测试数据</div>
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

      {/* 脚本查看 */}
      <Dialog open={!!scriptView} onOpenChange={(open) => !open && setScriptView(null)}>
        <DialogContent className="max-h-[85vh] max-w-3xl overflow-hidden">
          <DialogHeader>
            <DialogTitle className="font-mono text-sm">{scriptView?.path}</DialogTitle>
          </DialogHeader>
          <pre className="max-h-[65vh] overflow-auto rounded bg-muted p-3 text-xs leading-relaxed">
            <code>{scriptView?.content}</code>
          </pre>
        </DialogContent>
      </Dialog>

      {/* 执行结果 */}
      <Dialog open={!!runResult} onOpenChange={(open) => !open && setRunResult(null)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {runResult?.status === "completed" ? (
                <CheckCircle2 className="h-5 w-5 text-green-500" />
              ) : (
                <XCircle className="h-5 w-5 text-red-500" />
              )}
              执行结果 · {runResult?.case_no}({runResult?.identifier})
            </DialogTitle>
          </DialogHeader>
          {runResult && (
            <div className="space-y-3 text-sm">
              <div className="flex items-center gap-4">
                <span className="text-green-600">{runResult.passed} 通过</span>
                <span className="text-red-600">{runResult.failed} 失败</span>
                <span className="text-muted-foreground">{runResult.skipped} 跳过</span>
                <span className="text-muted-foreground">共 {runResult.total}</span>
                <span className="text-muted-foreground">{Math.round(runResult.duration_ms / 1000)}s</span>
              </div>
              {runResult.output_tail && (
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">输出尾部</div>
                  <pre className="max-h-64 overflow-auto rounded bg-muted p-3 text-xs">
                    {runResult.output_tail}
                  </pre>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 编辑 */}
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
                  onChange={(e) => setEditing((p) => (p ? { ...p, title: e.target.value } : p))}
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
                    onChange={(e) => setEditing((p) => (p ? { ...p, module: e.target.value } : p))}
                  />
                </div>
                <div>
                  <Label className="text-xs">二级菜单</Label>
                  <Input
                    value={editing.sub_module ?? ""}
                    onChange={(e) => setEditing((p) => (p ? { ...p, sub_module: e.target.value } : p))}
                  />
                </div>
                <div>
                  <Label className="text-xs">测试场景</Label>
                  <Input
                    placeholder="如 登录场景"
                    value={editing.scenario ?? ""}
                    onChange={(e) => setEditing((p) => (p ? { ...p, scenario: e.target.value } : p))}
                  />
                </div>
                <div>
                  <Label className="text-xs">功能点</Label>
                  <Input
                    value={editing.feature_point ?? ""}
                    onChange={(e) => setEditing((p) => (p ? { ...p, feature_point: e.target.value } : p))}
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
                  onChange={(e) => setEditing((p) => (p ? { ...p, preconditions: e.target.value } : p))}
                />
              </div>
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <Label className="text-xs">测试步骤</Label>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-6 text-xs"
                    onClick={() =>
                      setEditing((p) =>
                        p ? { ...p, steps: [...(p.steps || []), { action: "", expected: "" }] } : p
                      )
                    }
                  >
                    <Plus className="mr-1 h-3 w-3" />
                    加步骤
                  </Button>
                </div>
                <div className="space-y-2">
                  {(editing.steps || []).map((step, i) => (
                    <div key={i} className="flex items-start gap-2">
                      <span className="mt-2 w-5 text-xs text-muted-foreground">{i + 1}.</span>
                      <div className="flex-1 space-y-1">
                        <Input
                          placeholder="操作,如 GET /api/users/1"
                          value={step.action}
                          onChange={(e) =>
                            setEditing((p) => {
                              if (!p) return p;
                              const steps = [...(p.steps || [])];
                              steps[i] = { ...steps[i], action: e.target.value };
                              return { ...p, steps };
                            })
                          }
                        />
                        <Input
                          placeholder="预期,如 状态码 200"
                          value={step.expected}
                          onChange={(e) =>
                            setEditing((p) => {
                              if (!p) return p;
                              const steps = [...(p.steps || [])];
                              steps[i] = { ...steps[i], expected: e.target.value };
                              return { ...p, steps };
                            })
                          }
                        />
                      </div>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="mt-1 h-7 w-7 p-0"
                        disabled={(editing.steps || []).length <= 1}
                        onClick={() =>
                          setEditing((p) =>
                            p ? { ...p, steps: (p.steps || []).filter((_, j) => j !== i) } : p
                          )
                        }
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <Label className="text-xs">预期结果</Label>
                <Textarea
                  rows={2}
                  value={editing.expected_result ?? ""}
                  onChange={(e) => setEditing((p) => (p ? { ...p, expected_result: e.target.value } : p))}
                />
              </div>
              <div>
                <Label className="text-xs">测试数据</Label>
                <Textarea
                  rows={2}
                  value={editing.test_data ?? ""}
                  onChange={(e) => setEditing((p) => (p ? { ...p, test_data: e.target.value } : p))}
                />
              </div>
              <div>
                <Label className="text-xs">关联接口</Label>
                <Input
                  value={editing.related_interface ?? ""}
                  onChange={(e) => setEditing((p) => (p ? { ...p, related_interface: e.target.value } : p))}
                />
              </div>
              <div>
                <Label className="text-xs">备注</Label>
                <Textarea
                  rows={2}
                  value={editing.remarks ?? ""}
                  onChange={(e) => setEditing((p) => (p ? { ...p, remarks: e.target.value } : p))}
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

      <ConfirmDeleteDialog
        open={!!deletingCase}
        onOpenChange={(v) => { if (!v) setDeletingCase(null); }}
        title="删除用例"
        description={deletingCase ? `确认删除用例 ${deletingCase.case_no}「${deletingCase.title}」?该操作不可撤销。` : undefined}
        targetLabel={deletingCase ? `${deletingCase.case_no} ${deletingCase.title}` : undefined}
        onConfirm={handleConfirmDeleteCase}
        busy={deleteBusy}
      />
    </div>
  );
}
