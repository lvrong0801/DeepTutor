"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { toast } from "sonner";
import {
  Sparkles,
  MessageSquare,
  RefreshCw,
  FileCode,
  Layers,
  Plug,
  Folder,
} from "lucide-react";
import { WebFunctionFolderTree } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import type { WebFunctionFolderTreeRef } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import { APIScenarioList } from "@/features/testlab/legacy/components/api-tests/api-scenario-list";
import { APIScenarioArtifacts } from "@/features/testlab/legacy/components/api-tests/api-scenario-artifacts";
import { APICaseGenDialog } from "@/features/testlab/legacy/components/api-tests/api-case-gen-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  ResizablePanelGroup,
  ResizablePanel,
  ResizableHandle,
} from "@/features/testlab/legacy/components/ui/resizable";
import type {
  PanelImperativeHandle,
  PanelSize,
} from "react-resizable-panels";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import type { Assistant } from "@langchain/langgraph-sdk";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { apiScenarioApi, reorderAPIScenarios, type APIScenario } from "@/features/testlab/legacy/lib/api/api-scenarios";
import { reorderAndConfirm } from "@/features/testlab/legacy/lib/scenario-order";
import {
  createFolder,
  updateFolder,
  deleteFolder,
  getFolders,
} from "@/features/testlab/legacy/lib/api/folders";
import type { FolderInfo, FolderCreate } from "@/features/testlab/legacy/lib/api/types";

const FOLDER_TYPE = "api_scenario";

// 测试管理栏拖拽调宽:像素尺寸,localStorage 持久化(api/web 场景设计页共用 key)
const TEST_PANEL_WIDTH_KEY = "ui.scenarios.testPanelWidth";
const TEST_PANEL_MIN = 200;
const TEST_PANEL_DEFAULT = 320;
const TEST_PANEL_MAX = 560;

const PRIORITY_COLORS: Record<string, string> = {
  P0: "bg-red-500 text-white",
  P1: "bg-orange-500 text-white",
  P2: "bg-blue-500 text-white",
  P3: "bg-gray-400 text-white",
};

export default function APIScenariosPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const folderTreeRef = React.useRef<WebFunctionFolderTreeRef>(null);

  // 测试管理栏拖拽调宽:挂载后恢复保存的宽度,拖动时持久化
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

  const [scenarios, setScenarios] = React.useState<APIScenario[]>([]);
  const [folderNames, setFolderNames] = React.useState<Record<string, string>>({});
  const [loading, setLoading] = React.useState(true);
  const [selectedFolderId, setSelectedFolderId] = React.useState<string | null>(null);
  const [selectedFolderName, setSelectedFolderName] = React.useState<string | undefined>();
  const [selectedScenarioId, setSelectedScenarioId] = React.useState<string | null>(null);

  // 对话框状态
  const [submitting, setSubmitting] = React.useState(false);
  const [folderDialogOpen, setFolderDialogOpen] = React.useState(false);
  const [editingFolder, setEditingFolder] = React.useState<FolderInfo | null>(null);
  const [folderParentId, setFolderParentId] = React.useState<string | undefined>();
  const [folderFormData, setFolderFormData] = React.useState<FolderCreate>({ name: "", description: "" });
  const [deleteFolderDialogOpen, setDeleteFolderDialogOpen] = React.useState(false);
  const [deletingFolder, setDeletingFolder] = React.useState<FolderInfo | null>(null);
  const [genDialogOpen, setGenDialogOpen] = React.useState(false);

  // 场景重命名 / 移动归属
  const [renameDialogOpen, setRenameDialogOpen] = React.useState(false);
  const [renamingScenario, setRenamingScenario] = React.useState<APIScenario | null>(null);
  const [renameValue, setRenameValue] = React.useState("");
  const [moveDialogOpen, setMoveDialogOpen] = React.useState(false);
  const [movingScenario, setMovingScenario] = React.useState<APIScenario | null>(null);
  const [deleteScenarioDialogOpen, setDeleteScenarioDialogOpen] = React.useState(false);
  const [deletingScenario, setDeletingScenario] = React.useState<APIScenario | null>(null);
  const [batchMoveTargets, setBatchMoveTargets] = React.useState<APIScenario[] | null>(null);
  const [moveTargetFolderId, setMoveTargetFolderId] = React.useState<string>("__root__");
  const [moveFolderOptions, setMoveFolderOptions] = React.useState<{ id: string; label: string }[]>([]);

  const { openChat } = useAIChatPanel();
  const buildAssistant = React.useCallback((): Assistant => ({
    assistant_id: "api_agent",
    graph_id: "api_agent",
    config: {
      configurable: {
        project_identifier: projectId,
        folder_id: selectedFolderId || "",
      },
    },
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    metadata: {},
    version: 1,
    name: "API 测试 AI 助手",
    context: {},
  }), [projectId, selectedFolderId]);

  // 加载场景列表(「全部场景」= 项目全量,文件夹 = 夹内场景)
  const loadScenarios = React.useCallback(async () => {
    try {
      setLoading(true);
      const res = await apiScenarioApi.list(
        projectId,
        selectedFolderId ? { folder_id: selectedFolderId } : {}
      );
      const items = res.items || [];
      setScenarios(items);
      return items;
    } catch (error) {
      console.error("Failed to load api scenarios:", error);
      toast.error("加载场景列表失败");
      return undefined;
    } finally {
      setLoading(false);
    }
  }, [projectId, selectedFolderId]);

  React.useEffect(() => {
    if (projectId) loadScenarios();
  }, [projectId, loadScenarios]);

  const handleReorderScenarios = React.useCallback(async (orderedIds: string[]) => {
    if (orderedIds.length === 0) {
      return await loadScenarios();
    }
    if (!selectedFolderId) throw new Error("请进入同一文件夹后排序");
    if (scenarios.some((scene) => scene.folder_id !== selectedFolderId)) {
      throw new Error("混合视图不保存顺序，请刷新当前文件夹后重试");
    }
    const confirmed = await reorderAndConfirm({
      projectIdentifier: projectId,
      folderId: selectedFolderId,
      previous: scenarios,
      orderedIds,
      save: (identifier, folderId, items) => reorderAPIScenarios(identifier, folderId!, items),
    });
    setScenarios(confirmed);
    return confirmed;
  }, [projectId, scenarios, selectedFolderId, loadScenarios]);

  // AI 助手流完成时的软刷新回调(ref 稳定持有,避免依赖风暴)
  // 2026-11-12 接入 onTestCreated:openChat 第 4 参不再是 undefined,
  // AI 在后台 save_api_scenario/save_api_test_* 完成后,左侧场景列表自动重拉。
  const loadScenariosRef = React.useRef(loadScenarios);
  React.useEffect(() => {
    loadScenariosRef.current = loadScenarios;
  }, [loadScenarios]);
  const handleAITestCreated = React.useCallback(() => {
    loadScenariosRef.current();
  }, []);

  // 拉平 api_scenario 文件夹(含嵌套),构建 id -> 路径名称 map,用于场景行徽标与移动选项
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
    } catch (error) {
      console.error("Failed to load api scenario folder names:", error);
    }
  }, [loadFolderOptions]);

  React.useEffect(() => {
    loadFolderNames();
  }, [loadFolderNames]);

  const handleSelectFolder = (folder: FolderInfo | null) => {
    setSelectedFolderId(folder?.id || null);
    setSelectedFolderName(folder?.name);
    setSelectedScenarioId(null);
  };

  // ---------- 文件夹 CRUD ----------

  const handleSubmitFolder = async () => {
    if (!folderFormData.name.trim()) {
      toast.error("文件夹名称不能为空");
      return;
    }
    try {
      setSubmitting(true);
      if (editingFolder) {
        const response = await updateFolder(projectId, editingFolder.id, folderFormData);
        toast.success("文件夹已更新");
        setFolderDialogOpen(false);
        if (response.success && response.data) {
          folderTreeRef.current?.updateFolderLocally(editingFolder.id, response.data);
          await loadFolderNames();
        }
      } else {
        const response = await createFolder(projectId, {
          ...folderFormData,
          parent_id: folderParentId,
          folder_type: FOLDER_TYPE,
        });
        toast.success("文件夹已创建");
        setFolderDialogOpen(false);
        if (response.success && response.data) {
          folderTreeRef.current?.addFolderLocally(response.data, folderParentId || null);
          await loadFolderNames();
        }
      }
    } catch (error) {
      console.error("Failed to save folder:", error);
      toast.error(editingFolder ? "更新文件夹失败" : "创建文件夹失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteFolder = async () => {
    if (!deletingFolder) return;
    try {
      await deleteFolder(projectId, deletingFolder.id);
      toast.success("文件夹已删除");
      setDeleteFolderDialogOpen(false);
      setDeletingFolder(null);
      if (selectedFolderId === deletingFolder.id) {
        setSelectedFolderId(null);
        setSelectedFolderName(undefined);
        setScenarios([]);
        setSelectedScenarioId(null);
      }
      folderTreeRef.current?.refresh();
      await loadFolderNames();
    } catch (error) {
      console.error("Failed to delete folder:", error);
      toast.error(error instanceof Error && error.message ? error.message : "删除文件夹失败");
    }
  };

  // ---------- 场景重命名 / 移动 ----------

  const handleRenameScenario = (scenario: APIScenario) => {
    setRenamingScenario(scenario);
    setRenameValue(scenario.name || "");
    setRenameDialogOpen(true);
  };

  const handleSubmitRename = async () => {
    if (!renamingScenario) return;
    const value = renameValue.trim();
    if (!value) {
      toast.error("场景名称不能为空");
      return;
    }
    try {
      setSubmitting(true);
      await apiScenarioApi.update(projectId, renamingScenario.id, { name: value });
      toast.success("场景名称已更新");
      const renamedId = renamingScenario.id;
      setRenameDialogOpen(false);
      setRenamingScenario(null);
      setScenarios((prev) => prev.map((s) => (s.id === renamedId ? { ...s, name: value } : s)));
    } catch (error: any) {
      console.error("Failed to rename scenario:", error);
      toast.error(`重命名失败: ${error.message || "Unknown error"}`);
    } finally {
      setSubmitting(false);
    }
  };

  const handleInlineRename = async (scenarioId: string, newName: string) => {
    try {
      await apiScenarioApi.update(projectId, scenarioId, { name: newName });
      setScenarios((prev) => prev.map((s) => (s.id === scenarioId ? { ...s, name: newName } : s)));
      toast.success("场景名称已更新");
    } catch (error: any) {
      toast.error(`重命名失败: ${error?.message || "Unknown error"}`);
      throw error;
    }
  };

  // ---------- 场景删除 ----------

  const handleDeleteScenario = (scenario: APIScenario) => {
    setDeletingScenario(scenario);
    setDeleteScenarioDialogOpen(true);
  };

  const confirmDeleteScenario = async () => {
    if (!deletingScenario) return;
    try {
      setSubmitting(true);
      await apiScenarioApi.remove(projectId, deletingScenario.id);
      toast.success(`场景「${deletingScenario.name}」已删除`);
      const deletedId = deletingScenario.id;
      setDeleteScenarioDialogOpen(false);
      setDeletingScenario(null);
      if (selectedScenarioId === deletedId) setSelectedScenarioId(null);
      await loadScenarios();
    } catch (error) {
      console.error("Failed to delete scenario:", error);
      toast.error(error instanceof Error && error.message ? error.message : "删除场景失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleMoveScenario = (scenario: APIScenario) => {
    setBatchMoveTargets(null);
    setMovingScenario(scenario);
    setMoveTargetFolderId(scenario.folder_id || "__root__");
    setMoveFolderOptions([]);
    setMoveDialogOpen(true);
    loadFolderOptions()
      .then(setMoveFolderOptions)
      .catch((error) => {
        console.error("Failed to load folders:", error);
        toast.error("加载文件夹列表失败");
      });
  };

  const handleBatchMoveScenarios = (targets: APIScenario[]) => {
    if (targets.length === 0) return;
    setMovingScenario(null);
    setBatchMoveTargets(targets);
    setMoveTargetFolderId("__root__");
    setMoveFolderOptions([]);
    setMoveDialogOpen(true);
    loadFolderOptions()
      .then(setMoveFolderOptions)
      .catch((error) => {
        console.error("Failed to load folders:", error);
        toast.error("加载文件夹列表失败");
      });
  };

  // 批量执行勾选场景下所有用例:api-case-gen 后端 batch-run 接口
  const handleBatchRunScenarios = async (targets: APIScenario[]) => {
    if (targets.length === 0) return;
    try {
      const result = await apiScenarioApi.batchRun(
        projectId,
        targets.map((s) => s.id)
      );
      const skipped = result.skipped_no_script || 0;
      const triggered = result.triggered || 0;
      if (triggered === 0 && skipped > 0) {
        toast.warning(`已勾选 ${targets.length} 个场景,共 ${result.total_cases} 条用例均无脚本,已跳过`);
      } else if (skipped > 0) {
        toast.success(
          `已提交 ${triggered} 条用例执行,跳过 ${skipped} 条无脚本用例;详细进度请到「运行历史」查看`
        );
      } else {
        toast.success(`已提交 ${triggered} 条用例执行;详细进度请到「运行历史」查看`);
      }
    } catch (error: any) {
      console.error("Failed to batch run api scenarios:", error);
      toast.error(`批量执行失败: ${error?.message || "Unknown error"}`);
    }
  };

  // ---------- 三点菜单单场景操作(对齐 web-tests) ----------

  const handleViewScenario = (scenario: APIScenario) => {
    setSelectedScenarioId(scenario.id);
  };

  const handleViewScenarioCases = (scenario: APIScenario) => {
    setSelectedScenarioId(scenario.id);
  };

  const handleRunScenario = (scenario: APIScenario) => {
    void handleBatchRunScenarios([scenario]);
  };

  const handleSubmitMove = async () => {
    const targets = batchMoveTargets ?? (movingScenario ? [movingScenario] : []);
    if (targets.length === 0) return;
    const targetFolderId = moveTargetFolderId === "__root__" ? null : moveTargetFolderId;
    try {
      setSubmitting(true);
      let movedIds: Set<string>;
      if (batchMoveTargets) {
        await apiScenarioApi.batchMove(projectId, batchMoveTargets.map((s) => s.id), targetFolderId);
        movedIds = new Set(batchMoveTargets.map((s) => s.id));
      } else {
        await apiScenarioApi.update(projectId, movingScenario!.id, { folder_id: targetFolderId });
        movedIds = new Set([movingScenario!.id]);
      }
      setMoveDialogOpen(false);
      setMovingScenario(null);
      setBatchMoveTargets(null);
      toast.success(
        targetFolderId
          ? `已将 ${movedIds.size} 个场景归纳到指定文件夹`
          : `已将 ${movedIds.size} 个场景移出文件夹`
      );
      if (selectedFolderId && targetFolderId !== selectedFolderId) {
        // 当前正在浏览某文件夹,场景被移出后从列表移除
        setScenarios((prev) => prev.filter((s) => !movedIds.has(s.id)));
      } else {
        setScenarios((prev) =>
          prev.map((s) => (movedIds.has(s.id) ? { ...s, folder_id: targetFolderId } : s))
        );
      }
      folderTreeRef.current?.refresh();
    } catch (error: any) {
      console.error("Failed to move scenarios:", error);
      toast.error(`移动失败: ${error?.message || "Unknown error"}`);
    } finally {
      setSubmitting(false);
    }
  };

  // ---------- AI 生成 ----------

  const handleAIGenerate = (prompt: string) => {
    openChat("api-tests", buildAssistant(), "API 测试 AI 助手", handleAITestCreated, prompt, "split");
  };

  return (
    <>
      <div data-layout="responsive-panels" className="testlab-workspace relative flex min-h-0 overflow-hidden rounded-lg border bg-card">
        <ResizablePanelGroup orientation="horizontal" className="h-full w-full">
          {/* 左侧面板(可拖拽调宽) */}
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
                  <Plug className="h-4 w-4 text-blue-500" />
                  测试管理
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
                  setFolderFormData({
                    name: folder.name,
                    description: folder.description || "",
                  });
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

          {/* 中间主区域 */}
          <ResizablePanel minSize="40%">
          <div className="h-full flex flex-col min-h-0 bg-background">
            {/* 工具栏 — 2026-11-09 对齐 web-tests: 取消 mr-10, 紧凑 padding, 字号分级 */}
            <div className="flex items-center justify-between border-b px-3 2xl:px-4 py-2 2xl:py-3 bg-muted/20">
              <div className="flex items-center gap-2 min-w-0">
                <Layers className="h-4 w-4 2xl:h-5 2xl:w-5 text-blue-500 shrink-0" />
                <div className="min-w-0">
                  <h2 className="text-sm 2xl:text-base font-semibold truncate">
                    {selectedFolderName || "全部场景"}
                  </h2>
                  <p className="text-[11px] 2xl:text-xs text-muted-foreground">
                    {scenarios.length} 个场景
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-1.5 2xl:gap-2 shrink-0">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setGenDialogOpen(true)}
                  className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                >
                  <Sparkles className="mr-2 h-4 w-4" />
                  AI 智能生成
                </Button>
                <Button
                  size="sm"
                  title="对话增删改查用例、驱动四阶段管线批量生成"
                  onClick={() => openChat("api-tests", buildAssistant(), "API 测试 AI 助手", handleAITestCreated, undefined, "split")}
                  className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                >
                  <MessageSquare className="mr-2 h-4 w-4" />
                  AI 助手
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => loadScenarios()}
                >
                  <RefreshCw className="h-4 w-4" />
                </Button>
              </div>
            </div>

            {/* 场景列表:整页高度归列表,选中行内手风琴展开详情+成果物(对齐 web-tests) */}
            <div className="flex-1 min-h-0 overflow-hidden">
              <APIScenarioList
                scenarios={scenarios}
                loading={loading}
                onReorderScenarios={selectedFolderId ? handleReorderScenarios : undefined}
                selectedId={selectedScenarioId}
                onSelectScenario={setSelectedScenarioId}
                onRenameScenario={handleRenameScenario}
                onInlineRename={handleInlineRename}
                folderNames={folderNames}
                onMoveScenario={handleMoveScenario}
                onDeleteScenario={handleDeleteScenario}
                onBatchMoveScenarios={handleBatchMoveScenarios}
                onBatchRunScenarios={handleBatchRunScenarios}
                projectId={projectId}
                onAIGenerated={() => loadScenarios()}
                onViewScenario={handleViewScenario}
                onViewScenarioCases={handleViewScenarioCases}
                onRunScenario={handleRunScenario}
                renderExpanded={(s) => (
                  <div className="space-y-4">
                    {/* 场景详情信息卡 */}
                    <div className="rounded-lg border-2 bg-gradient-to-r from-blue-50 to-purple-50 dark:from-blue-950/30 dark:to-purple-950/30 p-4 shadow-sm">
                      <div className="flex items-start justify-between">
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-3 mb-2">
                            <FileCode className="h-5 w-5 text-blue-500 shrink-0" />
                            <h3 className="text-lg font-semibold truncate">{s.name}</h3>
                            {s.priorities.map((p) => (
                              <Badge key={p} className={`shrink-0 text-xs ${PRIORITY_COLORS[p] ?? "bg-gray-500 text-white"}`}>
                                {p}
                              </Badge>
                            ))}
                            {s.folder_id && folderNames[s.folder_id] && (
                              <Badge variant="outline" className="shrink-0 text-xs font-normal">
                                <Folder className="mr-1 h-3 w-3" />
                                {folderNames[s.folder_id]}
                              </Badge>
                            )}
                          </div>
                          <div className="flex items-center gap-4 ml-8 text-sm text-muted-foreground">
                            <span>用例 {s.total_cases} 条</span>
                            <span>已生成脚本 {s.with_script_count} 条</span>
                            {s.created_at && (
                              <span>创建于 {new Date(s.created_at).toLocaleString()}</span>
                            )}
                          </div>
                        </div>
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() => setSelectedScenarioId(null)}
                          className="shrink-0"
                        >
                          收起详情
                        </Button>
                      </div>
                    </div>

                    {/* 测试成果物 */}
                    <APIScenarioArtifacts
                      key={`${s.id}:${s.name}`}
                      projectId={projectId}
                      scenarioName={s.name}
                      onChanged={loadScenarios}
                    />
                  </div>
                )}
              />
            </div>
          </div>
          </ResizablePanel>
        </ResizablePanelGroup>
      </div>

      {/* AI 智能生成对话框 */}
      <APICaseGenDialog
        open={genDialogOpen}
        onOpenChange={setGenDialogOpen}
        projectId={projectId}
        onGenerate={handleAIGenerate}
      />

      {/* 文件夹对话框 */}
      <Dialog open={folderDialogOpen} onOpenChange={setFolderDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editingFolder ? "编辑文件夹" : "新建文件夹"}</DialogTitle>
            <DialogDescription>
              {editingFolder ? "编辑文件夹信息" : "创建一个新的场景文件夹"}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="folder-name">名称</Label>
              <Input
                id="folder-name"
                value={folderFormData.name}
                onChange={(e) =>
                  setFolderFormData({ ...folderFormData, name: e.target.value })
                }
                placeholder="请输入文件夹名称"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="folder-description">描述</Label>
              <Textarea
                id="folder-description"
                value={folderFormData.description || ""}
                onChange={(e) =>
                  setFolderFormData({ ...folderFormData, description: e.target.value })
                }
                placeholder="请输入描述(可选)"
                rows={3}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFolderDialogOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmitFolder} disabled={submitting}>
              {submitting ? "保存中..." : editingFolder ? "保存" : "创建"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除文件夹确认对话框 */}
      <ConfirmDeleteDialog
        open={deleteFolderDialogOpen}
        onOpenChange={(v) => {
          setDeleteFolderDialogOpen(v);
          if (!v) setDeletingFolder(null);
        }}
        title="删除文件夹"
        description={`确认删除文件夹「${deletingFolder?.name}」?该操作不可撤销。`}
        targetLabel={deletingFolder?.name}
        confirmLabel="删除"
        cancelLabel="取消"
        onConfirm={handleDeleteFolder}
      />

      {/* 重命名场景对话框 */}
      <Dialog open={renameDialogOpen} onOpenChange={setRenameDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重命名场景</DialogTitle>
            <DialogDescription>
              修改场景名称,场景下所有用例的场景归属将同步更新
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="scenario-name">场景名称</Label>
              <Input
                id="scenario-name"
                value={renameValue}
                onChange={(e) => setRenameValue(e.target.value)}
                placeholder="请输入场景名称"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRenameDialogOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmitRename} disabled={submitting}>
              {submitting ? "保存中..." : "保存"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除场景确认对话框 */}
      <ConfirmDeleteDialog
        open={deleteScenarioDialogOpen}
        onOpenChange={(v) => {
          setDeleteScenarioDialogOpen(v);
          if (!v) setDeletingScenario(null);
        }}
        title="删除场景"
        description={`将删除场景「${deletingScenario?.name}」,此操作不可撤销;场景名下还有用例时会被后端拦截并给出提示。`}
        targetLabel={deletingScenario?.name}
        confirmLabel="确认删除"
        cancelLabel="取消"
        busyLabel="删除中..."
        onConfirm={confirmDeleteScenario}
        busy={submitting}
      />

      {/* 移动场景到文件夹对话框 */}
      <Dialog open={moveDialogOpen} onOpenChange={setMoveDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{batchMoveTargets ? "归纳到文件夹" : "移动到文件夹"}</DialogTitle>
            <DialogDescription>
              {batchMoveTargets
                ? `将勾选的 ${batchMoveTargets.length} 个场景归纳到左侧测试管理的文件夹`
                : `将场景「${movingScenario?.name}」归属到左侧测试管理的文件夹`}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label>目标文件夹</Label>
              <Select value={moveTargetFolderId} onValueChange={setMoveTargetFolderId}>
                <SelectTrigger>
                  <SelectValue placeholder="选择目标文件夹" />
                </SelectTrigger>
                <SelectContent className="z-[95]">
                  <SelectItem value="__root__">未归属(根目录)</SelectItem>
                  {moveFolderOptions.map((opt) => (
                    <SelectItem key={opt.id} value={opt.id}>
                      {opt.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setMoveDialogOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmitMove} disabled={submitting}>
              {submitting ? "保存中..." : "保存"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
