"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  Plus,
  Search,
  Play,
  Pencil,
  Trash2,
  Loader2,
  Inbox,
  Info,
  MessageSquare,
  ListPlus,
  Zap,
  Folder,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { PressureHostManager } from "@/features/testlab/legacy/components/perf/pressure-host-manager";
import { PressureHostSelector, pressureWorkerKey } from "@/features/testlab/legacy/components/perf/pressure-host-selector";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Tabs, TabsList, TabsTrigger } from "@/features/testlab/legacy/components/ui/tabs";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/features/testlab/legacy/components/ui/table";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  ResizablePanelGroup,
  ResizablePanel,
  ResizableHandle,
} from "@/features/testlab/legacy/components/ui/resizable";
import type { PanelImperativeHandle, PanelSize } from "react-resizable-panels";
import {
  listPerfScenarios,
  createPerfScenario,
  updatePerfScenario,
  deletePerfScenario,
  reorderPerfScenarios,
  startPerfRun,
  startPerfRunBatch,
  // 运行 API 统一由测试报告右侧视图调用。
  type PerfScenario,
} from "@/features/testlab/legacy/lib/api/perf-tests";
import {
  createFolder,
  updateFolder,
  deleteFolder,
  getFolders,
} from "@/features/testlab/legacy/lib/api/folders";
import type { FolderInfo, FolderCreate } from "@/features/testlab/legacy/lib/api/types";
import { WebFunctionFolderTree } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import type { WebFunctionFolderTreeRef } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import { ScenarioFormDialog, type PerfScenarioFormDraft } from "@/features/testlab/legacy/components/perf/scenario-form-dialog";
import { EndpointPickerDialog } from "@/features/testlab/legacy/components/perf/endpoint-picker-dialog";
import type { APIEndpoint } from "@/features/testlab/legacy/lib/api/api-endpoints";
import { ScenarioDetailDrawer } from "@/features/testlab/legacy/components/perf/scenario-detail-drawer";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { toast } from "sonner";
import {
  ScenarioDndContext,
  ScenarioDragHandle,
  ScenarioSortStatus,
  useSortableScenarioItem,
} from "@/features/testlab/legacy/components/scenario-sort/scenario-dnd";
import { useSortableScenarioTable } from "@/features/testlab/legacy/components/scenario-sort/scenario-sortable-table";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import type { Assistant } from "@langchain/langgraph-sdk";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { reorderAndConfirm } from "@/features/testlab/legacy/lib/scenario-order";
import { PERF_DOMAINS, perfAssistantLabel, type PerfDomain } from "@/features/testlab/perf-domain";
import { CapacityScenarioDialog } from "@/features/testlab/legacy/components/perf/capacity-scenario-dialog";

const FOLDER_TYPE = "perf_scenario";

const TEST_PANEL_WIDTH_KEY = "ui.perfScenarios.testPanelWidth";
const TEST_PANEL_MIN = 200;
const TEST_PANEL_DEFAULT = 300;
const TEST_PANEL_MAX = 480;

const CATEGORY_TABS: { value: string; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "llm", label: "大模型测试" },
  { value: "agent", label: "智能体测试" },
  { value: "business", label: "常规业务" },
];

const CATEGORY_BADGE: Record<string, string> = {
  llm: "bg-purple-100 text-purple-700 border-transparent",
  agent: "bg-amber-100 text-amber-700 border-transparent",
  business: "bg-blue-100 text-blue-700 border-transparent",
};

// 场景设计只负责组织场景进入脚本执行；运行历史统一留给「测试报告」。
function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined) return "-";
  return String(Number(v.toFixed(digits)));
}

function fmtTime(iso?: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
}

function scenarioSummary(s: PerfScenario): string {
  const c = s.config as Record<string, unknown>;
  if (c.engine === "capacity_framework") {
    const forms = Array.isArray(c.forms) ? c.forms : [c.form || "dataset"];
    const dataset = (c.workloads as any)?.dataset;
    return `${c.model || "待配置模型"} · ${forms.map((form: unknown) => form === "agent" ? "AGENT 五轮" : `DATASET ${dataset?.input_tokens ?? "8K"}/${dataset?.output_tokens ?? "1K"}`).join(" + ")}`;
  }
  if (s.category === "llm") return `${c.model || "平台默认模型"}`;
  if (s.category === "agent") return `${c.graph_id || "api_agent"}`;
  return `${c.method || "GET"} ${c.url || ""}`;
}

function PerfScenarioOrderRow({
  scenario: s,
  sortingEnabled,
  selected,
  busy,
  folderName,
  onSelect,
  onCheck,
  onRun,
  onEdit,
  onMove,
  onDelete,
}: {
  scenario: PerfScenario;
  sortingEnabled: boolean;
  selected: boolean;
  busy: string | null;
  folderName?: string;
  onSelect: () => void;
  onCheck: (checked: boolean) => void;
  onRun: () => void;
  onEdit: () => void;
  onMove: () => void;
  onDelete: () => void;
}) {
  const c = s.config as Record<string, unknown>;
  const sortable = useSortableScenarioItem(s.id, !sortingEnabled);
  return (
    <TableRow
      ref={sortable.setNodeRef}
      style={sortable.style}
      className="cursor-pointer"
      title="点击查看测试用例与测试脚本"
      data-state={selected ? "selected" : undefined}
      onClick={onSelect}
    >
      <TableCell onClick={(event) => event.stopPropagation()}>
        <Checkbox checked={selected} onCheckedChange={(value) => onCheck(value === true)} aria-label={`选择 ${s.identifier}`} />
      </TableCell>
      <TableCell onClick={(event) => event.stopPropagation()}>
        <ScenarioDragHandle name={s.name} disabled={!sortingEnabled} attributes={sortable.attributes} listeners={sortable.listeners} />
      </TableCell>
      <TableCell className="whitespace-nowrap font-mono text-xs">{s.identifier}</TableCell>
      <TableCell>
        <div className="max-w-[320px] truncate font-medium" title={s.name}>{s.name}</div>
        <div className="mt-0.5 flex max-w-[320px] items-center gap-1.5 text-xs text-muted-foreground">
          {s.description && <span className="truncate">{s.description}</span>}
          {s.folder_id && folderName && <Badge variant="outline" className="shrink-0 whitespace-nowrap px-1 py-0 text-[10px]">文件夹:{folderName}</Badge>}
        </div>
      </TableCell>
      <TableCell className="whitespace-nowrap"><Badge className={`whitespace-nowrap text-xs ${CATEGORY_BADGE[s.category] ?? ""}`}>{s.config.engine === "capacity_framework" ? "产能极限" : s.category_label}</Badge></TableCell>
      <TableCell className="w-[200px] max-w-[200px] truncate font-mono text-xs" title={scenarioSummary(s)}>{scenarioSummary(s)}</TableCell>
      <TableCell className="whitespace-nowrap text-sm text-muted-foreground">
        {s.config.engine === "capacity_framework" ? (
          <span>自治 {String((c.scan as any)?.start_concurrency ?? "-")}~{String((c.scan as any)?.end_concurrency ?? "-")} 并发</span>
        ) : Array.isArray(c.concurrency) ? (
          <span className="inline-flex items-center gap-1"><Badge variant="outline" className="whitespace-nowrap text-xs">扫荡×{c.concurrency.length}</Badge><span>{c.concurrency[0]}~{c.concurrency[c.concurrency.length - 1]}并发</span></span>
        ) : <span>{fmtNum(c.concurrency as number, 0)} 并发</span>}
        <span className="ml-1.5">· {s.config.engine === "capacity_framework" ? `每档${String((c.scan as any)?.measure_s ?? "-")}s` : `${fmtNum(c.duration_seconds as number, 0)}s`}</span>
      </TableCell>
      <TableCell className="whitespace-nowrap text-right">
        <div className="flex justify-end gap-1 flex-nowrap" onClick={(event) => event.stopPropagation()}>
          <Button size="sm" variant="ghost" title="详情与压测脚本" onClick={onSelect}><Info className="h-3.5 w-3.5" /></Button>
          <Button size="sm" variant="outline" disabled={busy !== null} onClick={onRun}>{busy === `run-${s.id}` ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Play className="mr-1 h-3.5 w-3.5" />}运行</Button>
          <Button size="sm" variant="ghost" disabled={busy !== null} onClick={onEdit}><Pencil className="h-3.5 w-3.5" /></Button>
          <Button size="sm" variant="ghost" disabled={busy !== null} title="移动到文件夹" onClick={onMove}><Folder className="h-3.5 w-3.5" /></Button>
          <Button size="sm" variant="ghost" disabled={busy !== null} className="text-red-600 hover:text-red-700" onClick={onDelete}><Trash2 className="h-3.5 w-3.5" /></Button>
        </div>
      </TableCell>
    </TableRow>
  );
}

export function PerfScenariosView({ domain }: { domain?: PerfDomain }) {
  const params = useParams();
  const projectId = params.projectId as string;

  const folderTreeRef = React.useRef<WebFunctionFolderTreeRef>(null);

  // 拖拽调宽持久化
  const testPanelRef = React.useRef<PanelImperativeHandle | null>(null);
  React.useEffect(() => {
    const saved = Number(window.localStorage.getItem(TEST_PANEL_WIDTH_KEY));
    if (Number.isFinite(saved) && saved >= TEST_PANEL_MIN && saved <= TEST_PANEL_MAX) {
      testPanelRef.current?.resize(saved);
    }
  }, []);
  const handleTestPanelResize = React.useCallback((size: PanelSize) => {
    window.localStorage.setItem(TEST_PANEL_WIDTH_KEY, String(Math.round(size.inPixels)));
  }, []);

  const [category, setCategory] = React.useState<string>(domain || "all");
  const [search, setSearch] = React.useState("");
  const [searchInput, setSearchInput] = React.useState("");
  const [scenarios, setScenarios] = React.useState<PerfScenario[]>([]);
  // 场景列表翻页(2026-11-10 用户定:滚改翻页,12 条/页)
  const SCENARIO_PAGE_SIZE = 12;
  const [scenarioPage, setScenarioPage] = React.useState(1);
  // 不再保留最近运行状态或最近运行列表的拉取逻辑。
  const [loading, setLoading] = React.useState(true);

  // 文件夹
  const [selectedFolderId, setSelectedFolderId] = React.useState<string | null>(null);
  const [selectedFolderName, setSelectedFolderName] = React.useState<string | undefined>();
  const [folderNames, setFolderNames] = React.useState<Record<string, string>>({});
  const [folderDialogOpen, setFolderDialogOpen] = React.useState(false);
  const [editingFolder, setEditingFolder] = React.useState<FolderInfo | null>(null);
  const [folderParentId, setFolderParentId] = React.useState<string | undefined>();
  const [folderFormData, setFolderFormData] = React.useState<FolderCreate>({ name: "", description: "" });
  const [deleteFolderDialogOpen, setDeleteFolderDialogOpen] = React.useState(false);
  const [deletingFolder, setDeletingFolder] = React.useState<FolderInfo | null>(null);

  // 批量勾选
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());

  // 移动到文件夹(单个或批量)
  const [moveDialogOpen, setMoveDialogOpen] = React.useState(false);
  const [movingScenario, setMovingScenario] = React.useState<PerfScenario | null>(null);
  const [batchMoveCount, setBatchMoveCount] = React.useState(0);
  const [moveTargetFolderId, setMoveTargetFolderId] = React.useState<string>("__root__");
  const [moveFolderOptions, setMoveFolderOptions] = React.useState<{ id: string; label: string }[]>([]);

  const [formOpen, setFormOpen] = React.useState(false);
  const [capacityOpen, setCapacityOpen] = React.useState(false);
  const [runningCapacity, setRunningCapacity] = React.useState<PerfScenario | null>(null);
  const [editing, setEditing] = React.useState<PerfScenario | null>(null);
  const [pickerOpen, setPickerOpen] = React.useState(false);
  const [draft, setDraft] = React.useState<Partial<PerfScenarioFormDraft> | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<PerfScenario | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [scenarioDetail, setScenarioDetail] = React.useState<PerfScenario | null>(null);

  const [workerId, setWorkerId] = React.useState("");
  const [workerManagerVersion, setWorkerManagerVersion] = React.useState(0);
  const handleWorkerChanged = React.useCallback(() => {
    setWorkerManagerVersion(prev => prev + 1);
  }, []);
  React.useEffect(() => {
    let saved = "";
    try { saved = window.localStorage.getItem(pressureWorkerKey(projectId)) || ""; } catch { saved = ""; }
    setWorkerId(saved);
  }, [projectId]);
  const selectWorker = React.useCallback((identifier: string) => {
    setWorkerId(identifier);
    try { window.localStorage.setItem(pressureWorkerKey(projectId), identifier); } catch { /* memory only */ }
  }, [projectId]);
  const { openChat } = useAIChatPanel();
  const buildAssistant = React.useCallback((): Assistant => {
    const agentSlug = domain ? PERF_DOMAINS[domain].agentSlug : "perf_agent";
    return {
      assistant_id: agentSlug,
      graph_id: agentSlug,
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
      name: perfAssistantLabel(domain),
      context: domain ? {perf_domain: domain} : {},
    };
  }, [projectId, domain]);

  const loadScenarios = React.useCallback(async () => {
    try {
      const data = await listPerfScenarios(projectId, {
        category: category === "all" ? undefined : category,
        search: search || undefined,
        folder_id: selectedFolderId || undefined,
      });
      setScenarios(data.items);
      setScenarioPage(1);
      return data.items;
    } catch (e) {
      toast.error("加载场景失败: " + (e as Error).message);
      return undefined;
    }
  }, [projectId, category, search, selectedFolderId]);

  const canReorder = Boolean(selectedFolderId && category === "all" && !search.trim());
  const handleReorderScenarios = React.useCallback(async (orderedIds: string[]) => {
    if (orderedIds.length === 0) {
      return await loadScenarios();
    }
    if (!canReorder || !selectedFolderId) {
      throw new Error("请进入完整直属文件夹，并清除搜索与类别筛选后排序");
    }
    if (scenarios.some((scene) => scene.folder_id !== selectedFolderId)) {
      throw new Error("排序列表不是当前文件夹的完整直属场景");
    }
    const confirmed = await reorderAndConfirm({
      projectIdentifier: projectId,
      folderId: selectedFolderId,
      previous: scenarios,
      orderedIds,
      save: (identifier, folderId, items) => reorderPerfScenarios(identifier, folderId!, items),
    });
    setScenarios(confirmed);
    return confirmed;
  }, [projectId, selectedFolderId, scenarios, canReorder, loadScenarios]);

  // 拉平文件夹树(含嵌套),构建 id->路径 与移动选项
  const loadFolderOptions = React.useCallback(async (): Promise<{ id: string; label: string }[]> => {
    const options: { id: string; label: string }[] = [];
    const walk = async (parentId: string | undefined, prefix: string, depth: number) => {
      if (depth > 6) return;
      const res = parentId
        ? await getFolders(projectId, FOLDER_TYPE, parentId)
        : await getFolders(projectId, FOLDER_TYPE);
      const list: FolderInfo[] = res.data || [];
      for (const folder of list) {
        const label = prefix ? `${prefix} / ${folder.name}` : folder.name;
        options.push({ id: folder.id, label });
        await walk(folder.id, label, depth + 1);
      }
    };
    await walk(undefined, "", 0);
    return options;
  }, [projectId]);

  const loadFolderNames = React.useCallback(async () => {
    try {
      const options = await loadFolderOptions();
      const map: Record<string, string> = {};
      for (const o of options) map[o.id] = o.label;
      setFolderNames(map);
    } catch {
      /* 静默 */
    }
  }, [loadFolderOptions]);

  React.useEffect(() => { loadFolderNames(); }, [loadFolderNames]);

  // 文件夹 CRUD
  const handleSelectFolder = (folder: FolderInfo | null) => {
    setSelectedFolderId(folder?.id || null);
    setSelectedFolderName(folder?.name);
  };

  const handleSubmitFolder = async () => {
    if (!folderFormData.name.trim()) { toast.error("文件夹名称不能为空"); return; }
    try {
      setBusy("folder");
      if (editingFolder) {
        const res = await updateFolder(projectId, editingFolder.id, folderFormData);
        toast.success("文件夹已更新");
        setFolderDialogOpen(false);
        if (res.data) folderTreeRef.current?.updateFolderLocally(editingFolder.id, res.data);
        await loadFolderNames();
      } else {
        const res = await createFolder(projectId, {
          ...folderFormData, parent_id: folderParentId, folder_type: FOLDER_TYPE,
        });
        toast.success("文件夹已创建");
        setFolderDialogOpen(false);
        if (res.data) folderTreeRef.current?.addFolderLocally(res.data, folderParentId || null);
        await loadFolderNames();
      }
    } catch (e) {
      toast.error("操作失败: " + (e as Error).message);
    } finally { setBusy(null); }
  };

  const handleDeleteFolder = async () => {
    if (!deletingFolder) return;
    try {
      setBusy("folder");
      await deleteFolder(projectId, deletingFolder.id);
      toast.success("文件夹已删除");
      setDeletingFolder(null);
      setDeleteFolderDialogOpen(false);
      if (selectedFolderId === deletingFolder.id) { setSelectedFolderId(null); setSelectedFolderName(undefined); }
      folderTreeRef.current?.refresh();
      loadScenarios();
      loadFolderNames();
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally { setBusy(null); }
  };

  // 勾选管理(切文件夹/类别/搜索后清空,避免误操作不可见行)
  const toggleSelect = (id: string, checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id); else next.delete(id);
      return next;
    });
  };
  const allChecked = scenarios.length > 0 && scenarios.every((s) => selectedIds.has(s.id));
  const someChecked = scenarios.some((s) => selectedIds.has(s.id));

  // 翻页切片:数据刷新/换文件夹回第 1 页
  const scenarioTotalPages = Math.max(1, Math.ceil(scenarios.length / SCENARIO_PAGE_SIZE));
  const safeScenarioPage = Math.min(scenarioPage, scenarioTotalPages);
  const scenarioPageStart = (safeScenarioPage - 1) * SCENARIO_PAGE_SIZE;
  const sortingTable = useSortableScenarioTable({
    scenarios,
    page: safeScenarioPage,
    pageSize: SCENARIO_PAGE_SIZE,
    saveOrder: canReorder ? handleReorderScenarios : undefined,
    disabled: !canReorder,
  });
  const toggleSelectAll = (checked: boolean) => {
    setSelectedIds(() => (checked ? new Set(scenarios.map((s) => s.id)) : new Set()));
  };
  React.useEffect(() => { setSelectedIds(new Set()); }, [selectedFolderId, category, search]);

  // 移动场景到文件夹(单个或批量)
  const openMoveDialog = async (s: PerfScenario) => {
    setMovingScenario(s);
    setBatchMoveCount(0);
    setMoveTargetFolderId(s.folder_id || "__root__");
    setMoveFolderOptions(await loadFolderOptions());
    setMoveDialogOpen(true);
  };

  const openBatchMoveDialog = async () => {
    setMovingScenario(null);
    setBatchMoveCount(selectedIds.size);
    setMoveTargetFolderId(selectedFolderId || "__root__");
    setMoveFolderOptions(await loadFolderOptions());
    setMoveDialogOpen(true);
  };

  const handleMoveScenario = async () => {
    const targets = movingScenario ? [movingScenario.id] : Array.from(selectedIds);
    if (!targets.length) return;
    try {
      setBusy("move");
      const fid = moveTargetFolderId === "__root__" ? null : moveTargetFolderId;
      const failed: string[] = [];
      for (const id of targets) {
        try {
          await updatePerfScenario(projectId, id, { folder_id: fid });
        } catch {
          failed.push(id);
        }
      }
      const dest = fid ? folderNames[fid] || "目标文件夹" : "全部场景";
      if (failed.length === 0) {
        toast.success(targets.length === 1 ? `已移动到${dest}` : `已将 ${targets.length} 个场景归纳到${dest}`);
      } else {
        toast.error(`成功 ${targets.length - failed.length} 个,失败 ${failed.length} 个`);
      }
      setMoveDialogOpen(false);
      setMovingScenario(null);
      setSelectedIds(new Set());
      loadScenarios();
      loadFolderNames();
      folderTreeRef.current?.refresh();
    } catch (e) {
      toast.error("移动失败: " + (e as Error).message);
    } finally { setBusy(null); }
  };

  const loadAll = React.useCallback(async () => {
    setLoading(true);
    await loadScenarios();
    setLoading(false);
  }, [loadScenarios]);

  React.useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handlePickEndpoint = (ep: APIEndpoint) => {
    const label = ep.display_name || ep.summary || ep.path;
    setDraft({
      name: `${label} 压测`,
      method: ep.method,
      url: ep.path,
      description: `来源接口:${ep.method} ${ep.path}(API 接口库)`,
    });
    setEditing(null);
    setPickerOpen(false);
    setFormOpen(true);
    if (ep.path.startsWith("/")) {
      toast.info("已预填方法与路径,请在表单里补全目标主机地址(如 http://host:port)");
    }
  };

  const handleBatchCreateEndpoints = async (eps: APIEndpoint[], host: string) => {
    const base = host.replace(/\/+$/, "");
    let ok = 0;
    const failed: string[] = [];
    for (const ep of eps) {
      const label = ep.display_name || ep.summary || ep.path;
      const url = base && ep.path.startsWith("/") ? `${base}${ep.path}` : ep.path;
      try {
        await createPerfScenario(projectId, {
          name: `${label} 压测`,
          category: "business",
          description: `来源接口:${ep.method} ${ep.path}(API 接口库,批量创建)`,
          config: { method: ep.method, url },
        });
        ok += 1;
      } catch {
        failed.push(label);
      }
    }
    setPickerOpen(false);
    loadScenarios();
    if (failed.length === 0) {
      toast.success(`已批量创建 ${ok} 个压测场景`);
      if (!base && eps.some((e) => e.path.startsWith("/"))) {
        toast.info("部分场景 URL 只有路径,请编辑场景补全目标主机地址后再执行");
      }
    } else {
      toast.error(`成功 ${ok} 个,失败 ${failed.length} 个:${failed.slice(0, 3).join("、")}${failed.length > 3 ? " 等" : ""}`);
    }
  };

  const handleRun = async (s: PerfScenario) => {
    if (!workerId) { toast.error("请先选择压测机"); return; }
    if (s.config.engine === "capacity_framework") { setRunningCapacity(s); return; }
    setBusy(`run-${s.id}`);
    try {
      const run = await startPerfRun(projectId, s.id, workerId);
      toast.success(`已启动压测 ${run.identifier}`);
      // 执行只刷新场景状态；记录由报告页按需读取。
    } catch (e) {
      toast.error("启动失败: " + (e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  // 批量执行:整批共享 group_id,报告页合并展示为一条记录
  const [batchRunning, setBatchRunning] = React.useState(false);
  const handleBatchRun = async () => {
    const targets = scenarios.filter((s) => selectedIds.has(s.id));
    if (targets.length === 0) return;
    if (!workerId) { toast.error("请先选择压测机"); return; }
    setBatchRunning(true);
    try {
      const result = await startPerfRunBatch(projectId, targets.map((s) => s.id), workerId);
      setSelectedIds(new Set());
      // 执行只刷新场景状态；记录由报告页按需读取。
      toast.success(`已批量启动 ${result.total} 个压测场景,报告页将合并为一条运行记录`);
    } catch (e) {
      toast.error("批量启动失败: " + (e as Error).message);
    } finally {
      setBatchRunning(false);
    }
  };

  const confirmDeleteScenario = async () => {
    const s = deleteTarget;
    if (!s) return;
    setBusy(`del-${s.id}`);
    try {
      await deletePerfScenario(projectId, s.id);
      toast.success(`场景 ${s.identifier} 已删除`);
      setDeleteTarget(null);
      loadScenarios();
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const { sorting, visible } = sortingTable;

  return (
    <div data-layout="responsive-panels" className="testlab-workspace relative flex min-h-0 overflow-hidden rounded-lg border bg-card">
      <ResizablePanelGroup orientation="horizontal" className="h-full w-full">
        {/* 左侧文件夹面板 */}
        <ResizablePanel
          panelRef={testPanelRef}
          defaultSize={TEST_PANEL_DEFAULT}
          minSize={TEST_PANEL_MIN}
          maxSize={TEST_PANEL_MAX}
          onResize={handleTestPanelResize}
        >
          <div className="h-full border-r bg-muted/10 flex flex-col">
            <div className="p-3 border-b bg-background">
              <div className="flex items-center justify-between">
                <h3 className="font-semibold flex items-center gap-2">
                  <Zap className="h-4 w-4 text-blue-500" />
                  场景管理
                </h3>
              </div>
            </div>
            <div className="flex-1 overflow-hidden">
              <WebFunctionFolderTree
                ref={folderTreeRef}
                projectId={projectId}
                folderType={FOLDER_TYPE}
                rootLabel="全部场景"
                selectedFolderId={selectedFolderId}
                onSelectFolder={handleSelectFolder}
                onCreateFolder={(parentId) => {
                  setEditingFolder(null);
                  setFolderParentId(parentId);
                  setFolderFormData({ name: "", description: "" });
                  setFolderDialogOpen(true);
                }}
                onEditFolder={(folder) => {
                  setEditingFolder(folder);
                  setFolderParentId(undefined);
                  setFolderFormData({ name: folder.name, description: folder.description || "" });
                  setFolderDialogOpen(true);
                }}
                onDeleteFolder={(folder) => {
                  setDeletingFolder(folder);
                  setDeleteFolderDialogOpen(true);
                }}
              />
            </div>
          </div>
        </ResizablePanel>
        <ResizableHandle withHandle className="w-1 bg-border hover:bg-primary/20" />

        {/* 右侧主区域 */}
        <ResizablePanel minSize="40%">
          <div className="h-full flex flex-col min-h-0 bg-background overflow-y-auto">
            <div className="space-y-5 p-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">
            {selectedFolderName || `${domain ? PERF_DOMAINS[domain].title : "性能测试"} · 场景设计`}
          </h2>
          <p className="text-sm text-muted-foreground">
            {selectedFolderId ? `${scenarios.length} 个场景` : "管理压测场景并发起执行"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {(!domain || domain === "business") && <Button
            variant="outline"
            title="从 API 测试模块的接口库选择接口,预填创建常规业务压测场景"
            onClick={() => setPickerOpen(true)}
          >
            <ListPlus className="mr-1.5 h-4 w-4" />
            从接口库建场景
          </Button>}
          <PressureHostManager projectId={projectId} onChanged={handleWorkerChanged} />
          {(!domain || domain === "llm") && <Button variant="outline" onClick={() => { setEditing(null); setCapacityOpen(true); }}><Zap className="mr-1.5 h-4 w-4" />新增产能极限场景</Button>}
          <Button
            variant="outline"
            onClick={() => {
              setEditing(null);
              setDraft(null);
              setFormOpen(true);
            }}
          >
            <Plus className="mr-1.5 h-4 w-4" />
            新建场景
          </Button>
          <Button
            title="用自然语言创建压测场景(自动生成测试脚本)、发起/分析压测"
            onClick={() =>
              openChat("perf-tests", buildAssistant(), perfAssistantLabel(domain), () => loadAll(), undefined, "split")
            }
            className="h-9 bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
          >
            <MessageSquare className="mr-1.5 h-4 w-4" />
            AI 助手
          </Button>
        </div>
      </div>

      <div className="border-y border-border/50 py-3">
        <PressureHostSelector projectId={projectId} workerId={workerId} onSelect={selectWorker} refreshToken={workerManagerVersion} />
      </div>

      <div className="flex items-center justify-between gap-3">
        <Tabs value={category} onValueChange={setCategory}>
          <TabsList>
            {CATEGORY_TABS.filter(tab => tab.value !== "agent" && (!domain || tab.value === domain)).map((t) => (
              <TabsTrigger key={t.value} value={t.value}>
                {t.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <form
          className="relative w-64"
          onSubmit={(e) => {
            e.preventDefault();
            setSearch(searchInput.trim());
          }}
        >
          <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="搜索名称/编号,回车确认"
            className="pl-8"
          />
        </form>
      </div>

      {selectedIds.size > 0 && (
        <div className="flex items-center justify-between rounded-lg border border-blue-200 bg-blue-50 px-4 py-2 dark:border-blue-900 dark:bg-blue-950/30">
          <span className="text-sm text-blue-700 dark:text-blue-300">
            已选 <b>{selectedIds.size}</b> 个场景
          </span>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" onClick={handleBatchRun} disabled={batchRunning}>
              {batchRunning ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Play className="mr-1.5 h-3.5 w-3.5" />}
              {batchRunning ? "启动中…" : "批量执行"}
            </Button>
            <Button size="sm" variant="outline" onClick={openBatchMoveDialog}>
              <Folder className="mr-1.5 h-3.5 w-3.5" />
              批量归纳到文件夹
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSelectedIds(new Set())}>
              清空
            </Button>
          </div>
        </div>
      )}

      <div className="rounded-lg border bg-card">
        {loading ? (
          <div className="flex items-center justify-center py-16">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        ) : scenarios.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 text-muted-foreground">
            <Inbox className="mb-3 h-10 w-10" />
            <p className="text-sm">
              {selectedFolderId ? "该文件夹下暂无场景" : "暂无场景,点击右上角「新建场景」开始"}
            </p>
          </div>
        ) : (
          <>
            <ScenarioSortStatus saving={sorting.saving} enabled={sorting.sorting} disabledLabel="请在直属文件夹中清除搜索与类别筛选后排序；分页不限制保存范围" />
            <ScenarioDndContext {...sorting.dndProps} activeLabel={sorting.activeScenario?.name}>
            <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-10" onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    checked={allChecked ? true : someChecked ? "indeterminate" : false}
                    onCheckedChange={(v) => toggleSelectAll(!!v)}
                    aria-label="全选"
                  />
                </TableHead>
                <TableHead className="w-10"><span className="sr-only">排序</span></TableHead>
                <TableHead className="w-24">编号</TableHead>
                <TableHead>场景名称</TableHead>
                <TableHead className="w-24">类别</TableHead>
                <TableHead className="w-[200px]">压测目标</TableHead>
                <TableHead className="w-[210px]">并发 / 时长</TableHead>
                <TableHead className="w-40 text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <SortableContext items={visible.map((scene) => scene.id)} strategy={verticalListSortingStrategy}>
                {visible.map((s) => (
                  <PerfScenarioOrderRow
                    key={s.id}
                    scenario={s}
                    sortingEnabled={sorting.sorting && !sorting.saving}
                    selected={selectedIds.has(s.id)}
                    busy={busy}
                    folderName={s.folder_id ? folderNames[s.folder_id] : undefined}
                    onSelect={() => setScenarioDetail(s)}
                    onCheck={(checked) => toggleSelect(s.id, checked)}
                    onRun={() => handleRun(s)}
                    onEdit={() => { setEditing(s); if (s.config.engine === "capacity_framework") setCapacityOpen(true); else setFormOpen(true); }}
                    onMove={() => openMoveDialog(s)}
                    onDelete={() => setDeleteTarget(s)}
                  />
                ))}
              </SortableContext>
            </TableBody>
          </Table>
            </ScenarioDndContext>
          </>
        )}
        {/* 分页只控制显示；DndContext 不会产生 tbody 与 tr 之间的额外 DOM。 */}
        {scenarios.length > SCENARIO_PAGE_SIZE && (
          <div className="flex items-center justify-between border-t px-4 py-2">
            <div className="text-sm text-muted-foreground">
              显示 {scenarioPageStart + 1} - {Math.min(scenarioPageStart + SCENARIO_PAGE_SIZE, scenarios.length)}, 共 {scenarios.length} 条
            </div>
            <div className="flex gap-1">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setScenarioPage((p) => Math.max(1, p - 1))}
                disabled={safeScenarioPage <= 1}
              >
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setScenarioPage((p) => Math.min(scenarioTotalPages, p + 1))}
                disabled={safeScenarioPage >= scenarioTotalPages}
              >
                下一页
              </Button>
            </div>
          </div>
        )}
      </div>

      {/* 运行历史统一在测试报告中查看，设计页不再混入最近运行。 */}
      <ScenarioFormDialog
        projectId={projectId}
        scenario={editing?.config.engine === "capacity_framework" ? null : editing}
        open={formOpen}
        onOpenChange={setFormOpen}
        onSaved={loadScenarios}
        initialDraft={editing ? null : draft}
        domain={domain || (editing?.category === "agent" ? undefined : "llm")}
      />

      <CapacityScenarioDialog projectId={projectId} open={capacityOpen} onOpenChange={setCapacityOpen} scenario={editing} onSaved={loadScenarios} />

      <Dialog open={runningCapacity !== null} onOpenChange={open => { if (!open && !busy) setRunningCapacity(null); }}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>启动自治产能扫描？</DialogTitle><DialogDescription>这会从已选择的压测机向 {runningCapacity?.config.model as string || "场景模型"} 发出真实模型请求。</DialogDescription></DialogHeader>
          <div className="space-y-2 text-sm leading-6 text-muted-foreground">
            <p>源框架自行控制升档、冷却、停止和原始证据，不由 Agent 逐档驱动。请确认已按生产的固定 IO 和本次 plan 准备真实 usage 校准；缺失时框架将拒绝发流。</p>
            <p>目标：{runningCapacity?.config.base_url as string || "未配置"}；边界并发：{(runningCapacity?.config.scan as any)?.start_concurrency ?? "-"}～{(runningCapacity?.config.scan as any)?.end_concurrency ?? "-"}。</p>
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setRunningCapacity(null)}>返回检查</Button><Button disabled={busy !== null} onClick={async () => {
            if (!runningCapacity) return;
            setBusy(`run-${runningCapacity.id}`);
            try { const run = await startPerfRun(projectId, runningCapacity.id, workerId, undefined, true); toast.success(`已推送产能扫描 ${run.identifier}`); setRunningCapacity(null); }
            catch (e) { toast.error("产能扫描启动失败: " + (e as Error).message); }
            finally { setBusy(null); }
          }}><Play className="mr-1.5 h-4 w-4" />确认发往压测机执行</Button></DialogFooter>
        </DialogContent>
      </Dialog>

      <EndpointPickerDialog
        projectId={projectId}
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        onPick={handlePickEndpoint}
        onBatchCreate={handleBatchCreateEndpoints}
      />

      {/* 详情页不在场景设计中重复展示运行列表。 */}

      <ScenarioDetailDrawer
        projectId={projectId}
        scenario={scenarioDetail}
        open={scenarioDetail !== null}
        onOpenChange={(open) => {
          if (!open) setScenarioDetail(null);
        }}
      />

      <ConfirmDeleteDialog
        open={deleteTarget !== null}
        onOpenChange={(v) => {
          if (!v && !busy) setDeleteTarget(null);
        }}
        title="删除场景?"
        description={deleteTarget ? `将删除「${deleteTarget.name}」(${deleteTarget.identifier}),历史运行记录保留。此操作不可撤销。` : undefined}
        targetLabel={deleteTarget?.name}
        confirmLabel="确认删除"
        cancelLabel="取消"
        onConfirm={confirmDeleteScenario}
        busy={deleteTarget !== null && busy === `del-${deleteTarget.id}`}
      />

      {/* 移动到文件夹对话框(单个或批量) */}
      <Dialog open={moveDialogOpen} onOpenChange={setMoveDialogOpen}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>归纳到文件夹</DialogTitle>
            <DialogDescription>
              {movingScenario
                ? `将「${movingScenario.name}」移动到指定文件夹`
                : `将选中的 ${batchMoveCount} 个场景批量归纳到指定文件夹`}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label>目标文件夹</Label>
            <Select value={moveTargetFolderId} onValueChange={setMoveTargetFolderId}>
              <SelectTrigger><SelectValue placeholder="选择文件夹" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="__root__">全部场景(无文件夹)</SelectItem>
                {moveFolderOptions.map((o) => (
                  <SelectItem key={o.id} value={o.id}>{o.label}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setMoveDialogOpen(false)}>取消</Button>
            <Button onClick={handleMoveScenario} disabled={busy === "move"}>
              {busy === "move" && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              确认移动
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 文件夹创建/编辑对话框 */}
      <Dialog open={folderDialogOpen} onOpenChange={setFolderDialogOpen}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>{editingFolder ? "编辑文件夹" : "新建文件夹"}</DialogTitle>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label>名称</Label>
              <Input
                value={folderFormData.name}
                onChange={(e) => setFolderFormData({ ...folderFormData, name: e.target.value })}
                placeholder="文件夹名称"
              />
            </div>
            <div className="space-y-1">
              <Label>描述(可选)</Label>
              <Input
                value={folderFormData.description || ""}
                onChange={(e) => setFolderFormData({ ...folderFormData, description: e.target.value })}
                placeholder="描述"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFolderDialogOpen(false)}>取消</Button>
            <Button onClick={handleSubmitFolder} disabled={busy === "folder"}>
              {busy === "folder" && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              {editingFolder ? "保存" : "创建"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除文件夹确认 */}
      <ConfirmDeleteDialog
        open={deleteFolderDialogOpen}
        onOpenChange={setDeleteFolderDialogOpen}
        title="删除文件夹?"
        description={deletingFolder ? `将删除文件夹「${deletingFolder.name}」。文件夹需为空才能删除。` : undefined}
        targetLabel={deletingFolder?.name}
        cascadeNote="文件夹需为空才能删除。"
        confirmLabel="确认删除"
        cancelLabel="取消"
        onConfirm={handleDeleteFolder}
        busy={busy === "folder"}
      />
            </div>
          </div>
        </ResizablePanel>
      </ResizablePanelGroup>

      {/* 运行删除仍留在报告或详情入口处理。 */}
    </div>
  );
}

export default function PerfScenariosPage() {
  return <PerfScenariosView />;
}
