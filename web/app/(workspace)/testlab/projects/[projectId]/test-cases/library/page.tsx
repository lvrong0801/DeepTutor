"use client";

import * as React from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import {
  AlertTriangle,
  Archive,
  Check,
  ClipboardList,
  Download,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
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
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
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
import {
  CASE_TYPE_LABELS,
  CASE_STATUS_LABELS,
  PRIORITIES,
  TEST_CATEGORIES,
  testcaseGenApi,
  type CaseStats,
  type CaseVersion,
  type LibraryCase,
  type LibraryCaseStep,
} from "@/features/testlab/legacy/lib/api/testcase-gen";

const PAGE_SIZE = 20;

function cellText(v: string | null | undefined, max = 60): string {
  const t = (v || "").replace(/\s+/g, " ").trim();
  return t.length > max ? `${t.slice(0, max)}…` : t;
}

function stepsText(steps: LibraryCaseStep[], max = 90): string {
  const t = steps
    .map((s, i) => `${s.step || i + 1}.${(s.action || "").replace(/\s+/g, " ").trim()}`)
    .join(" ");
  return t.length > max ? `${t.slice(0, max)}…` : t;
}

export default function CaseLibraryPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const projectId = params.projectId as string;

  const [cases, setCases] = React.useState<LibraryCase[]>([]);
  const [total, setTotal] = React.useState(0);
  const [page, setPage] = React.useState(1);
  const [loading, setLoading] = React.useState(true);
  const [stats, setStats] = React.useState<CaseStats | null>(null);
  const [modules, setModules] = React.useState<string[]>([]);
  const [versions, setVersions] = React.useState<CaseVersion[]>([]);

  // 过滤
  const [search, setSearch] = React.useState("");
  const [filterModule, setFilterModule] = React.useState("");
  const [filterType, setFilterType] = React.useState("");
  const [filterCategory, setFilterCategory] = React.useState("");
  const [filterPriority, setFilterPriority] = React.useState("");
  const [filterStatus, setFilterStatus] = React.useState("");
  const [filterBatch] = React.useState(searchParams.get("batch") || "");
  const [filterVersion, setFilterVersion] = React.useState<number | "">("");

  const [selected, setSelected] = React.useState<Set<string>>(new Set());

  // 编辑对话框
  const [editOpen, setEditOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<Partial<LibraryCase> | null>(null);
  const [saving, setSaving] = React.useState(false);

  // 删除确认
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [deletingIds, setDeletingIds] = React.useState<string[]>([]);
  const [actionLoading, setActionLoading] = React.useState(false);

  // 详情弹窗
  const [detailItem, setDetailItem] = React.useState<LibraryCase | null>(null);

  const loadStats = React.useCallback(async () => {
    try {
      setStats(await testcaseGenApi.getStats(projectId, filterVersion === "" ? undefined : filterVersion));
    } catch {
      /* ignore */
    }
  }, [projectId, filterVersion]);

  const loadModules = React.useCallback(async () => {
    try {
      const { modules: list } = await testcaseGenApi.getModules(projectId);
      setModules(list);
    } catch {
      /* ignore */
    }
  }, [projectId]);

  const loadVersions = React.useCallback(async () => {
    try {
      const { versions: list } = await testcaseGenApi.listVersions(projectId);
      setVersions(list);
    } catch {
      /* ignore */
    }
  }, [projectId]);

  const loadCases = React.useCallback(async () => {
    setLoading(true);
    try {
      const { cases: list, total: t } = await testcaseGenApi.listCases(projectId, {
        batch_id: filterBatch || undefined,
        module: filterModule || undefined,
        case_type: filterType || undefined,
        test_category: filterCategory || undefined,
        priority: filterPriority || undefined,
        status: filterStatus || undefined,
        case_version: filterVersion === "" ? undefined : filterVersion,
        q: search || undefined,
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      });
      setCases(list);
      setTotal(t);
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setLoading(false);
    }
  }, [projectId, filterBatch, filterModule, filterType, filterCategory, filterPriority, filterStatus, filterVersion, search, page]);

  React.useEffect(() => {
    void loadStats();
    void loadModules();
    void loadVersions();
  }, [loadStats, loadModules, loadVersions]);

  React.useEffect(() => {
    void loadCases();
    setSelected(new Set());
  }, [loadCases]);

  const refreshAll = React.useCallback(async () => {
    await Promise.all([loadCases(), loadStats(), loadModules()]);
  }, [loadCases, loadStats, loadModules]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const toggleSelect = (id: string, checked: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const toggleSelectAll = (checked: boolean) => {
    setSelected(checked ? new Set(cases.map((c) => c.id)) : new Set());
  };

  const doSetStatus = async (ids: string[], status: string) => {
    setActionLoading(true);
    try {
      const { updated } = await testcaseGenApi.setCaseStatus(projectId, ids, status);
      toast.success(`已更新 ${updated} 条用例状态为「${CASE_STATUS_LABELS[status]}」`);
      await refreshAll();
      setSelected(new Set());
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setActionLoading(false);
    }
  };

  const confirmDelete = (ids: string[]) => {
    setDeletingIds(ids);
    setDeleteOpen(true);
  };

  const doDelete = async () => {
    setActionLoading(true);
    try {
      const { deleted } = await testcaseGenApi.deleteCases(projectId, deletingIds);
      toast.success(`已删除 ${deleted} 条用例`);
      setDeleteOpen(false);
      await refreshAll();
      setSelected(new Set());
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setActionLoading(false);
    }
  };

  const openEdit = (item?: LibraryCase) => {
    setEditing(
      item
        ? { ...item }
        : {
            case_no: "",
            title: "",
            module: "",
            sub_module: "",
            feature_point: "",
            case_type: "functional",
            test_category: "functional",
            priority: "P2",
            design_methods: [],
            preconditions: "",
            steps: [{ step: 1, action: "", expected: "" }],
            expected_result: "",
            test_data: "",
            related_interface: "",
            remarks: "",
            requirement_ref: "",
            status: "draft",
          }
    );
    setEditOpen(true);
  };

  const saveEdit = async () => {
    if (!editing?.title?.trim()) {
      toast.error("请填写标题");
      return;
    }
    setSaving(true);
    try {
      const nullableKeys = [
        "case_no", "module", "sub_module", "feature_point", "preconditions",
        "expected_result", "test_data", "related_interface", "remarks", "requirement_ref",
      ] as const;
      const normalized = { ...editing } as Record<string, unknown>;
      for (const k of nullableKeys) {
        if (normalized[k] === "") normalized[k] = null;
      }
      // case_version: 0/空字符串都视为"清除版本";不传时(undefined)由后端保留现值
      if (normalized.case_version === "" || normalized.case_version === 0) {
        normalized.case_version = null;
      }
      const payload: Partial<LibraryCase> = {
        ...(normalized as Partial<LibraryCase>),
        steps: (editing.steps || [])
          .filter((s) => s.action?.trim())
          .map((s, i) => ({ step: i + 1, action: s.action, expected: s.expected || "" })),
      };
      if (editing.id) {
        await testcaseGenApi.updateCase(projectId, editing.id, payload);
        toast.success("用例已保存");
      } else {
        await testcaseGenApi.createCase(projectId, payload as { title: string });
        toast.success("用例已创建");
      }
      setEditOpen(false);
      await refreshAll();
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const downloadExport = (format: "xlsx" | "csv" | "json") => {
    const ids = selected.size > 0 ? [...selected] : undefined;
    const version = filterVersion === "" ? undefined : filterVersion;
    const url = testcaseGenApi.caseExportUrl(projectId, format, ids, version);
    const a = document.createElement("a");
    a.href = url;
    a.download = `testcases.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    const versionTag = version ? `,v${version}` : "";
    toast.success(`导出中(${selected.size > 0 ? `所选 ${selected.size} 条` : "全部"}${versionTag},${format.toUpperCase()})`);
  };

  const statusVariant = (status: string) =>
    status === "adopted" ? "default" : status === "archived" ? "secondary" : "outline";

  return (
    <>
      <div className="testlab-workspace flex flex-col gap-4">
        {/* 头部 */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold">用例库</h1>
            <p className="mt-0.5 text-sm text-muted-foreground">
              共 {stats?.total ?? "-"} 条 · {stats?.modules ?? "-"} 个模块
              {stats?.stale ? ` · ${stats.stale} 条需求已变更` : ""}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" disabled={stats !== null && stats.total === 0}>
                  <Download className="mr-2 h-4 w-4" />
                  导出
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onClick={() => downloadExport("xlsx")}>
                  导出 Excel
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => downloadExport("csv")}>
                  导出 CSV
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => downloadExport("json")}>
                  导出 JSON
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            <Button variant="outline" onClick={() => openEdit()}>
              新建用例
            </Button>
            <Link href={`/testlab/projects/${projectId}/test-cases/design`}>
              <Button>
                <Sparkles className="mr-2 h-4 w-4" />
                生成用例
              </Button>
            </Link>
          </div>
        </div>

        {/* 过滤条 */}
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-card p-3">
          <div className="relative">
            <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setPage(1);
              }}
              placeholder="搜索标题 / 需求…"
              className="w-52 pl-8 max-sm:w-40"
            />
          </div>
          <Select value={filterModule || "__all__"} onValueChange={(v) => { setFilterModule(v === "__all__" ? "" : v); setPage(1); }}>
            <SelectTrigger className="w-40">
              <SelectValue placeholder="全部模块" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部模块</SelectItem>
              {modules.map((m) => (
                <SelectItem key={m} value={m}>
                  {m}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filterType || "__all__"} onValueChange={(v) => { setFilterType(v === "__all__" ? "" : v); setPage(1); }}>
            <SelectTrigger className="w-32">
              <SelectValue placeholder="全部类型" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部类型</SelectItem>
              {Object.entries(CASE_TYPE_LABELS).map(([k, v]) => (
                <SelectItem key={k} value={k}>
                  {v}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filterCategory || "__all__"} onValueChange={(v) => { setFilterCategory(v === "__all__" ? "" : v); setPage(1); }}>
            <SelectTrigger className="w-32">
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
          <Select value={filterVersion === "" ? "__all__" : String(filterVersion)} onValueChange={(v) => { setFilterVersion(v === "__all__" ? "" : Number(v)); setPage(1); }}>
            <SelectTrigger className="w-36">
              <SelectValue placeholder="全部版本" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部版本</SelectItem>
              {versions.map((v) => (
                <SelectItem key={v.case_version} value={String(v.case_version)}>
                  v{v.case_version} · {v.cases}例
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={filterPriority || "__all__"} onValueChange={(v) => { setFilterPriority(v === "__all__" ? "" : v); setPage(1); }}>
            <SelectTrigger className="w-32">
              <SelectValue placeholder="全部优先级" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__all__">全部优先级</SelectItem>
              {PRIORITIES.map((p) => (
                <SelectItem key={p} value={p}>
                  {p}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="flex overflow-hidden rounded-md border">
            {["", "draft", "adopted", "archived"].map((s) => (
              <button
                key={s || "all"}
                type="button"
                onClick={() => {
                  setFilterStatus(s);
                  setPage(1);
                }}
                className={`px-3 py-1.5 text-xs ${
                  filterStatus === s
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-muted"
                }`}
              >
                {s ? CASE_STATUS_LABELS[s] : "全部"}
              </button>
            ))}
          </div>
          <Button variant="ghost" size="icon" onClick={() => void refreshAll()} title="刷新">
            <RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} />
          </Button>
        </div>

        {/* 批量操作条 */}
        {selected.size > 0 && (
          <div className="flex items-center gap-2 rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-sm">
            <span>已选 {selected.size} 条</span>
            <Button variant="outline" size="sm" disabled={actionLoading} onClick={() => void doSetStatus([...selected], "adopted")}>
              <Check className="mr-1 h-3.5 w-3.5" />
              采纳
            </Button>
            <Button variant="outline" size="sm" disabled={actionLoading} onClick={() => void doSetStatus([...selected], "archived")}>
              <Archive className="mr-1 h-3.5 w-3.5" />
              归档
            </Button>
            <Button variant="outline" size="sm" disabled={actionLoading} onClick={() => confirmDelete([...selected])}>
              <Trash2 className="mr-1 h-3.5 w-3.5" />
              删除
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setSelected(new Set())}>
              清除选择
            </Button>
          </div>
        )}

        {/* 用例列表(Excel 13 列表格视图) */}
        <div className="min-h-0 flex-1 overflow-auto rounded-lg border bg-card">
          {loading ? (
            <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              加载中…
            </div>
          ) : cases.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center">
              <ClipboardList className="h-10 w-10 text-muted-foreground/40" />
              <p className="text-sm font-medium">用例库还是空的</p>
              <p className="text-sm text-muted-foreground">
                前往「用例设计」生成第一批用例。
              </p>
              <Link href={`/testlab/projects/${projectId}/test-cases/design`}>
                <Button size="sm" className="mt-2">
                  <Sparkles className="mr-1 h-3.5 w-3.5" />
                  生成用例
                </Button>
              </Link>
            </div>
          ) : (
            <table className="w-full min-w-[1700px] border-collapse text-xs">
              <thead className="sticky top-0 z-10">
                <tr className="bg-muted/60 text-left text-muted-foreground">
                  <th className="w-9 px-2 py-2">
                    <Checkbox
                      checked={selected.size === cases.length && cases.length > 0}
                      onCheckedChange={(v) => toggleSelectAll(v === true)}
                      aria-label="全选"
                    />
                  </th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">用例编号</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">所属模块</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">二级菜单</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">功能点</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">用例类型</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">优先级</th>
                  <th className="min-w-52 px-2 py-2 font-medium">测试目的</th>
                  <th className="min-w-40 px-2 py-2 font-medium">前置条件</th>
                  <th className="min-w-56 px-2 py-2 font-medium">测试步骤</th>
                  <th className="min-w-48 px-2 py-2 font-medium">预期结果</th>
                  <th className="min-w-40 px-2 py-2 font-medium">测试数据</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">关联接口/依赖</th>
                  <th className="min-w-32 px-2 py-2 font-medium">备注</th>
                  <th className="whitespace-nowrap px-2 py-2 font-medium">状态</th>
                  <th className="whitespace-nowrap px-2 py-2 text-right font-medium">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {cases.map((item) => (
                  <tr
                    key={item.id}
                    className="cursor-pointer align-top hover:bg-muted/30"
                    onClick={() => setDetailItem(item)}
                  >
                    <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}>
                      <Checkbox
                        checked={selected.has(item.id)}
                        onCheckedChange={(v) => toggleSelect(item.id, v === true)}
                        aria-label="选择用例"
                      />
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 font-mono text-muted-foreground">
                      {item.case_no || "—"}
                    </td>
                    <td className="px-2 py-2">{item.module || "通用"}</td>
                    <td className="px-2 py-2">{item.sub_module || "—"}</td>
                    <td className="max-w-40 px-2 py-2" title={item.feature_point || ""}>
                      {cellText(item.feature_point, 30) || "—"}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2">
                      {CASE_TYPE_LABELS[item.test_category] || item.test_category}
                      /{CASE_TYPE_LABELS[item.case_type] || item.case_type}
                    </td>
                    <td className="px-2 py-2">
                      <Badge variant={item.priority === "P0" ? "destructive" : item.priority === "P1" ? "default" : "secondary"}>
                        {item.priority}
                      </Badge>
                    </td>
                    <td className="px-2 py-2 font-medium" title={item.title}>
                      {cellText(item.title, 46)}
                      {item.requirement_changed && (
                        <AlertTriangle className="ml-1 inline h-3 w-3 text-destructive" />
                      )}
                      {item.case_version != null && (
                        <Badge
                          variant="outline"
                          className="ml-1.5 border-violet-300 text-violet-700 text-[10px]"
                          title="已归档到项目版本"
                        >
                          v{item.case_version}
                        </Badge>
                      )}
                    </td>
                    <td className="max-w-44 px-2 py-2 text-muted-foreground" title={item.preconditions || ""}>
                      {cellText(item.preconditions, 42) || "—"}
                    </td>
                    <td className="max-w-64 px-2 py-2 text-muted-foreground" title={stepsText(item.steps, 500)}>
                      {stepsText(item.steps)}
                    </td>
                    <td className="max-w-56 px-2 py-2 text-muted-foreground" title={item.expected_result || ""}>
                      {cellText(item.expected_result, 46) || "—"}
                    </td>
                    <td className="max-w-44 px-2 py-2 text-muted-foreground" title={item.test_data || ""}>
                      {cellText(item.test_data, 40) || "—"}
                    </td>
                    <td className="max-w-40 px-2 py-2 text-muted-foreground" title={item.related_interface || ""}>
                      {cellText(item.related_interface, 26) || "—"}
                    </td>
                    <td className="max-w-36 px-2 py-2 text-muted-foreground" title={item.remarks || ""}>
                      {cellText(item.remarks, 24) || "—"}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2">
                      <Badge variant={statusVariant(item.status)}>
                        {CASE_STATUS_LABELS[item.status] || item.status}
                      </Badge>
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 text-right" onClick={(e) => e.stopPropagation()}>
                      {item.status === "draft" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-6 px-1.5 text-green-600"
                          disabled={actionLoading}
                          onClick={() => void doSetStatus([item.id], "adopted")}
                          title="采纳"
                        >
                          <Check className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {item.status !== "archived" && (
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-6 px-1.5"
                          disabled={actionLoading}
                          onClick={() => void doSetStatus([item.id], "archived")}
                          title="归档"
                        >
                          <Archive className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-6 px-1.5"
                        onClick={() => openEdit(item)}
                        title="编辑"
                      >
                        <ClipboardList className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-6 px-1.5 text-destructive"
                        onClick={() => confirmDelete([item.id])}
                        title="删除"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        {/* 分页 */}
        {totalPages > 1 && (
          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              第 {page} / {totalPages} 页 · 共 {total} 条
            </span>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                上一页
              </Button>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>
                下一页
              </Button>
            </div>
          </div>
        )}
      </div>

      {/* 详情弹窗 */}
      <Dialog open={!!detailItem} onOpenChange={(open) => !open && setDetailItem(null)}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
          {detailItem && (
            <>
              <DialogHeader>
                <DialogTitle className="flex flex-wrap items-center gap-2 text-base">
                  {detailItem.case_no && (
                    <span className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground">
                      {detailItem.case_no}
                    </span>
                  )}
                  {detailItem.title}
                </DialogTitle>
                <DialogDescription asChild>
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <Badge variant={detailItem.priority === "P0" ? "destructive" : detailItem.priority === "P1" ? "default" : "secondary"}>
                      {detailItem.priority}
                    </Badge>
                    <Badge variant="secondary">
                      {CASE_TYPE_LABELS[detailItem.test_category] || detailItem.test_category}
                      /{CASE_TYPE_LABELS[detailItem.case_type] || detailItem.case_type}
                    </Badge>
                    <Badge variant={statusVariant(detailItem.status)}>
                      {CASE_STATUS_LABELS[detailItem.status] || detailItem.status}
                    </Badge>
                    {detailItem.design_methods.length > 0 && (
                      <Badge variant="outline">{detailItem.design_methods.join("/")}</Badge>
                    )}
                    {detailItem.requirement_changed && (
                      <Badge variant="destructive">
                        <AlertTriangle className="mr-1 h-3 w-3" />
                        需求已变更
                      </Badge>
                    )}
                    {detailItem.case_version != null && (
                      <Badge variant="outline" className="border-violet-300 text-violet-700">
                        v{detailItem.case_version}
                      </Badge>
                    )}
                  </div>
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-3 text-sm">
                <div className="grid grid-cols-3 gap-2 rounded-md bg-muted/40 p-3 text-xs">
                  <p><span className="font-medium">所属模块:</span> {detailItem.module || "通用"}</p>
                  <p><span className="font-medium">二级菜单:</span> {detailItem.sub_module || "—"}</p>
                  <p><span className="font-medium">功能点:</span> {detailItem.feature_point || "—"}</p>
                  <p><span className="font-medium">关联接口/依赖:</span> {detailItem.related_interface || "—"}</p>
                  <p className="col-span-2">
                    <span className="font-medium">创建时间:</span>{" "}
                    {detailItem.created_at ? new Date(detailItem.created_at).toLocaleString() : "—"}
                  </p>
                </div>
                {detailItem.preconditions && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">前置条件</p>
                    <p className="whitespace-pre-wrap rounded-md bg-muted/40 p-3">{detailItem.preconditions}</p>
                  </div>
                )}
                <div>
                  <p className="mb-1 text-xs font-medium text-muted-foreground">
                    测试步骤({detailItem.steps.length} 步)
                  </p>
                  <div className="space-y-1 rounded-md bg-muted/40 p-3">
                    {detailItem.steps.map((s: LibraryCaseStep, i: number) => (
                      <p key={i}>
                        <span className="font-medium">{s.step || i + 1}.</span> {s.action}
                        {s.expected && (
                          <span className="text-green-700 dark:text-green-400"> — 预期:{s.expected}</span>
                        )}
                      </p>
                    ))}
                  </div>
                </div>
                {detailItem.expected_result && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">预期结果</p>
                    <p className="whitespace-pre-wrap rounded-md bg-muted/40 p-3">{detailItem.expected_result}</p>
                  </div>
                )}
                {detailItem.test_data && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">测试数据</p>
                    <p className="whitespace-pre-wrap rounded-md bg-muted/40 p-3">{detailItem.test_data}</p>
                  </div>
                )}
                {detailItem.remarks && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">备注</p>
                    <p className="whitespace-pre-wrap rounded-md bg-muted/40 p-3">{detailItem.remarks}</p>
                  </div>
                )}
                {detailItem.requirement_ref && (
                  <p className="text-xs text-muted-foreground">
                    <span className="font-medium">关联需求:</span> {detailItem.requirement_ref}
                  </p>
                )}
                {detailItem.source_quotes.length > 0 && (
                  <div>
                    <p className="mb-1 text-xs font-medium text-muted-foreground">
                      溯源引用({detailItem.source_quotes.length})
                    </p>
                    {detailItem.source_quotes.map((q, i) => (
                      <p key={i} className="mb-0.5 border-l-2 pl-2 text-xs italic text-muted-foreground/80">
                        “{q.quote.slice(0, 200)}” — {q.source}
                      </p>
                    ))}
                  </div>
                )}
              </div>
              <DialogFooter>
                {detailItem.status === "draft" && (
                  <Button
                    variant="outline"
                    disabled={actionLoading}
                    onClick={() => {
                      void doSetStatus([detailItem.id], "adopted").then(() => setDetailItem(null));
                    }}
                  >
                    <Check className="mr-1 h-3.5 w-3.5" />
                    采纳
                  </Button>
                )}
                <Button
                  onClick={() => {
                    setDetailItem(null);
                    openEdit(detailItem);
                  }}
                >
                  编辑
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>

      {/* 编辑/新建对话框 */}
      <Dialog open={editOpen} onOpenChange={setEditOpen}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editing?.id ? "编辑用例" : "新建用例"}</DialogTitle>
            <DialogDescription>字段与团队 Excel 用例表头一致；用例编号留空时自动分配。</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div>
              <Label>测试目的（标题，动词开头）</Label>
              <Input
                value={editing?.title || ""}
                onChange={(e) => setEditing((p) => ({ ...p, title: e.target.value }))}
                placeholder="验证……"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>用例编号（留空自动分配）</Label>
                <Input
                  value={editing?.case_no || ""}
                  onChange={(e) => setEditing((p) => ({ ...p, case_no: e.target.value }))}
                  placeholder="TC-001"
                />
              </div>
              <div>
                <Label>归档版本</Label>
                <Select
                  value={editing?.case_version != null ? String(editing.case_version) : "__none__"}
                  onValueChange={(v) =>
                    setEditing((p) => ({ ...p, case_version: v === "__none__" ? null : Number(v) }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue placeholder="未归档" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__none__">未归档</SelectItem>
                    {versions.map((v) => (
                      <SelectItem key={v.case_version} value={String(v.case_version)}>
                        v{v.case_version}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label>所属模块</Label>
                <Input
                  value={editing?.module || ""}
                  onChange={(e) => setEditing((p) => ({ ...p, module: e.target.value }))}
                />
              </div>
              <div>
                <Label>二级菜单</Label>
                <Input
                  value={editing?.sub_module || ""}
                  onChange={(e) => setEditing((p) => ({ ...p, sub_module: e.target.value }))}
                />
              </div>
              <div>
                <Label>功能点</Label>
                <Input
                  value={editing?.feature_point || ""}
                  onChange={(e) => setEditing((p) => ({ ...p, feature_point: e.target.value }))}
                />
              </div>
              <div>
                <Label>优先级</Label>
                <Select
                  value={editing?.priority || "P2"}
                  onValueChange={(v) => setEditing((p) => ({ ...p, priority: v }))}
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
              <div>
                <Label>类型</Label>
                <Select
                  value={editing?.case_type || "functional"}
                  onValueChange={(v) => setEditing((p) => ({ ...p, case_type: v }))}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(CASE_TYPE_LABELS).map(([k, v]) => (
                      <SelectItem key={k} value={k}>
                        {v}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label>类别</Label>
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
            </div>
            <div>
              <Label>前置条件</Label>
              <Textarea
                value={editing?.preconditions || ""}
                onChange={(e) => setEditing((p) => ({ ...p, preconditions: e.target.value }))}
                className="min-h-16"
              />
            </div>
            <div>
              <div className="mb-1 flex items-center justify-between">
                <Label>步骤</Label>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    setEditing((p) => ({
                      ...p,
                      steps: [
                        ...(p?.steps || []),
                        { step: (p?.steps?.length || 0) + 1, action: "", expected: "" },
                      ],
                    }))
                  }
                >
                  添加步骤
                </Button>
              </div>
              <div className="space-y-2">
                {(editing?.steps || []).map((step, i) => (
                  <div key={i} className="flex items-start gap-2">
                    <span className="mt-2 w-6 text-right text-sm text-muted-foreground">
                      {i + 1}.
                    </span>
                    <Input
                      placeholder="操作"
                      value={step.action}
                      onChange={(e) =>
                        setEditing((p) => {
                          const steps = [...(p?.steps || [])];
                          steps[i] = { ...steps[i], action: e.target.value };
                          return { ...p, steps };
                        })
                      }
                    />
                    <Input
                      placeholder="预期"
                      value={step.expected || ""}
                      onChange={(e) =>
                        setEditing((p) => {
                          const steps = [...(p?.steps || [])];
                          steps[i] = { ...steps[i], expected: e.target.value };
                          return { ...p, steps };
                        })
                      }
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      disabled={(editing?.steps?.length || 0) <= 1}
                      onClick={() =>
                        setEditing((p) => ({
                          ...p,
                          steps: (p?.steps || []).filter((_, idx) => idx !== i),
                        }))
                      }
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                ))}
              </div>
            </div>
            <div>
              <Label>预期结果(多验证点用换行编号)</Label>
              <Textarea
                value={editing?.expected_result || ""}
                onChange={(e) => setEditing((p) => ({ ...p, expected_result: e.target.value }))}
                className="min-h-12"
              />
            </div>
            <div>
              <Label>测试数据(每行 字段名:具体值)</Label>
              <Textarea
                value={editing?.test_data || ""}
                onChange={(e) => setEditing((p) => ({ ...p, test_data: e.target.value }))}
                className="min-h-16"
                placeholder={"登录用户名:test-1\n密码:test123456"}
              />
            </div>
            <div>
              <Label>关联接口/依赖</Label>
              <Input
                value={editing?.related_interface || ""}
                onChange={(e) => setEditing((p) => ({ ...p, related_interface: e.target.value }))}
                placeholder="用户管理接口、RBAC"
              />
            </div>
            <div>
              <Label>备注</Label>
              <Textarea
                value={editing?.remarks || ""}
                onChange={(e) => setEditing((p) => ({ ...p, remarks: e.target.value }))}
                className="min-h-12"
              />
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
      <ConfirmDeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title="删除用例"
        description={`所选 ${deletingIds.length} 条用例将被永久删除,此操作不可撤销。`}
        targetLabel={deletingIds
          .map((id) => cases.find((c) => c.id === id))
          .filter((c): c is LibraryCase => !!c)
          .map((c) => c.case_no || c.title)}
        confirmLabel="删除"
        cancelLabel="取消"
        onConfirm={doDelete}
        busy={actionLoading}
      />
    </>
  );
}
