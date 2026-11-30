"use client";

import * as React from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import {
  AlertTriangle,
  Check,
  CheckCheck,
  ClipboardList,
  FileText,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";

import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  CASE_TYPE_LABELS,
  REVIEW_STATE_LABELS,
  PRIORITIES,
  TEST_CATEGORIES,
  testcaseGenApi,
  streamTaskEvents,
  type AnalysisBatch,
  type CaseVersion,
  type Scenario,
  type TestPoint,
} from "@/features/testlab/legacy/lib/api/testcase-gen";

export default function TestPointReviewPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const projectId = params.projectId as string;

  const [batches, setBatches] = React.useState<AnalysisBatch[]>([]);
  const [currentBatchId, setCurrentBatchId] = React.useState<string>("");
  const [scenarios, setScenarios] = React.useState<Scenario[]>([]);
  const [points, setPoints] = React.useState<TestPoint[]>([]);
  const [total, setTotal] = React.useState(0);
  const [loading, setLoading] = React.useState(true);
  const [versions, setVersions] = React.useState<CaseVersion[]>([]);

  // 过滤
  const [search, setSearch] = React.useState("");
  const [filterCategory, setFilterCategory] = React.useState("");
  const [filterState, setFilterState] = React.useState("");
  const [filterScenario, setFilterScenario] = React.useState("");
  const [filterVersion, setFilterVersion] = React.useState<number | "">("");

  // 选择
  const [selected, setSelected] = React.useState<Set<string>>(new Set());

  // 编辑/新增对话框
  const [editOpen, setEditOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<Partial<TestPoint> | null>(null);
  const [saving, setSaving] = React.useState(false);

  // 删除确认
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [deletingIds, setDeletingIds] = React.useState<string[]>([]);

  // 评审/生成/专家 执行状态
  const [actionLoading, setActionLoading] = React.useState(false);
  const [expertRunning, setExpertRunning] = React.useState(false);
  const [generateRunning, setGenerateRunning] = React.useState(false);

  const stopRef = React.useRef<(() => void) | null>(null);

  const loadBatches = React.useCallback(async () => {
    try {
      const { batches: list } = await testcaseGenApi.listBatches(projectId);
      setBatches(list.filter((b) => b.status !== "cancelled"));
      return list;
    } catch (error) {
      toast.error((error as Error).message);
      return [];
    }
  }, [projectId]);

  const loadBatchDetail = React.useCallback(
    async (batchId: string) => {
      try {
        const detail = await testcaseGenApi.getBatch(projectId, batchId);
        setScenarios(detail.scenarios || []);
      } catch (error) {
        toast.error((error as Error).message);
      }
    },
    [projectId]
  );

  const loadVersions = React.useCallback(async () => {
    try {
      const { versions: list } = await testcaseGenApi.listVersions(projectId);
      setVersions(list);
    } catch {
      /* 静默失败:不影响主流程 */
    }
  }, [projectId]);

  const loadPoints = React.useCallback(async () => {
    setLoading(true);
    try {
      const { points: list, total: t } = await testcaseGenApi.listPoints(projectId, {
        batch_id: currentBatchId || undefined,
        scenario_id: filterScenario || undefined,
        review_state: filterState || undefined,
        test_category: filterCategory || undefined,
        case_version: filterVersion === "" ? undefined : filterVersion,
        q: search || undefined,
        limit: 500,
      });
      setPoints(list);
      setTotal(t);
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setLoading(false);
    }
  }, [projectId, currentBatchId, filterScenario, filterState, filterCategory, filterVersion, search]);

  // 校验当前选中批次仍存在(数据被删后回退到第一个/清空)
  const ensureValidBatch = React.useCallback((list: AnalysisBatch[]) => {
    setCurrentBatchId((cur) => {
      if (cur && list.some((b) => b.id === cur)) return cur;
      return list[0]?.id || "";
    });
  }, []);

  // 初始化:加载批次,并支持 ?batch= 直达
  React.useEffect(() => {
    (async () => {
      const list = await loadBatches();
      const alive = list.filter((b) => b.status !== "cancelled");
      const fromUrl = searchParams.get("batch");
      if (fromUrl && alive.some((b) => b.id === fromUrl)) {
        setCurrentBatchId(fromUrl);
      } else {
        ensureValidBatch(alive);
      }
    })();
    return () => stopRef.current?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 回到本页/窗口聚焦时重拉批次:批次数据在别处(新建分析页)删除后,
  // 不然本页下拉会一直显示已删掉的历史批次。
  React.useEffect(() => {
    const onFocus = async () => {
      const list = await loadBatches();
      ensureValidBatch(list.filter((b) => b.status !== "cancelled"));
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onFocus);
    };
  }, [loadBatches, ensureValidBatch]);

  React.useEffect(() => {
    void loadVersions();
  }, [loadVersions, batches.length]);

  React.useEffect(() => {
    if (currentBatchId) void loadBatchDetail(currentBatchId);
    else setScenarios([]);
  }, [currentBatchId, loadBatchDetail]);

  React.useEffect(() => {
    void loadPoints();
    setSelected(new Set());
  }, [loadPoints]);

  const scenarioMap = React.useMemo(
    () => new Map(scenarios.map((s) => [s.id, s])),
    [scenarios]
  );

  const currentBatch = batches.find((b) => b.id === currentBatchId);

  // ----- 覆盖率矩阵(场景 × 类别) -----
  const coverage = React.useMemo(() => {
    const cells = new Map<string, number>();
    for (const p of points) {
      const key = `${p.scenario_id || "__general__"}::${p.test_category}`;
      cells.set(key, (cells.get(key) || 0) + 1);
    }
    return cells;
  }, [points]);
  const gapCount = React.useMemo(() => {
    if (scenarios.length === 0) return 0;
    let gaps = 0;
    for (const sc of scenarios) {
      for (const cat of TEST_CATEGORIES) {
        if ((coverage.get(`${sc.id}::${cat}`) || 0) === 0) gaps += 1;
      }
    }
    return gaps;
  }, [scenarios, coverage]);
  const [matrixOpen, setMatrixOpen] = React.useState(false);

  // ----- 批量/单点操作 -----

  const toggleSelect = (id: string, checked: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const toggleSelectAll = (checked: boolean) => {
    setSelected(checked ? new Set(points.map((p) => p.id)) : new Set());
  };

  const allPendingSelected = points.filter((p) => p.review_state === "pending");
  const selectedApproved = points.filter(
    (p) => selected.has(p.id) && ["approved", "edited"].includes(p.review_state)
  );

  const doReview = async (ids: string[], action: "approve" | "reject") => {
    if (ids.length === 0) return;
    setActionLoading(true);
    try {
      const { updated } = await testcaseGenApi.reviewPoints(projectId, ids, action);
      toast.success(`已${action === "approve" ? "通过" : "拒绝"} ${updated} 个测试点`);
      await loadPoints();
      setSelected(new Set());
      setBatches((prev) =>
        prev.map((b) => (b.id === currentBatchId ? { ...b } : b))
      );
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setActionLoading(false);
    }
  };

  const openEdit = (point?: TestPoint) => {
    setEditing(
      point
        ? { ...point }
        : {
            batch_id: currentBatchId,
            title: "",
            intent: "",
            module: "",
            test_category: "functional",
            priority_suggested: "P2",
            design_methods: [],
            source_quotes: [],
            scenario_id: null,
          }
    );
    setEditOpen(true);
  };

  const saveEdit = async () => {
    if (!editing || !editing.title?.trim()) {
      toast.error("请填写标题");
      return;
    }
    setSaving(true);
    try {
      if (editing.id) {
        await testcaseGenApi.updatePoint(projectId, editing.id, editing);
        toast.success("已保存,状态标记为「已修改」");
      } else {
        await testcaseGenApi.createPoint(projectId, {
          ...(editing as { batch_id: string; title: string }),
          batch_id: currentBatchId,
        });
        toast.success("已新增测试点");
      }
      setEditOpen(false);
      await loadPoints();
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const confirmDelete = (ids: string[]) => {
    setDeletingIds(ids);
    setDeleteOpen(true);
  };

  const doDelete = async () => {
    setActionLoading(true);
    try {
      const { deleted } = await testcaseGenApi.deletePoints(projectId, deletingIds);
      toast.success(`已删除 ${deleted} 个测试点`);
      setDeleteOpen(false);
      await loadPoints();
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setActionLoading(false);
    }
  };

  const runExpertReview = async () => {
    if (!currentBatchId) {
      toast.error("请先选择分析批次");
      return;
    }
    setExpertRunning(true);
    try {
      const task = await testcaseGenApi.expertReview(projectId, {
        batch_id: currentBatchId,
        objective: currentBatch?.objective || "",
      });
      stopRef.current?.();
      stopRef.current = streamTaskEvents(projectId, task.id, {
        onEvent: (ev) => {
          if (ev.type === "expert_review_progress" && ev.point_id) {
            setPoints((prev) =>
              prev.map((p) =>
                p.id === ev.point_id
                  ? {
                      ...p,
                      expert_verdict: String(ev.verdict || ""),
                      expert_comment: String(ev.comment || ""),
                    }
                  : p
              )
            );
            toast.info(
              `专家评审 ${ev.done}/${ev.total}:${ev.comment}`,
              { duration: 2500 }
            );
          }
          if (ev.type === "expert_review_summary") {
            toast.success(
              `专家评审完成:${ev.approve} 通过 / ${ev.reject} 拒绝 / ${ev.uncertain} 存疑`
            );
          }
          if (ev.type === "complete" || ev.type === "error" || ev.type === "cancelled") {
            setExpertRunning(false);
          }
        },
        onError: () => setExpertRunning(false),
      });
    } catch (error) {
      toast.error((error as Error).message);
      setExpertRunning(false);
    }
  };

  const runGenerate = async () => {
    const targets = selectedApproved.length > 0 ? selectedApproved : points.filter((p) => ["approved", "edited"].includes(p.review_state));
    if (targets.length === 0) {
      toast.error("没有可生成的测试点(请先通过评审)");
      return;
    }
    setGenerateRunning(true);
    try {
      const task = await testcaseGenApi.createTask(projectId, {
        kind: "generate",
        batch_id: currentBatchId || undefined,
        point_ids: selectedApproved.map((p) => p.id),
        objective: currentBatch?.objective || "",
        cases_per_point: 1,
      });
      let generated = 0;
      stopRef.current?.();
      stopRef.current = streamTaskEvents(projectId, task.id, {
        onEvent: (ev) => {
          if (ev.type === "case") {
            generated += 1;
          }
          if (ev.type === "batch_summary") {
            generated = Number(ev.generated || generated);
          }
          if (ev.type === "complete") {
            toast.success(`已生成 ${generated} 条用例(草稿),可在用例库查看`);
            setGenerateRunning(false);
          }
          if (ev.type === "error") {
            toast.error(String(ev.content || "生成失败"));
            setGenerateRunning(false);
          }
          if (ev.type === "cancelled") setGenerateRunning(false);
        },
        onError: (err) => {
          toast.error(err.message);
          setGenerateRunning(false);
        },
      });
    } catch (error) {
      toast.error((error as Error).message);
      setGenerateRunning(false);
    }
  };

  const priorityTone = (p: string) =>
    p === "P0" ? "destructive" : p === "P1" ? "default" : "secondary";

  return (
    <>
      <div className="testlab-workspace flex min-h-0 flex-col gap-4">
        {/* 头部 */}
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-semibold">测试点评审</h1>
            <p className="mt-0.5 text-sm text-muted-foreground">
              评审 AI 提取的测试点,通过后可生成用例。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              disabled={expertRunning || !currentBatchId}
              onClick={runExpertReview}
              title="让专家对待评审的测试点给出建议性意见"
            >
              {expertRunning ? (
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="mr-2 h-4 w-4" />
              )}
              专家评审
            </Button>
            <Link href={`/testlab/projects/${projectId}/test-cases/design`}>
              <Button variant="outline">
                <Plus className="mr-2 h-4 w-4" />
                新建分析
              </Button>
            </Link>
            <Link href={`/testlab/projects/${projectId}/test-cases/library`}>
              <Button variant="outline">
                <FileText className="mr-2 h-4 w-4" />
                用例库
              </Button>
            </Link>
          </div>
        </div>

        {/* 批次 + 过滤条 */}
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-card p-3">
          <Select
            value={currentBatchId || "__all__"}
            onValueChange={(v) => setCurrentBatchId(v === "__all__" ? "" : v)}
          >
            <SelectTrigger className="w-72">
              <SelectValue placeholder={batches.length === 0 ? "暂无分析批次,点「新建分析」创建" : "分析批次"} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部批次</SelectItem>
              {batches.map((b) => (
                <SelectItem key={b.id} value={b.id}>
                  {b.case_version != null ? `[v${b.case_version}] ` : ""}
                  {b.objective.slice(0, 28)} · {b.point_count}点 ·{" "}
                  {b.created_at ? new Date(b.created_at).toLocaleDateString() : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {/* 版本过滤 */}
          <Select
            value={filterVersion === "" ? "__all__" : String(filterVersion)}
            onValueChange={(v) => setFilterVersion(v === "__all__" ? "" : Number(v))}
          >
            <SelectTrigger className="w-32">
              <SelectValue placeholder="全部版本" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部版本</SelectItem>
              {versions.map((v) => (
                <SelectItem key={v.case_version} value={String(v.case_version)}>
                  v{v.case_version} · {v.points}点/{v.cases}例
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {/* 把当前批次归档到指定版本 */}
          {currentBatch && (
            <Select
              value={currentBatch.case_version != null ? String(currentBatch.case_version) : "__none__"}
              onValueChange={async (v) => {
                const next = v === "__none__" ? null : Number(v);
                try {
                  await testcaseGenApi.setBatchVersion(projectId, currentBatch.id, next);
                  toast.success(next == null ? "已清除版本标记" : `已归档到 v${next}`);
                  const list = await loadBatches();
                  ensureValidBatch(list.filter((b) => b.status !== "cancelled"));
                  await loadVersions();
                  await loadPoints();
                } catch (e) {
                  toast.error((e as Error).message);
                }
              }}
            >
              <SelectTrigger className="w-36" title="把当前批次(含测试点/用例)归入某一项目版本">
                <SelectValue placeholder="批次归档版本" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__none__">未归档</SelectItem>
                {versions.map((v) => (
                  <SelectItem key={v.case_version} value={String(v.case_version)}>
                    归档到 v{v.case_version}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <Select value={filterScenario || "__all__"} onValueChange={(v) => setFilterScenario(v === "__all__" ? "" : v)}>
            <SelectTrigger className="w-44">
              <SelectValue placeholder="全部场景" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部场景</SelectItem>
              {scenarios.map((s) => (
                <SelectItem key={s.id} value={s.id}>
                  {s.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filterState || "__all__"} onValueChange={(v) => setFilterState(v === "__all__" ? "" : v)}>
            <SelectTrigger className="w-36">
              <SelectValue placeholder="全部状态" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部状态</SelectItem>
              {Object.entries(REVIEW_STATE_LABELS).map(([k, v]) => (
                <SelectItem key={k} value={k}>
                  {v}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filterCategory || "__all__"} onValueChange={(v) => setFilterCategory(v === "__all__" ? "" : v)}>
            <SelectTrigger className="w-36">
              <SelectValue placeholder="全部类别" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部类别</SelectItem>
              {TEST_CATEGORIES.map((c) => (
                <SelectItem key={c} value={c}>
                  {CASE_TYPE_LABELS[c]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="relative">
            <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索测试点…"
              className="w-56 pl-8"
            />
          </div>
          <Button variant="ghost" size="icon" onClick={() => void loadPoints()} title="刷新">
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          </Button>
          <div className="ml-auto text-sm text-muted-foreground">
            {total} 个测试点
            {gapCount > 0 && scenarios.length > 0 && (
              <>
                {" · "}
                <button
                  type="button"
                  className="text-amber-600 hover:underline dark:text-amber-400"
                  onClick={() => setMatrixOpen((o) => !o)}
                >
                  {gapCount} 处覆盖缺口
                </button>
              </>
            )}
          </div>
        </div>

        {/* 覆盖率矩阵 */}
        {matrixOpen && scenarios.length > 0 && (
          <div className="rounded-lg border bg-card p-3">
            <div className="mb-2 flex items-center justify-between">
              <p className="text-sm font-medium">覆盖率矩阵(场景 × 类别)</p>
              <Button variant="ghost" size="sm" onClick={() => setMatrixOpen(false)}>
                收起
              </Button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr>
                    <th className="p-1.5 text-left font-medium text-muted-foreground">场景</th>
                    {TEST_CATEGORIES.map((c) => (
                      <th key={c} className="p-1.5 text-center font-medium text-muted-foreground">
                        {CASE_TYPE_LABELS[c]}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {scenarios.map((sc) => (
                    <tr key={sc.id} className="border-t">
                      <td className="max-w-48 truncate p-1.5">{sc.name}</td>
                      {TEST_CATEGORIES.map((c) => {
                        const n = coverage.get(`${sc.id}::${c}`) || 0;
                        return (
                          <td key={c} className="p-1.5 text-center">
                            {n > 0 ? (
                              <Badge variant="secondary">{n}</Badge>
                            ) : (
                              <span className="text-amber-600 dark:text-amber-400">缺口</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                  <tr className="border-t">
                    <td className="p-1.5 text-muted-foreground">跨场景 / 通用</td>
                    {TEST_CATEGORIES.map((c) => {
                      const n = coverage.get(`__general__::${c}`) || 0;
                      return (
                        <td key={c} className="p-1.5 text-center">
                          {n > 0 ? <Badge variant="secondary">{n}</Badge> : "—"}
                        </td>
                      );
                    })}
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* 批量操作条 */}
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={actionLoading || allPendingSelected.length === 0}
            onClick={() => void doReview(allPendingSelected.map((p) => p.id), "approve")}
            title="通过全部待评审测试点"
          >
            <CheckCheck className="mr-1 h-3.5 w-3.5" />
            通过全部待评审({allPendingSelected.length})
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={actionLoading || selected.size === 0}
            onClick={() => void doReview([...selected], "approve")}
          >
            <Check className="mr-1 h-3.5 w-3.5" />
            通过所选({selected.size})
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={actionLoading || selected.size === 0}
            onClick={() => void doReview([...selected], "reject")}
          >
            <X className="mr-1 h-3.5 w-3.5" />
            拒绝所选
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={actionLoading || selected.size === 0}
            onClick={() => confirmDelete([...selected])}
          >
            <Trash2 className="mr-1 h-3.5 w-3.5" />
            删除所选
          </Button>
          <Button variant="outline" size="sm" onClick={() => openEdit()} disabled={!currentBatchId}>
            <Plus className="mr-1 h-3.5 w-3.5" />
            新增测试点
          </Button>
          <div className="ml-auto flex items-center gap-2">
            <span className="text-sm text-muted-foreground">
              已选 {selected.size}({selectedApproved.length} 可生成)
            </span>
            <Button
              size="sm"
              disabled={generateRunning}
              onClick={runGenerate}
            >
              {generateRunning ? (
                <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="mr-1 h-3.5 w-3.5" />
              )}
              生成用例
            </Button>
          </div>
        </div>

        {/* 测试点列表 */}
        <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border bg-card">
          {loading ? (
            <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              加载中…
            </div>
          ) : points.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center">
              <ClipboardList className="h-10 w-10 text-muted-foreground/40" />
              <p className="text-sm font-medium">还没有测试点</p>
              <p className="text-sm text-muted-foreground">
                前往「用例设计」,选择「先提取测试点供我评审」运行一次分析。
              </p>
              <Link href={`/testlab/projects/${projectId}/test-cases/design`}>
                <Button size="sm" className="mt-2">
                  新建分析
                </Button>
              </Link>
            </div>
          ) : (
            <div className="divide-y">
              <div className="flex items-center gap-3 bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                <Checkbox
                  checked={selected.size === points.length && points.length > 0}
                  onCheckedChange={(v) => toggleSelectAll(v === true)}
                  aria-label="全选"
                />
                <span>全选({points.length})</span>
              </div>
              {points.map((point) => {
                const scenario = point.scenario_id ? scenarioMap.get(point.scenario_id) : null;
                return (
                  <div key={point.id} className="flex gap-3 p-3 hover:bg-muted/30">
                    <Checkbox
                      className="mt-1"
                      checked={selected.has(point.id)}
                      onCheckedChange={(v) => toggleSelect(point.id, v === true)}
                      aria-label="选择测试点"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-sm font-medium">{point.title}</span>
                        <Badge variant={priorityTone(point.priority_suggested)}>
                          {point.priority_suggested}
                        </Badge>
                        <Badge variant="secondary">
                          {CASE_TYPE_LABELS[point.test_category] || point.test_category}
                        </Badge>
                        <Badge
                          variant={
                            point.review_state === "approved" || point.review_state === "edited"
                              ? "default"
                              : point.review_state === "rejected"
                                ? "destructive"
                                : "outline"
                          }
                        >
                          {REVIEW_STATE_LABELS[point.review_state] || point.review_state}
                        </Badge>
                        {point.is_manual && <Badge variant="outline">手工新增</Badge>}
                        {point.case_version != null && (
                          <Badge
                            variant="outline"
                            className="border-violet-300 text-violet-700"
                            title="已归档到项目版本"
                          >
                            v{point.case_version}
                          </Badge>
                        )}
                      </div>
                      {point.intent && (
                        <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                          {point.intent}
                        </p>
                      )}
                      <p className="mt-1 text-xs text-muted-foreground">
                        {scenario ? `场景:${scenario.name} · ` : "跨场景 · "}
                        {point.module || "通用"}
                        {point.design_methods.length > 0 && ` · ${point.design_methods.join("/")}`}
                        {point.created_at &&
                          ` · ${new Date(point.created_at).toLocaleString()}`}
                      </p>
                      {point.source_quotes.length > 0 && (
                        <details className="mt-1.5 text-xs">
                          <summary className="cursor-pointer text-muted-foreground hover:text-foreground">
                            溯源引用({point.source_quotes.length})
                          </summary>
                          <div className="mt-1 space-y-1">
                            {point.source_quotes.map((q, i) => (
                              <p key={i} className="border-l-2 pl-2 italic text-muted-foreground/80">
                                “{q.quote}” <span className="not-italic">— {q.source}</span>
                              </p>
                            ))}
                          </div>
                        </details>
                      )}
                      {point.source_quotes.length === 0 && (
                        <p className="mt-1.5 flex items-center gap-1 text-xs text-amber-600 dark:text-amber-400">
                          <AlertTriangle className="h-3 w-3" />
                          无原文引用——该点为推断产出,请重点复核。
                        </p>
                      )}
                      {point.expert_verdict && (
                        <p className="mt-1.5 text-xs">
                          <Badge
                            variant={
                              point.expert_verdict === "approve"
                                ? "default"
                                : point.expert_verdict === "reject"
                                  ? "destructive"
                                  : "secondary"
                            }
                          >
                            专家:{point.expert_verdict === "approve"
                              ? "建议通过"
                              : point.expert_verdict === "reject"
                                ? "建议拒绝"
                                : "存疑"}
                          </Badge>
                          {point.expert_comment && (
                            <span className="ml-1.5 text-muted-foreground">
                              {point.expert_comment}
                            </span>
                          )}
                        </p>
                      )}
                    </div>
                    <div className="flex shrink-0 flex-col gap-1">
                      {point.review_state !== "approved" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-7 px-2 text-green-600"
                          disabled={actionLoading}
                          onClick={() => void doReview([point.id], "approve")}
                        >
                          <Check className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {point.review_state !== "rejected" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-7 px-2 text-destructive"
                          disabled={actionLoading}
                          onClick={() => void doReview([point.id], "reject")}
                        >
                          <X className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 px-2"
                        onClick={() => openEdit(point)}
                      >
                        编辑
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-7 px-2 text-destructive"
                        onClick={() => confirmDelete([point.id])}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* 编辑/新增对话框 */}
      <Dialog open={editOpen} onOpenChange={setEditOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{editing?.id ? "编辑测试点" : "新增测试点"}</DialogTitle>
            <DialogDescription>
              {editing?.id ? "保存后状态将标记为「已修改」。" : "手工新增的测试点默认进入待评审。"}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div>
              <Label>标题</Label>
              <Input
                value={editing?.title || ""}
                onChange={(e) => setEditing((p) => ({ ...p, title: e.target.value }))}
              />
            </div>
            <div>
              <Label>测试意图</Label>
              <Textarea
                value={editing?.intent || ""}
                onChange={(e) => setEditing((p) => ({ ...p, intent: e.target.value }))}
                className="min-h-20"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>模块</Label>
                <Input
                  value={editing?.module || ""}
                  onChange={(e) => setEditing((p) => ({ ...p, module: e.target.value }))}
                />
              </div>
              <div>
                <Label>场景</Label>
                <Select
                  value={editing?.scenario_id || "__none__"}
                  onValueChange={(v) =>
                    setEditing((p) => ({ ...p, scenario_id: v === "__none__" ? null : v }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__none__">跨场景 / 通用</SelectItem>
                    {scenarios.map((s) => (
                      <SelectItem key={s.id} value={s.id}>
                        {s.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label>测试类别</Label>
                <Select
                  value={editing?.test_category || "functional"}
                  onValueChange={(v) => setEditing((p) => ({ ...p, test_category: v }))}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {TEST_CATEGORIES.map((c) => (
                      <SelectItem key={c} value={c}>
                        {CASE_TYPE_LABELS[c]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label>建议优先级</Label>
                <Select
                  value={editing?.priority_suggested || "P2"}
                  onValueChange={(v) => setEditing((p) => ({ ...p, priority_suggested: v }))}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {PRIORITIES.map((p) => (
                      <SelectItem key={p} value={p}>
                        {p}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditOpen(false)}>
              取消
            </Button>
            <Button onClick={saveEdit} disabled={saving}>
              {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除确认 */}
      <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>删除测试点</DialogTitle>
            <DialogDescription>
              {deletingIds.length} 个测试点将被永久删除,此操作不可撤销。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteOpen(false)}>
              取消
            </Button>
            <Button variant="destructive" onClick={doDelete} disabled={actionLoading}>
              删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
