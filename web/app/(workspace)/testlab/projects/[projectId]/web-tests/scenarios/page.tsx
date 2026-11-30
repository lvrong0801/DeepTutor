"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { toast } from "sonner";
import {
  FileCode,
  Sparkles,
  MessageSquare,
  RefreshCw,
  Workflow,
  Layers,
  Plus,
  ChevronRight,
  ChevronDown,
  Play,
  Globe,
  Search,
  X,
  FolderSearch,
} from "lucide-react";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { WebSubFunctionSidebar } from "@/features/testlab/legacy/components/web-tests/web-function-sidebar";
import { WebFunctionFolderTree } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import type { WebFunctionFolderTreeRef } from "@/features/testlab/legacy/components/web-tests/folder-tree";
import { WebFunctionList, WebSubFunctionList } from "@/features/testlab/legacy/components/web-tests";
import { CreateWebFunctionDialog, AIGenerateDialog } from "@/features/testlab/legacy/components/web-tests";
import { EnhancedTestArtifactsPanel } from "@/features/testlab/legacy/components/web-tests/test-artifacts-panel-enhanced";
import { BskDaemonControl } from "@/features/testlab/legacy/components/web-tests/bsk-daemon-control";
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
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerHeader,
  DrawerTitle as DrawerTitleComp,
} from "@/features/testlab/legacy/components/ui/drawer";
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
import { Assistant } from "@langchain/langgraph-sdk";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  filterWebScenarios,
  loadAllWebScenarios,
} from "@/features/testlab/legacy/lib/web-scenario-search";
import {
  listWebFunctions,
  listWebSubFunctions,
  createWebFunction,
  updateWebFunction,
  updateWebSubFunction,
  reorderWebSubFunctions,
  deleteWebFunction,
  deleteWebSubFunction,
  batchRunWebFunctions,
  webSceneDeletionNote,
  type WebFunction,
  type WebSubFunctionDeletionResult,
  type WebSubFunction,
  type CreateWebFunctionRequest,
} from "@/features/testlab/legacy/lib/api/web-functions";
import {
  createFolder,
  updateFolder,
  deleteFolder,
  getFolders,
} from "@/features/testlab/legacy/lib/api/folders";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import type {
  FolderInfo,
  FolderCreate,
} from "@/features/testlab/legacy/lib/api/types";

// Simplified to only function mode
type TestMode = "function";

// 测试管理栏拖拽调宽:像素尺寸,localStorage 持久化(api/web 场景设计页共用 key)
const TEST_PANEL_WIDTH_KEY = "ui.scenarios.testPanelWidth";
const TEST_PANEL_MIN = 200;
const TEST_PANEL_DEFAULT = 320;
const TEST_PANEL_MAX = 560;

export default function WebTestsPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const { t } = useLanguage();

  // 文件夹树 ref
  const folderTreeRef = React.useRef<WebFunctionFolderTreeRef>(null);

  // 模式切换状态 - hardcoded to "function" for now
  const [testMode, setTestMode] = React.useState<TestMode>("function");

  // Web函数测试相关状态
  const [webFunctions, setWebFunctions] = React.useState<WebFunction[]>([]);
  const [webSubFunctions, setWebSubFunctions] = React.useState<WebSubFunction[]>([]);
  // 场景行副标题徽标用的 文件夹 id -> 名称(路径形式"父 / 子")
  const [webFolderNames, setWebFolderNames] = React.useState<Record<string, string>>({});
  const [loading, setLoading] = React.useState(true);
  const [actualTestCasesCounts, setActualTestCasesCounts] = React.useState<Record<string, number>>({});
  const [selectedFolderId, setSelectedFolderId] = React.useState<string | null>(null);
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());
  const [selectedSubFunctionId, setSelectedSubFunctionId] = React.useState<string | null>(null);
  const [showSubFunctionSidebar, setShowSubFunctionSidebar] = React.useState(false);
  const [subFunctionDrawerOpen, setSubFunctionDrawerOpen] = React.useState(false);
  const [selectedWebFunction, setSelectedWebFunction] = React.useState<WebFunction | null>(null);
  const [selectedWebFunctionId, setSelectedWebFunctionId] = React.useState<string | null>(null);
  const [artifactsRefreshTrigger, setArtifactsRefreshTrigger] = React.useState(0);
  const [webExecutionMode, setWebExecutionMode] = React.useState<"headful" | "headless">("headful");
  const [scenarioSearchQuery, setScenarioSearchQuery] = React.useState("");
  const [scenarioSearchData, setScenarioSearchData] = React.useState<WebSubFunction[]>([]);
  const [scenarioSearchLoading, setScenarioSearchLoading] = React.useState(false);
  const [scenarioSearchError, setScenarioSearchError] = React.useState("");
  const [scenarioSearchProjectId, setScenarioSearchProjectId] = React.useState("");
  const [scenarioSearchLoadVersion, setScenarioSearchLoadVersion] = React.useState(0);
  const [scenarioSearchLoadedVersion, setScenarioSearchLoadedVersion] = React.useState(-1);
  const scenarioSearchRequest = React.useRef(0);
  const scenarioSearchInputRef = React.useRef<HTMLInputElement>(null);
  const isSearchingScenarios = scenarioSearchQuery.trim().length > 0;

  // 分页和筛选
  const [page, setPage] = React.useState(1);
  const [pageSize, setPageSize] = React.useState(12);
  const [total, setTotal] = React.useState(0);
  // 场景(子功能)流的总数:与 webFunctions 的 total 分离,分页器用它(2026-11-10 之前混用)
  const [subFunctionsTotal, setSubFunctionsTotal] = React.useState(0);
  const [searchQuery, setSearchQuery] = React.useState("");
  const [formatFilter, setFormatFilter] = React.useState("");

  // 对话框状态
  const [editingWebFunction, setEditingWebFunction] = React.useState<WebFunction | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const [deleteDialogOpen, setDeleteDialogOpen] = React.useState(false);
  const [deletingWebFunction, setDeletingWebFunction] = React.useState<WebFunction | null>(null);
  const [folderDialogOpen, setFolderDialogOpen] = React.useState(false);
  const [editingFolder, setEditingFolder] = React.useState<FolderInfo | null>(null);
  const [folderParentId, setFolderParentId] = React.useState<string | undefined>();
  const [folderFormData, setFolderFormData] = React.useState<FolderCreate>({
    name: "",
    description: "",
  });
  const [deleteFolderDialogOpen, setDeleteFolderDialogOpen] = React.useState(false);
  const [deletingFolder, setDeletingFolder] = React.useState<FolderInfo | null>(null);
  const [createFunctionFolderId, setCreateFunctionFolderId] = React.useState<string | null>(null);
  const [selectedFolderName, setSelectedFolderName] = React.useState<string | undefined>();
  const [createFunctionDialogOpen, setCreateFunctionDialogOpen] = React.useState(false);
  const [aiGenerateDialogOpen, setAiGenerateDialogOpen] = React.useState(false);

  // 场景(子功能)重命名 / 移动归属
  const [renameDialogOpen, setRenameDialogOpen] = React.useState(false);
  const [renamingSubFunction, setRenamingSubFunction] = React.useState<WebSubFunction | null>(null);
  const [renameValue, setRenameValue] = React.useState("");
  const [moveDialogOpen, setMoveDialogOpen] = React.useState(false);
  const [movingSubFunction, setMovingSubFunction] = React.useState<WebSubFunction | null>(null);
  const [deleteSubFunctionDialogOpen, setDeleteSubFunctionDialogOpen] = React.useState(false);
  const [deletingSubFunction, setDeletingSubFunction] = React.useState<WebSubFunction | null>(null);
  const [sceneDeletionPreview, setSceneDeletionPreview] = React.useState<WebSubFunctionDeletionResult | null>(null);
  const [sceneDeletionPreviewLoading, setSceneDeletionPreviewLoading] = React.useState(false);
  const [sceneDeletionError, setSceneDeletionError] = React.useState("");
  const [batchMoveTargets, setBatchMoveTargets] = React.useState<WebSubFunction[] | null>(null);
  const [showBulkDelete, setShowBulkDelete] = React.useState(false);
  const [moveTargetFolderId, setMoveTargetFolderId] = React.useState<string>("__root__");
  const [moveFolderOptions, setMoveFolderOptions] = React.useState<{ id: string; label: string }[]>([]);

  // 功能(WebFunction)重命名 / 移动归属
  const [renameFnDialogOpen, setRenameFnDialogOpen] = React.useState(false);
  const [renamingWebFunction, setRenamingWebFunction] = React.useState<WebFunction | null>(null);
  const [renameFnValue, setRenameFnValue] = React.useState("");
  const [moveFnDialogOpen, setMoveFnDialogOpen] = React.useState(false);
  const [movingWebFunction, setMovingWebFunction] = React.useState<WebFunction | null>(null);
  const [moveFnTargetFolderId, setMoveFnTargetFolderId] = React.useState<string>("__root__");
  const [moveFnFolderOptions, setMoveFnFolderOptions] = React.useState<{ id: string; label: string }[]>([]);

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

  const { openChat, activeModule } = useAIChatPanel();
  const isAIChatOpen = activeModule === "web-tests";
  const buildAssistant = React.useCallback((): Assistant => ({
    assistant_id: "web_agent", graph_id: "web_agent",
    config: { configurable: { project_identifier: projectId, folder_id: selectedFolderId || "", template_type: "web_test", web_execution_mode: webExecutionMode } },
    created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    metadata: {}, version: 1,
    name: t("webTests.webFunctionAssistant"),
    context: {},
  }), [projectId, selectedFolderId, webExecutionMode]);

  // 加载 Web 函数测试数据
  const loadWebFunctions = React.useCallback(async () => {
    if (testMode !== "function") return;

    try {
      setLoading(true);

      // 加载子功能列表（「全部功能」= 项目下全部场景，子文件夹 = 夹内场景）
      const subFunctionsParams: any = {
        p: 1,
        page_size: 300,
      };
      if (selectedFolderId) {
        subFunctionsParams.folder_id = selectedFolderId;
      }
      const subFunctions = await listWebSubFunctions(projectId, subFunctionsParams);
      const subFunctionsItems = subFunctions.items || [];
      setWebSubFunctions(subFunctionsItems);
      setSubFunctionsTotal(subFunctions.total ?? subFunctionsItems.length);

      // 不自动选中第一个子功能，等待用户手动选择
      // 只有在抽屉中点击子功能时才加载对应的成果物

      const params = {
        p: page,
        page_size: pageSize,
        search: searchQuery || undefined,
      };

      let response;
      if (selectedFolderId) {
        response = await listWebFunctions(projectId, {
          ...params,
          folder_id: selectedFolderId,
        });
      } else {
        response = await listWebFunctions(projectId, params);
      }

      let items, total;
      if ((response as any).data) {
        const data = (response as any).data;
        items = data.items || data.data || [];
        total = data.total || 0;
      } else {
        items = (response as any).items || (response as any).data || [];
        total = (response as any).total || 0;
      }

      setWebFunctions(items);
      setTotal(total);
    } catch (error) {
      console.error("Failed to load web functions:", error);
      toast.error(t("webTests.loadWebFunctionsFailed"));
    } finally {
      setLoading(false);
    }
  }, [projectId, selectedFolderId, page, pageSize, searchQuery, formatFilter, testMode]);

  // 根据模式加载数据
  // 注意:不把 loadWebFunctions 本身列进 deps——它的 useCallback 身份随每次渲染变化,
  // 会导致 effect 每渲染回拉一次(setWebFunctions→重渲染→再回拉=自激循环),
  // 2026-11-10 实案:该循环使手风琴里的成果物面板反复重挂载,永远停在"加载中"。
  React.useEffect(() => {
    if (projectId) {
      loadWebFunctions();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, testMode, selectedFolderId, page, pageSize, searchQuery, formatFilter]);

  // 请求同时绑定项目、数据版本与序号：旧响应永远不能覆盖新搜索或原列表。
  const loadSearchScenarios = React.useCallback(async () => {
    const requestedProjectId = projectId;
    const requestedVersion = scenarioSearchLoadVersion;
    const request = ++scenarioSearchRequest.current;
    setScenarioSearchProjectId("");
    setScenarioSearchLoading(true);
    setScenarioSearchError("");
    setScenarioSearchData([]);
    try {
      const scenarios = await loadAllWebScenarios((page) =>
        listWebSubFunctions(requestedProjectId, { p: page, page_size: 100 })
      );
      if (scenarioSearchRequest.current !== request) return;
      setScenarioSearchData(scenarios);
      setScenarioSearchProjectId(requestedProjectId);
      setScenarioSearchLoadedVersion(requestedVersion);
    } catch (error) {
      if (scenarioSearchRequest.current !== request) return;
      setScenarioSearchError(error instanceof Error ? error.message : "搜索场景失败，请重试");
    } finally {
      if (scenarioSearchRequest.current === request) setScenarioSearchLoading(false);
    }
  }, [projectId, scenarioSearchLoadVersion]);

  React.useEffect(() => {
    scenarioSearchRequest.current += 1;
    setScenarioSearchQuery("");
    setScenarioSearchData([]);
    setScenarioSearchProjectId("");
    setScenarioSearchError("");
    setScenarioSearchLoading(false);
    setScenarioSearchLoadedVersion(-1);
  }, [projectId]);

  // 清空关键词只取消等待中的请求。输入工具和部分输入法可能先产生空值、
  // 紧接着产生新关键词，保留同项目同版本缓存才能避免这次过渡重新下载全集。
  React.useEffect(() => {
    if (isSearchingScenarios) return;
    scenarioSearchRequest.current += 1;
    setScenarioSearchError("");
    setScenarioSearchLoading(false);
  }, [isSearchingScenarios]);

  React.useEffect(() => {
    if (!isSearchingScenarios) return;
    const cacheIsCurrent = scenarioSearchProjectId === projectId
      && scenarioSearchLoadedVersion === scenarioSearchLoadVersion;
    if (cacheIsCurrent || scenarioSearchLoading) return;
    const timer = window.setTimeout(() => void loadSearchScenarios(), 250);
    return () => window.clearTimeout(timer);
    // 不以 loading 作为重新请求的条件：开始/结束一次请求不应形成新的自动加载。
    // 作为成功标记的项目和版本不匹配时才加载；单纯修改关键词只过滤已缓存的全集。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    isSearchingScenarios,
    scenarioSearchLoadVersion,
    scenarioSearchLoadedVersion,
    projectId,
    scenarioSearchProjectId,
    loadSearchScenarios,
  ]);

  React.useEffect(() => {
    const onShortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        // 在 window 冒泡阶段的全局搜索之前处理本页面快捷键。
        event.preventDefault();
        event.stopImmediatePropagation();
        scenarioSearchInputRef.current?.focus();
        return;
      }
      if (event.key === "Escape" && document.activeElement === scenarioSearchInputRef.current) {
        setScenarioSearchQuery("");
        scenarioSearchInputRef.current?.blur();
      }
    };
    window.addEventListener("keydown", onShortcut, true);
    return () => window.removeEventListener("keydown", onShortcut, true);
  }, []);

  const scenarioSearchCacheIsCurrent = scenarioSearchProjectId === projectId
    && scenarioSearchLoadedVersion === scenarioSearchLoadVersion;
  const filteredWebSubFunctions = React.useMemo(() => filterWebScenarios(
    isSearchingScenarios && scenarioSearchCacheIsCurrent
      ? scenarioSearchData
      : webSubFunctions,
    scenarioSearchQuery,
    webFolderNames,
  ), [
    isSearchingScenarios,
    scenarioSearchCacheIsCurrent,
    scenarioSearchData,
    webSubFunctions,
    scenarioSearchQuery,
    webFolderNames,
  ]);

  const handleSelectFolder = (folder: FolderInfo | null) => {
    setSelectedFolderId(folder?.id || null);
    setSelectedFolderName(folder?.name);
    setPage(1);
    setSelectedIds(new Set());
    setSelectedSubFunctionId(null);
  };

  // 处理创建函数
  const handleCreateWebFunction = (folderId?: string | null) => {
    setCreateFunctionFolderId(folderId ?? null);
    setCreateFunctionDialogOpen(true);
  };

  // 处理函数创建成功(含 AI 助手后台流完成触发的软刷新)
  // 2026-11-12 修复:此前 5 处 openChat 第 4 参 onTestCreated 全传 undefined,
  // AI 后台 save_web_test_* 完成后前端列表不刷新,必须手动 F5。
  // 通过 ref 转发确保 useCallback 空 deps 也能拿到最新 loadWebFunctions。
  const loadWebFunctionsRef = React.useRef(loadWebFunctions);
  React.useEffect(() => {
    loadWebFunctionsRef.current = loadWebFunctions;
  }, [loadWebFunctions]);
  const handleFunctionCreated = React.useCallback(() => {
    setScenarioSearchLoadVersion((version) => version + 1);
    loadWebFunctionsRef.current();
    folderTreeRef.current?.refresh();
  }, []);

  // handleTestCasesCountChange 每次说话前用 ref 读最新 list,deps 不绑 webSubFunctions
  // (否则成果物面板每次回调都换函数身份→与面板形成共振环)
  const webSubFunctionsRef = React.useRef<WebSubFunction[]>([]);
  React.useEffect(() => {
    webSubFunctionsRef.current = webSubFunctions;
  }, [webSubFunctions]);

  const handleTestCasesCountChange = React.useCallback(async (count: number, subFunctionId?: string) => {
    const targetSubFunctionId = subFunctionId || selectedSubFunctionId || webSubFunctionsRef.current[0]?.id;
    if (!targetSubFunctionId) return;

    setActualTestCasesCounts(prev => ({
      ...prev,
      [targetSubFunctionId]: count,
    }));

    setWebSubFunctions(prev => prev.map(sf => {
      if (sf.id === targetSubFunctionId) {
        return { ...sf, total_test_cases: count };
      }
      return sf;
    }));
  }, [selectedSubFunctionId]);

  // 加载特定功能的子功能
  const loadSubFunctionsForFunction = React.useCallback(async (functionId: string) => {
    try {
      const subFunctions = await listWebSubFunctions(projectId, {
        function_id: functionId,
        p: 1,
        page_size: 300,
      });
      setWebSubFunctions(subFunctions.items || []);
      setSubFunctionsTotal(subFunctions.total ?? (subFunctions.items || []).length);
    } catch (error) {
      console.error("Failed to load sub-functions:", error);
      toast.error("加载子功能失败");
    }
  }, [projectId]);

  // 处理选择功能（从文件夹树中点击功能节点）
  const handleSelectWebFunction = async (functionId: string) => {
    const selectedFunction = webFunctions.find((item) => item.id === functionId) || null;
    setSelectedWebFunctionId(functionId);
    setSelectedWebFunction(selectedFunction);
    setSelectedFolderId(selectedFunction?.folder_id || null);
    setSelectedFolderName(selectedFunction?.folder_id ? webFolderNames[selectedFunction.folder_id] : undefined);
    setPage(1);
    await loadSubFunctionsForFunction(functionId);
    setSubFunctionDrawerOpen(true);
  };

  // 场景脚本的单次试跑由成果物面板直接调用正式 WebTest / WebTestRun，不再转交聊天助手。

  // 处理批量运行选中的 Web 功能(直接调后端 batch-run,不走 AI 助手)
  const handleBatchRun = async () => {
    const functionIds = Array.from(selectedIds);
    if (functionIds.length === 0) {
      toast.error("请先选择要运行的功能");
      return;
    }
    try {
      const result = await batchRunWebFunctions(projectId, functionIds);
      const skipped = result.skipped_no_script || 0;
      const triggered = result.triggered || 0;
      if (triggered === 0 && skipped > 0) {
        toast.warning(`已勾选 ${functionIds.length} 个功能,共 ${result.total_tests} 条测试均无脚本,已跳过`);
      } else if (skipped > 0) {
        toast.success(`已提交 ${triggered} 条 Web 测试执行,跳过 ${skipped} 条无脚本测试`);
      } else {
        toast.success(`已提交 ${triggered} 条 Web 测试执行`);
      }
    } catch (error: any) {
      console.error("Failed to batch run web functions:", error);
      toast.error(`批量执行失败: ${error?.message || "Unknown error"}`);
    }
  };

  // 处理提交文件夹
  const handleSubmitFolder = async () => {
    if (!folderFormData.name.trim()) {
      toast.error(t("webTests.folderNameRequired"));
      return;
    }
    try {
      setSubmitting(true);
      if (editingFolder) {
        // 编辑文件夹 - 使用本地更新
        const response = await updateFolder(projectId, editingFolder.id, folderFormData);
        toast.success(t("webTests.folderUpdateSuccess"));
        setFolderDialogOpen(false);
        // 本地更新文件夹
        if (response.success && response.data) {
          folderTreeRef.current?.updateFolderLocally(editingFolder.id, response.data);
          await loadWebFolderNames();
        }
      } else {
        // 创建文件夹 - 使用本地添加
        const response = await createFolder(projectId, {
          ...folderFormData,
          parent_id: folderParentId,
          folder_type: "web_test",  // 指定为 Web 测试类型文件夹
        });
        toast.success(t("webTests.folderCreateSuccess"));
        setFolderDialogOpen(false);
        // 本地添加文件夹
        if (response.success && response.data) {
          folderTreeRef.current?.addFolderLocally(response.data, folderParentId || null);
          await loadWebFolderNames();
        }
      }
    } catch (error) {
      console.error("Failed to save folder:", error);
      toast.error(editingFolder ? t("webTests.folderUpdateFailed") : t("webTests.folderCreateFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  // 处理删除文件夹
  const handleDeleteFolder = async () => {
    if (!deletingFolder) return;

    try {
      await deleteFolder(projectId, deletingFolder.id);
      toast.success(t("webTests.folderDeleteSuccess"));
      setDeleteFolderDialogOpen(false);
      setDeletingFolder(null);

      // 如果删除的是当前选中的文件夹，清空选中状态
      if (selectedFolderId === deletingFolder.id) {
        setSelectedFolderId(null);
        setSelectedFolderName(undefined);
        setWebSubFunctions([]);
        setWebFunctions([]);
      }

      // 刷新文件夹树
      folderTreeRef.current?.refresh();
      await loadWebFolderNames();
    } catch (error) {
      console.error("Failed to delete folder:", error);
      toast.error(error instanceof Error && error.message ? error.message : t("webTests.folderDeleteFailed"));
    }
  };

  // 处理 AI 生成
  const handleAIGenerate = (prompt: string) => {
    openChat("web-tests", buildAssistant(), t("webTests.webFunctionAssistant"), handleFunctionCreated, prompt, "split");
  };

  const handleReorderSubFunctions = React.useCallback(async (orderedIds: string[]) => {
    if (orderedIds.length === 0) {
      // 组件保存失败后通过空数组仅刷新，不要把它当成提交排序。
      setScenarioSearchLoadVersion((version) => version + 1);
      if (subFunctionDrawerOpen && selectedWebFunction) {
        await loadSubFunctionsForFunction(selectedWebFunction.id);
      } else {
        await loadWebFunctions();
      }
      return;
    }
    // 抽屉可能在选中文件夹内打开，此时仍应按当前功能范围保存。
    const functionId = subFunctionDrawerOpen && selectedWebFunction
      ? selectedWebFunction.id
      : undefined;
    const folderId = functionId ? undefined : selectedFolderId || undefined;
    if (!functionId && !folderId) {
      throw new Error("请进入同一文件夹或功能内排序，不能在混合视图中跨组保存");
    }
    if (subFunctionsTotal !== webSubFunctions.length) {
      throw new Error("场景列表尚未完整加载，请刷新后再排序");
    }
    const expected = new Map(webSubFunctions.map((scene) => [scene.id, String(scene.sort_order)]));
    const inScope = (scene: WebSubFunction) => functionId
      ? scene.function_id === functionId
      : scene.folder_id === folderId;
    if (
      orderedIds.length !== webSubFunctions.length
      || new Set(orderedIds).size !== orderedIds.length
      || orderedIds.some((id) => !expected.has(id))
      || webSubFunctions.some((scene) => !inScope(scene))
    ) {
      throw new Error("只能重排当前完整分组，跨文件夹或不完整的列表不能保存");
    }
    const confirmed = await reorderWebSubFunctions(projectId, {
      folder_id: folderId,
      function_id: functionId,
      items: orderedIds.map((id) => ({ id, sort_order: expected.get(id)! })),
    });
    const order = new Map(confirmed.items.map((item) => [item.id, item.sort_order]));
    if (order.size !== webSubFunctions.length || [...order.values()].some(
      (position, index) => position !== index + 1
    )) {
      throw new Error("服务端未确认完整顺序，请刷新后重试");
    }
    setWebSubFunctions((current) => [...current]
      .sort((first, second) => order.get(first.id)! - order.get(second.id)!)
      .map((scene) => ({ ...scene, sort_order: order.get(scene.id)! })));
    setScenarioSearchLoadVersion((version) => version + 1);
  }, [
    projectId,
    webSubFunctions,
    subFunctionsTotal,
    selectedFolderId,
    selectedWebFunction,
    subFunctionDrawerOpen,
    loadWebFunctions,
    loadSubFunctionsForFunction,
  ]);

  // 处理重命名场景(子功能显示名称)
  // 后端会在「1功能:1场景」时把场景改名联动到父功能显示名,这里定向刷新功能卡保持一致
  const refreshWebFunctionCards = React.useCallback(async () => {
    try {
      const params: any = {
        p: page,
        page_size: pageSize,
        search: searchQuery || undefined,
      };
      if (selectedFolderId) params.folder_id = selectedFolderId;
      const response: any = await listWebFunctions(projectId, params);
      const data = response.data || response;
      setWebFunctions(data.items || data.data || []);
      setTotal(data.total || 0);
    } catch (e) {
      console.error("Failed to refresh web functions:", e);
    }
  }, [projectId, selectedFolderId, page, pageSize, searchQuery]);

  const handleRenameSubFunction = (subFunction: WebSubFunction) => {
    setRenamingSubFunction(subFunction);
    setRenameValue(subFunction.display_name || "");
    setRenameDialogOpen(true);
  };

  const handleSubmitRename = async () => {
    if (!renamingSubFunction) return;
    const value = renameValue.trim();
    if (!value) {
      toast.error("场景名称不能为空");
      return;
    }
    try {
      setSubmitting(true);
      await updateWebSubFunction(projectId, renamingSubFunction.id, { display_name: value });
      toast.success("场景名称已更新");
      const renamedId = renamingSubFunction.id;
      setRenameDialogOpen(false);
      setRenamingSubFunction(null);
      setWebSubFunctions((prev) =>
        prev.map((sf) => (sf.id === renamedId ? { ...sf, display_name: value } : sf))
      );
      setScenarioSearchLoadVersion((version) => version + 1);
      refreshWebFunctionCards();
    } catch (error: any) {
      console.error("Failed to rename sub function:", error);
      toast.error(`重命名失败: ${error.message || "Unknown error"}`);
    } finally {
      setSubmitting(false);
    }
  };

  // hover 铅笔行内编辑显示名称(不走对话框)
  const handleInlineRenameSubFunction = async (subFunctionId: string, newDisplayName: string) => {
    try {
      await updateWebSubFunction(projectId, subFunctionId, { display_name: newDisplayName });
      setWebSubFunctions((prev) =>
        prev.map((sf) => (sf.id === subFunctionId ? { ...sf, display_name: newDisplayName } : sf))
      );
      toast.success("场景名称已更新");
      setScenarioSearchLoadVersion((version) => version + 1);
      refreshWebFunctionCards();
    } catch (error: any) {
      toast.error(`重命名失败: ${error?.message || "Unknown error"}`);
      throw error;
    }
  };

  // 递归拉平 web_test 文件夹(含嵌套,缩进展示,深度保护)
  const loadMoveFolderOptions = async (): Promise<{ id: string; label: string }[]> => {
    const options: { id: string; label: string }[] = [];
    const walk = async (parentId: string | undefined, prefix: string, depth: number) => {
      if (depth > 6) return;
      const res = parentId
        ? await getFolders(projectId, "web_test", parentId)
        : await getFolders(projectId, "web_test");
      const list: FolderInfo[] = res.data || [];
      for (const folder of list) {
        const label = prefix ? `${prefix} / ${folder.name}` : folder.name;
        options.push({ id: folder.id, label });
        await walk(folder.id, label, depth + 1);
      }
    };
    await walk(undefined, "", 0);
    return options;
  };

  // 拉平 web_test 文件夹(含嵌套),构建 id -> 路径名称 map,用于场景行徽标
  const loadWebFolderNames = React.useCallback(async () => {
    try {
      const options = await loadMoveFolderOptions();
      const map: Record<string, string> = {};
      for (const o of options) map[o.id] = o.label;
      setWebFolderNames(map);
    } catch (error) {
      console.error("Failed to load web folder names:", error);
    }
  }, [projectId]);

  // 初次加载/项目切换时拉一次徽标 map;folder CRUD 会在各自回调里调
  React.useEffect(() => {
    loadWebFolderNames();
  }, [loadWebFolderNames]);

  // 先盘点，再依据用户看到的场景编号和成果范围备份删除。
  const handleDeleteSubFunction = (subFunction: WebSubFunction) => {
    setDeletingSubFunction(subFunction);
    setSceneDeletionPreview(null);
    setSceneDeletionError("");
    setSceneDeletionPreviewLoading(true);
    setDeleteSubFunctionDialogOpen(true);
    void deleteWebSubFunction(projectId, subFunction.id)
      .then((preview) => {
        if (preview.sub_function_id !== subFunction.id || preview.scene_identifier !== subFunction.identifier) {
          throw new Error("场景信息已变化，请刷新列表后重新打开删除确认");
        }
        setSceneDeletionPreview(preview);
      })
      .catch((error) => setSceneDeletionError(error instanceof Error ? error.message : "删除范围盘点失败"))
      .finally(() => setSceneDeletionPreviewLoading(false));
  };

  const confirmDeleteSubFunction = async () => {
    if (!deletingSubFunction || !sceneDeletionPreview) return;
    try {
      setSubmitting(true);
      const result = await deleteWebSubFunction(projectId, deletingSubFunction.id, {
        confirm: true, expected_identifier: sceneDeletionPreview.scene_identifier,
      });
      if (result.object_definition_preserved || result.verification?.definition_absent !== true) {
        throw new Error(result.message || "后端未确认场景已删除，请先刷新列表核对结果");
      }
      toast.success(`场景「${deletingSubFunction.display_name}」已删除`);
      const deletedId = deletingSubFunction.id;
      setDeleteSubFunctionDialogOpen(false);
      setDeletingSubFunction(null);
      if (selectedSubFunctionId === deletedId) setSelectedSubFunctionId(null);
      setScenarioSearchLoadVersion((version) => version + 1);
      await loadWebFunctions();
      folderTreeRef.current?.refresh();
    } catch (error) {
      console.error("Failed to delete sub function:", error);
      toast.error(error instanceof Error && error.message ? error.message : "删除场景失败");
    } finally {
      setSubmitting(false);
    }
  };

  // ==================== Web 功能(WebFunction)重命名 / 移动 ====================
  const handleRenameWebFunction = (webFunction: WebFunction) => {
    setRenamingWebFunction(webFunction);
    setRenameFnValue(webFunction.display_name || "");
    setRenameFnDialogOpen(true);
  };

  const handleSubmitRenameFn = async () => {
    if (!renamingWebFunction) return;
    const value = renameFnValue.trim();
    if (!value) {
      toast.error("功能名称不能为空");
      return;
    }
    try {
      setSubmitting(true);
      await updateWebFunction(projectId, renamingWebFunction.id, { display_name: value });
      toast.success("功能名称已更新");
      const renamedId = renamingWebFunction.id;
      setRenameFnDialogOpen(false);
      setRenamingWebFunction(null);
      setWebFunctions((prev) =>
        prev.map((wf) => (wf.id === renamedId ? { ...wf, display_name: value } : wf))
      );
    } catch (error: any) {
      console.error("Failed to rename web function:", error);
      toast.error(`重命名失败: ${error.message || "Unknown error"}`);
    } finally {
      setSubmitting(false);
    }
  };

  const handleMoveWebFunction = (webFunction: WebFunction) => {
    setMovingWebFunction(webFunction);
    setMoveFnTargetFolderId(webFunction.folder_id || "__root__");
    setMoveFnFolderOptions([]);
    setMoveFnDialogOpen(true);
    loadMoveFolderOptions()
      .then(setMoveFnFolderOptions)
      .catch((error) => {
        console.error("Failed to load folders:", error);
        toast.error("加载文件夹列表失败");
      });
  };

  const handleSubmitMoveFn = async () => {
    if (!movingWebFunction) return;
    const targetFolderId = moveFnTargetFolderId === "__root__" ? null : moveFnTargetFolderId;
    try {
      setSubmitting(true);
      await updateWebFunction(projectId, movingWebFunction.id, { folder_id: targetFolderId });
      toast.success(targetFolderId ? "已归纳到指定文件夹" : "已移出文件夹");
      const movedId = movingWebFunction.id;
      setMoveFnDialogOpen(false);
      setMovingWebFunction(null);
      // 若当前正在浏览某文件夹被移出,从当前列表移除;否则只更新 folder_id
      if (selectedFolderId && targetFolderId !== selectedFolderId) {
        setWebFunctions((prev) => prev.filter((wf) => wf.id !== movedId));
      } else {
        setWebFunctions((prev) =>
          prev.map((wf) => (wf.id === movedId ? { ...wf, folder_id: targetFolderId } : wf))
        );
      }
      folderTreeRef.current?.refresh();
    } catch (error: any) {
      console.error("Failed to move web function:", error);
      toast.error(`移动失败: ${error.message || "Unknown error"}`);
    } finally {
      setSubmitting(false);
    }
  };

  // 处理移动场景到文件夹(单个)
  const handleMoveSubFunction = (subFunction: WebSubFunction) => {
    setBatchMoveTargets(null);
    setMovingSubFunction(subFunction);
    setMoveTargetFolderId(subFunction.folder_id || "__root__");
    setMoveFolderOptions([]);
    setMoveDialogOpen(true);
    loadMoveFolderOptions()
      .then(setMoveFolderOptions)
      .catch((error) => {
        console.error("Failed to load folders:", error);
        toast.error("加载文件夹列表失败");
      });
  };

  // 处理批量归纳场景到文件夹
  const handleBatchMoveSubFunctions = (subFunctions: WebSubFunction[]) => {
    if (subFunctions.length === 0) return;
    setMovingSubFunction(null);
    setBatchMoveTargets(subFunctions);
    setMoveTargetFolderId("__root__");
    setMoveFolderOptions([]);
    setMoveDialogOpen(true);
    loadMoveFolderOptions()
      .then(setMoveFolderOptions)
      .catch((error) => {
        console.error("Failed to load folders:", error);
        toast.error("加载文件夹列表失败");
      });
  };

  const handleSubmitMove = async () => {
    const targets = batchMoveTargets ?? (movingSubFunction ? [movingSubFunction] : []);
    if (targets.length === 0) return;
    const targetFolderId = moveTargetFolderId === "__root__" ? null : moveTargetFolderId;
    try {
      setSubmitting(true);
      const failed: string[] = [];
      for (const sf of targets) {
        try {
          await updateWebSubFunction(projectId, sf.id, { folder_id: targetFolderId });
        } catch (error: any) {
          console.error(`Failed to move sub function ${sf.identifier}:`, error);
          failed.push(sf.display_name || sf.identifier);
        }
      }
      const movedIds = new Set(
        targets.filter((sf) => !failed.includes(sf.display_name || sf.identifier)).map((sf) => sf.id)
      );
      setMoveDialogOpen(false);
      setMovingSubFunction(null);
      setBatchMoveTargets(null);
      if (failed.length > 0) {
        toast.error(`移动失败 ${failed.length} 项: ${failed.join("、")}`);
      }
      if (movedIds.size > 0) {
        toast.success(
          targetFolderId
            ? `已将 ${movedIds.size} 个场景归纳到指定文件夹`
            : `已将 ${movedIds.size} 个场景移出文件夹`
        );
        if (selectedFolderId && targetFolderId !== selectedFolderId) {
          // 当前正在浏览某文件夹,场景被移出后从列表移除
          setWebSubFunctions((prev) => prev.filter((sf) => !movedIds.has(sf.id)));
        } else {
          setWebSubFunctions((prev) =>
            prev.map((sf) => (movedIds.has(sf.id) ? { ...sf, folder_id: targetFolderId } : sf))
          );
        }
      }
      folderTreeRef.current?.refresh();
      setScenarioSearchLoadVersion((version) => version + 1);
    } finally {
      setSubmitting(false);
    }
  };

  // 处理删除 Web 功能 - 打开确认对话框
  const handleDeleteWebFunction = (webFunction: WebFunction) => {
    setDeletingWebFunction(webFunction);
    setDeleteDialogOpen(true);
  };

  // 实际执行删除
  const confirmDeleteWebFunction = async () => {
    if (!deletingWebFunction) return;

    try {
      console.log("Deleting web function:", deletingWebFunction.id, deletingWebFunction);
      const result = await deleteWebFunction(projectId, deletingWebFunction.id);
      console.log("Delete result:", result);
      toast.success(t("webTests.functionDeleteSuccess"));
      setDeleteDialogOpen(false);
      setDeletingWebFunction(null);
      await loadWebFunctions();
      // 刷新文件夹树
      folderTreeRef.current?.refresh();
    } catch (error: any) {
      console.error("Failed to delete web function:", error);
      console.error("Error details:", {
        message: error.message,
        response: error.response?.data,
        status: error.response?.status
      });
      toast.error(`${t("webTests.functionDeleteFailed")}: ${error.message || "Unknown error"}`);
    }
  };

  // 处理批量删除 Web 功能(确认后执行)
  const confirmBulkDelete = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;

    try {
      console.log("Bulk deleting web functions:", ids);
      for (const id of ids) {
        console.log("Deleting function:", id);
        const result = await deleteWebFunction(projectId, id);
        console.log("Delete result for", id, ":", result);
      }
      toast.success(t("webTests.bulkDeleteSuccess", { count: String(ids.length) }));
      setSelectedIds(new Set());
      setShowBulkDelete(false);
      await loadWebFunctions();
      // 刷新文件夹树
      folderTreeRef.current?.refresh();
    } catch (error: any) {
      console.error("Failed to bulk delete web functions:", error);
      console.error("Error details:", {
        message: error.message,
        response: error.response?.data,
        status: error.response?.status
      });
      toast.error(`${t("webTests.bulkDeleteFailed")}: ${error.message || "Unknown error"}`);
    }
  };

  const renderScenarioDetails = (currentSubFunction: WebSubFunction) => (
    <div className="space-y-4">
      <div className="rounded-lg border bg-card p-3 shadow-sm">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <FileCode className="h-4 w-4 shrink-0 text-blue-500" />
              <h3 className="truncate text-sm font-semibold">{currentSubFunction.display_name}</h3>
              <Badge variant="outline" className="shrink-0 text-xs">{currentSubFunction.identifier}</Badge>
              {currentSubFunction.test_type && (
                <Badge className={cn(
                  "shrink-0 text-xs",
                  currentSubFunction.test_type === "functional" ? "bg-blue-500 text-white" :
                  currentSubFunction.test_type === "validation" ? "bg-green-500 text-white" :
                  currentSubFunction.test_type === "ui" ? "bg-purple-500 text-white" : "bg-gray-500 text-white",
                )}>{currentSubFunction.test_type}</Badge>
              )}
              {currentSubFunction.priority && (
                <Badge className={cn(
                  "shrink-0 text-xs",
                  currentSubFunction.priority === "critical" ? "bg-red-500 text-white" :
                  currentSubFunction.priority === "high" ? "bg-orange-500 text-white" :
                  currentSubFunction.priority === "medium" ? "bg-yellow-500 text-white" : "bg-gray-500 text-white",
                )}>{currentSubFunction.priority}</Badge>
              )}
            </div>
            {currentSubFunction.description && (
              <p className="mt-1.5 text-xs text-muted-foreground">{currentSubFunction.description}</p>
            )}
          </div>
          <Button variant="ghost" size="sm" onClick={() => setSubFunctionDrawerOpen(true)} className="shrink-0 gap-2">
            <span className="text-xs">查看子功能列表</span><ChevronRight className="h-4 w-4" />
          </Button>
        </div>
      </div>
      <EnhancedTestArtifactsPanel
        key={`artifacts-${currentSubFunction.id}`}
        subFunctionId={currentSubFunction.id}
        projectId={projectId}
        onRefresh={loadWebFunctions}
        onTestCasesCountChange={handleTestCasesCountChange}
        executionHeadless={webExecutionMode === "headless"}
        refreshTrigger={artifactsRefreshTrigger}
      />
    </div>
  );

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
            {/* 标题 */}
            <div className="p-3 border-b bg-background">
              <div className="flex items-center justify-between">
                <h3 className="font-semibold flex items-center gap-2">
                  <Globe className="h-4 w-4 text-blue-500" />
                  {t("webTests.testManagement")}
                </h3>
              </div>
            </div>

            {/* 文件夹树 */}
            <div className="flex-1 overflow-hidden">
              <WebFunctionFolderTree
                ref={folderTreeRef}
                projectId={projectId}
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
                onMoveFolder={(folder) => {
                  // TODO: 实现移动文件夹
                }}
                onCreateWebFunction={handleCreateWebFunction}
                onSelectWebFunction={handleSelectWebFunction}
                selectedWebFunctionId={selectedWebFunctionId}
              />
            </div>
          </div>
          </ResizablePanel>
          <ResizableHandle withHandle className="w-1 bg-border hover:bg-primary/20" />

          {/* 中间主区域 */}
          <ResizablePanel minSize="40%">
          <div className="h-full flex flex-col min-h-0 bg-background">
            {/* 工具栏 — 2026-11-08: 取消 mr-10 (历史遗留, 在窄视口挤压列表),
                改为 min-w-0 flex-shrink 自适应; px/py 紧凑化 */}
            <div className="testlab-toolbar flex flex-wrap gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <Layers className="h-4 w-4 2xl:h-5 2xl:w-5 text-blue-500 shrink-0" />
                <div className="min-w-0">
                  <h2 className="text-sm 2xl:text-base font-semibold truncate">
                    {selectedFolderName || t("webTests.allFunctions")}
                  </h2>
                  <p className="text-[11px] 2xl:text-xs text-muted-foreground">
                    {isSearchingScenarios ? "搜索项目全部场景" : `${webSubFunctions.length}${t("webTests.subFunctionsCount")}`}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-end gap-1.5 2xl:gap-2">
                {webExecutionMode === "headful" && <BskDaemonControl />}
                <Select value={webExecutionMode} onValueChange={(value: "headful" | "headless") => setWebExecutionMode(value)}>
                  <SelectTrigger className="h-8 w-[150px]" aria-label="浏览器执行模式">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="headful">可见 Chrome</SelectItem>
                    <SelectItem value="headless">无头执行</SelectItem>
                  </SelectContent>
                </Select>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setAiGenerateDialogOpen(true)}
                  className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                >
                  <Sparkles className="mr-2 h-4 w-4" />
                  AI 生成
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setCreateFunctionDialogOpen(true)}
                  className="bg-background hover:bg-accent"
                >
                  <Plus className="mr-2 h-4 w-4" />
                  新建
                </Button>
                <Button
                  size="sm"
                  onClick={() => openChat("web-tests", buildAssistant(), t("webTests.webFunctionAssistant"), handleFunctionCreated, undefined, "split")}
                  className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                >
                  <MessageSquare className="mr-2 h-4 w-4" />
                  AI 助手
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  aria-label="刷新场景列表"
                  title="刷新当前列表和场景搜索缓存"
                  onClick={() => {
                    setScenarioSearchLoadVersion((version) => version + 1);
                    void loadWebFunctions();
                  }}
                >
                  <RefreshCw className="h-4 w-4" />
                </Button>
              </div>
            </div>

            <div className="shrink-0 space-y-1.5 border-b bg-muted/5 px-3 py-2.5">
              <div className="relative">
                <Label htmlFor="web-scenario-search" className="sr-only">模糊搜索场景</Label>
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <Input
                  ref={scenarioSearchInputRef}
                  id="web-scenario-search"
                  type="search"
                  role="searchbox"
                  value={scenarioSearchQuery}
                  onChange={(event) => setScenarioSearchQuery(event.target.value)}
                  placeholder="搜索场景名称、编号、分组或描述…"
                  autoComplete="off"
                  spellCheck={false}
                  aria-keyshortcuts="Control+K Meta+K"
                  aria-controls="web-scenario-search-results"
                  aria-describedby="web-scenario-search-help web-scenario-search-status"
                  className="h-10 border-muted-foreground/20 bg-background pl-9 pr-24 shadow-sm transition-[border-color,box-shadow] placeholder:text-muted-foreground/80 focus-visible:border-blue-400 focus-visible:ring-2 focus-visible:ring-blue-500/20 [appearance:none] [&::-webkit-search-cancel-button]:appearance-none"
                />
                {scenarioSearchQuery ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setScenarioSearchQuery("");
                      scenarioSearchInputRef.current?.focus();
                    }}
                    aria-label="清除场景搜索"
                    title="清除搜索，恢复原分组列表 (Esc)"
                    className="absolute right-1.5 top-1/2 h-7 -translate-y-1/2 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                  >
                    <X className="h-3.5 w-3.5" /> 清除
                  </Button>
                ) : (
                  <kbd className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 rounded border bg-muted/60 px-1.5 py-0.5 font-sans text-[11px] text-muted-foreground">Ctrl K</kbd>
                )}
              </div>
              <div className="flex min-h-4 flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
                <span id="web-scenario-search-help">支持部分名称和跳字匹配，不区分大小写</span>
                <output id="web-scenario-search-status" aria-live="polite">
                  {isSearchingScenarios
                    ? scenarioSearchLoading
                      ? "正在加载项目全部场景…"
                      : scenarioSearchError
                        ? "搜索未完成，请重试"
                        : `找到 ${filteredWebSubFunctions.length} / ${scenarioSearchData.length} 个场景`
                    : `${webSubFunctions.length} 个场景`}
                </output>
              </div>
            </div>

            {/* 模式内容区域 */}
            <div className="flex-1 overflow-hidden relative flex flex-col">
              {/* 搜索可跨左侧文件夹，依然只展示当前项目并保留原顺序。 */}
              <div
                id="web-scenario-search-results"
                className={cn(
                  "flex-1 min-h-0 overflow-y-auto",
                  isSearchingScenarios && "scroll-smooth",
                )}
              >
                {isSearchingScenarios && scenarioSearchLoading ? (
                  <div role="status" className="flex h-64 flex-col items-center justify-center gap-3 text-muted-foreground">
                    <RefreshCw className="h-6 w-6 animate-spin text-blue-500" />
                    <span className="text-sm">正在加载项目全部场景…</span>
                  </div>
                ) : isSearchingScenarios && scenarioSearchError ? (
                  <div role="alert" className="m-5 rounded-lg border border-destructive/30 bg-destructive/5 p-5 text-center">
                    <p className="text-sm font-medium text-destructive">场景搜索未完成</p>
                    <p className="mt-1.5 break-words text-xs text-muted-foreground">{scenarioSearchError}</p>
                    <Button variant="outline" size="sm" className="mt-4" onClick={() => void loadSearchScenarios()}>
                      <RefreshCw className="mr-2 h-4 w-4" /> 重新搜索
                    </Button>
                  </div>
                ) : isSearchingScenarios && filteredWebSubFunctions.length === 0 ? (
                  <div className="flex h-64 flex-col items-center justify-center gap-3 px-6 text-center">
                    <FolderSearch className="h-10 w-10 text-muted-foreground/50" />
                    <p className="text-sm font-medium">没有找到匹配“{scenarioSearchQuery.trim()}”的场景</p>
                    <p className="text-xs text-muted-foreground">已搜索项目全部 {scenarioSearchData.length} 个场景，试试名称的一部分或场景编号</p>
                    <Button variant="outline" size="sm" onClick={() => setScenarioSearchQuery("")}>查看全部场景</Button>
                  </div>
                ) : isSearchingScenarios ? (
                  <WebSubFunctionList
                    projectIdentifier={projectId}
                    subFunctions={filteredWebSubFunctions}
                    loading={false}
                    selectedId={selectedSubFunctionId}
                    webExecutionMode={webExecutionMode}
                    onReorderSubFunctions={undefined}
                    sortingDisabled
                    sortingLabel="搜索状态不保存顺序；清除搜索后在同一文件夹内排序"
                    onSelectSubFunction={(subFunctionId) => {
                      setSelectedSubFunctionId((prev) => prev === subFunctionId ? null : subFunctionId);
                    }}
                    onRenameSubFunction={handleRenameSubFunction}
                    onInlineRename={handleInlineRenameSubFunction}
                    webFolderNames={webFolderNames}
                    onMoveSubFunction={handleMoveSubFunction}
                    onDeleteSubFunction={handleDeleteSubFunction}
                    onBatchMoveSubFunctions={handleBatchMoveSubFunctions}
                    renderExpanded={renderScenarioDetails}
                    onGeneratedTests={() => {
                      if (selectedWebFunction?.id) void loadSubFunctionsForFunction(selectedWebFunction.id);
                    }}
                  />
                ) : webSubFunctions.length > 0 || selectedFolderId ? (
                  // 「全部功能」列项目全部场景,文件夹列夹内场景;有场景即以场景行为准
                  <WebSubFunctionList
                    projectIdentifier={projectId}
                    subFunctions={webSubFunctions}
                    loading={loading}
                    selectedId={selectedSubFunctionId}
                    webExecutionMode={webExecutionMode}
                    onReorderSubFunctions={selectedFolderId ? handleReorderSubFunctions : undefined}
                    sortingDisabled={!selectedFolderId}
                    sortingLabel={selectedFolderId
                      ? "拖动场景手柄上下排序，松手保存，刷新仍保持"
                      : "请进入同一文件夹或功能内排序，混合视图不保存顺序"}
                    onSelectSubFunction={(subFunctionId) => {
                      // 手风琴切换:再点同一场景=折叠收起
                      setSelectedSubFunctionId((prev) =>
                        prev === subFunctionId ? null : subFunctionId
                      );
                    }}
                    onRenameSubFunction={handleRenameSubFunction}
                    onInlineRename={handleInlineRenameSubFunction}
                    webFolderNames={webFolderNames}
                    onMoveSubFunction={handleMoveSubFunction}
                    onDeleteSubFunction={handleDeleteSubFunction}
                    onBatchMoveSubFunctions={handleBatchMoveSubFunctions}
                    renderExpanded={renderScenarioDetails}
                    onGeneratedTests={() => {
                      // AI 生成完刷新当前列表 + 详情(图标翻对勾)
                      if (selectedWebFunction?.id) {
                        loadSubFunctionsForFunction(selectedWebFunction.id);
                      }
                    }}
                    pagination={{
                      page,
                      pageSize,
                      total: subFunctionsTotal,
                      onPageChange: setPage,
                    }}
                  />
                ) : (
                <WebFunctionList
                  webFunctions={webFunctions}
                  loading={loading}
                  selectedIds={selectedIds}
                  onSelectIds={setSelectedIds}
                  onBulkDelete={() => setShowBulkDelete(true)}
                  onBatchRun={handleBatchRun}
                  onDeleteWebFunction={handleDeleteWebFunction}
                  onRenameWebFunction={handleRenameWebFunction}
                  onMoveWebFunction={handleMoveWebFunction}
                  onViewWebFunction={async (webFunction) => {
                    // 设置选中的功能，用于显示标题
                    setSelectedWebFunction(webFunction);
                    // 加载该功能下的子功能
                    await loadSubFunctionsForFunction(webFunction.id);
                    // 打开抽屉
                    setSubFunctionDrawerOpen(true);
                  }}
                  folderName={selectedFolderName}
                  pagination={{
                    page,
                    pageSize,
                    total,
                    onPageChange: setPage,
                  }}
                />
                )}
              </div>

              {/* 空态提示:仅在没有任何场景时显示;有场景时详情/成果物已并入手风琴行内,
                  列底不再放全局详情区(场景一多,详情沉底就是 2026-11-10 报的遮挡问题) */}
              {!isSearchingScenarios && webSubFunctions.length === 0 && (
                <div className="flex-1 min-h-0 overflow-y-auto bg-gradient-to-b from-muted/20 to-background p-6">
                  <div className="max-w-7xl mx-auto">
                    <div className="text-center py-12 border-2 border-dashed rounded-lg bg-muted/10">
                      <FileCode className="h-16 w-16 text-muted-foreground mx-auto mb-4" />
                      <p className="text-lg font-medium mb-2">{t("webTests.noFunctionData")}</p>
                      <p className="text-sm text-muted-foreground mb-4">
                        {t("webTests.selectFolderOrImportWeb")}
                      </p>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
          </ResizablePanel>
        </ResizablePanelGroup>


          {/* 右侧悬浮详情侧边栏 */}
          {testMode === "function" && showSubFunctionSidebar && selectedSubFunctionId && (
            <div
              className={cn(
                "absolute right-0 top-0 z-30 h-full w-[min(600px,100%)] bg-background transition-transform duration-300 ease-in-out border-l shadow-xl",
                showSubFunctionSidebar ? "translate-x-0" : "translate-x-full"
              )}
            >
              <WebSubFunctionSidebar
                subFunctionId={selectedSubFunctionId}
                projectId={projectId}
                onClose={() => {
                  setShowSubFunctionSidebar(false);
                  setSelectedSubFunctionId(null);
                  loadWebFunctions();
                }}
                onGenerateTest={() => {
                  setShowSubFunctionSidebar(false);
                  openChat("web-tests", buildAssistant(), t("webTests.webFunctionAssistant"), handleFunctionCreated, t("webTests.generateTestsForFunction", { id: selectedSubFunctionId }), "split");
                }}
                onOpenAIChat={(prompt) => {
                  setShowSubFunctionSidebar(false);
                  openChat("web-tests", buildAssistant(), t("webTests.webFunctionAssistant"), handleFunctionCreated, prompt, "split");
                }}
                onRefresh={() => {
                  loadWebFunctions();
                  folderTreeRef.current?.refresh();
                }}
              />
            </div>
          )}
      </div>

      {/* 各种对话框 */}
        {/* 创建/编辑函数对话框 */}
        <CreateWebFunctionDialog
          open={createFunctionDialogOpen}
          onOpenChange={setCreateFunctionDialogOpen}
          projectId={projectId}
          folderId={createFunctionFolderId}
          editingFunction={editingWebFunction}
          onSuccess={handleFunctionCreated}
        />

        {/* AI 生成对话框 */}
        <AIGenerateDialog
          open={aiGenerateDialogOpen}
          onOpenChange={setAiGenerateDialogOpen}
          onGenerate={handleAIGenerate}
        />

        {/* 文件夹对话框 */}
        <Dialog open={folderDialogOpen} onOpenChange={setFolderDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>
                {editingFolder ? t("webTests.editFolder") : folderParentId ? "新建二级文件夹" : t("webTests.createFolder")}
              </DialogTitle>
              <DialogDescription>
                {editingFolder
                  ? t("webTests.editFolderInfo")
                  : folderParentId
                    ? `将在「${folderParentId === selectedFolderId ? selectedFolderName || "所选一级文件夹" : "所选一级文件夹"}」下创建二级文件夹，场景按此目录分组。`
                    : t("webTests.createNewFolder")}
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="folder-name">{t("webTests.folderNameLabel")}</Label>
                <Input
                  id="folder-name"
                  value={folderFormData.name}
                  onChange={(e) =>
                    setFolderFormData({ ...folderFormData, name: e.target.value })
                  }
                  placeholder={t("webTests.enterFolderName")}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="folder-description">{t("webTests.descriptionLabel")}</Label>
                <Textarea
                  id="folder-description"
                  value={folderFormData.description}
                  onChange={(e) =>
                    setFolderFormData({
                      ...folderFormData,
                      description: e.target.value,
                    })
                  }
                  placeholder={t("webTests.enterDescription")}
                  rows={3}
                />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setFolderDialogOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button onClick={handleSubmitFolder} disabled={submitting}>
                {submitting ? t("common.saving") : editingFolder ? t("common.save") : t("common.create")}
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
          title={t("webTests.deleteFolderTitle")}
          description={t("webTests.deleteFolderMessage", { name: deletingFolder?.name || "" })}
          targetLabel={deletingFolder?.name}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          onConfirm={handleDeleteFolder}
        />

        {/* 删除 Web 功能确认对话框 */}
        <ConfirmDeleteDialog
          open={deleteDialogOpen}
          onOpenChange={(v) => {
            setDeleteDialogOpen(v);
            if (!v) setDeletingWebFunction(null);
          }}
          title={t("webTests.deleteFunctionTitle")}
          description={t("webTests.deleteFunctionMessage", { name: deletingWebFunction?.display_name || "" })}
          targetLabel={deletingWebFunction?.display_name}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          onConfirm={confirmDeleteWebFunction}
        />

        {/* 重命名场景对话框 */}
        <Dialog open={renameDialogOpen} onOpenChange={setRenameDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>重命名场景</DialogTitle>
              <DialogDescription>
                修改场景「{renamingSubFunction?.identifier}」的显示名称
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="sub-function-display-name">显示名称</Label>
                <Input
                  id="sub-function-display-name"
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  placeholder="请输入场景显示名称"
                />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setRenameDialogOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button onClick={handleSubmitRename} disabled={submitting}>
                {submitting ? t("common.saving") : t("common.save")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* 删除场景确认对话框 */}
        <ConfirmDeleteDialog
          open={deleteSubFunctionDialogOpen}
          onOpenChange={(v) => {
            setDeleteSubFunctionDialogOpen(v);
            if (!v) {
              setDeletingSubFunction(null);
              setSceneDeletionPreview(null);
              setSceneDeletionError("");
            }
          }}
          title="删除场景"
          description={
            deletingSubFunction
              ? `将删除场景「${deletingSubFunction.display_name}」(${deletingSubFunction.identifier}),此操作不可撤销。`
              : undefined
          }
          targetLabel={deletingSubFunction?.display_name}
          requireTextMatch={sceneDeletionPreview?.scene_identifier}
          requireTextPlaceholder="请输入场景编号以确认删除"
          cascadeNote={sceneDeletionError
            ? <span role="alert">删除范围盘点失败：{sceneDeletionError}。请关闭后重试。</span>
            : sceneDeletionPreviewLoading || !sceneDeletionPreview
              ? "正在读取关联套件、运行和附件范围…"
              : webSceneDeletionNote(sceneDeletionPreview)}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          onConfirm={confirmDeleteSubFunction}
          busy={sceneDeletionPreviewLoading || submitting}
          confirmDisabled={!sceneDeletionPreview}
          busyLabel={sceneDeletionPreviewLoading ? "正在盘点…" : "正在备份并删除…"}
        />

        {/* 移动场景到文件夹对话框 */}
        <Dialog open={moveDialogOpen} onOpenChange={setMoveDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{batchMoveTargets ? "归纳到文件夹" : "移动到文件夹"}</DialogTitle>
              <DialogDescription>
                {batchMoveTargets
                  ? `将勾选的 ${batchMoveTargets.length} 个场景归纳到左侧测试管理的文件夹`
                  : `将场景「${movingSubFunction?.display_name}」归属到左侧测试管理的文件夹`}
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
                {t("common.cancel")}
              </Button>
              <Button onClick={handleSubmitMove} disabled={submitting}>
                {submitting ? t("common.saving") : t("common.save")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* 重命名功能对话框 */}
        <Dialog open={renameFnDialogOpen} onOpenChange={setRenameFnDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>重命名功能</DialogTitle>
              <DialogDescription>
                修改功能「{renamingWebFunction?.identifier}」的显示名称
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="web-function-display-name">显示名称</Label>
                <Input
                  id="web-function-display-name"
                  value={renameFnValue}
                  onChange={(e) => setRenameFnValue(e.target.value)}
                  placeholder="请输入功能显示名称"
                />
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setRenameFnDialogOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button onClick={handleSubmitRenameFn} disabled={submitting}>
                {submitting ? t("common.saving") : t("common.save")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* 移动功能到文件夹对话框 */}
        <Dialog open={moveFnDialogOpen} onOpenChange={setMoveFnDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>移动到文件夹</DialogTitle>
              <DialogDescription>
                将功能「{movingWebFunction?.display_name}」归属到左侧测试管理的文件夹
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-4">
              <div className="space-y-2">
                <Label>目标文件夹</Label>
                <Select value={moveFnTargetFolderId} onValueChange={setMoveFnTargetFolderId}>
                  <SelectTrigger>
                    <SelectValue placeholder="选择目标文件夹" />
                  </SelectTrigger>
                  <SelectContent className="z-[95]">
                    <SelectItem value="__root__">未归属(根目录)</SelectItem>
                    {moveFnFolderOptions.map((opt) => (
                      <SelectItem key={opt.id} value={opt.id}>
                        {opt.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setMoveFnDialogOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button onClick={handleSubmitMoveFn} disabled={submitting}>
                {submitting ? t("common.saving") : t("common.save")}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* 子功能列表抽屉 */}
        <Drawer open={subFunctionDrawerOpen} onOpenChange={(open) => {
          setSubFunctionDrawerOpen(open);
          // 关闭抽屉时，恢复所有子功能列表
          if (!open) {
            loadWebFunctions();
            setSelectedWebFunction(null);
          }
        }}>
          <DrawerContent direction="right" showCloseButton={false} className="h-full w-[min(500px,100%)] border-l rounded-none">
            <DrawerHeader className="flex flex-row items-center justify-between space-y-0 pb-4 border-b">
              <div className="flex items-center gap-2">
                <FileCode className="h-5 w-5 text-blue-500" />
                <DrawerTitleComp>子功能列表</DrawerTitleComp>
                <span className="text-sm text-muted-foreground">
                  ({selectedWebFunction ? `${selectedWebFunction.display_name} - ` : ""}{webSubFunctions.length})
                </span>
              </div>
              <DrawerClose asChild>
                <Button variant="ghost" size="icon" className="h-8 w-8">
                  <span className="sr-only">关闭</span>
                  ×
                </Button>
              </DrawerClose>
            </DrawerHeader>
            <div className="flex-1 overflow-y-auto p-0">
              <WebSubFunctionList
                projectIdentifier={projectId}
                subFunctions={webSubFunctions}
                loading={loading}
                selectedId={selectedSubFunctionId}
                webExecutionMode={webExecutionMode}
                onReorderSubFunctions={handleReorderSubFunctions}
                sortingDisabled={!selectedWebFunction}
                sortingLabel="可拖动当前功能下的场景上下排序，松手后保存"
                onSelectSubFunction={(subFunctionId) => {
                  setSelectedSubFunctionId(subFunctionId);
                }}
                onRenameSubFunction={handleRenameSubFunction}
                onInlineRename={handleInlineRenameSubFunction}
                webFolderNames={webFolderNames}
                onMoveSubFunction={handleMoveSubFunction}
                onDeleteSubFunction={handleDeleteSubFunction}
                onBatchMoveSubFunctions={handleBatchMoveSubFunctions}
                onGeneratedTests={() => {
                  // AI 生成完刷新当前子功能列表(图标翻对勾,total_test_cases 已落库)
                  if (selectedWebFunction?.id) {
                    loadSubFunctionsForFunction(selectedWebFunction.id);
                  }
                }}
                pagination={{
                  page,
                  pageSize,
                  total: webSubFunctions.length,
                  onPageChange: setPage,
                }}
              />
            </div>
          </DrawerContent>
        </Drawer>

        {/* 批量删除 Web 功能确认 */}
        <ConfirmDeleteDialog
          open={showBulkDelete}
          onOpenChange={setShowBulkDelete}
          title="批量删除功能"
          description={`即将删除选中的 ${selectedIds.size} 个功能,此操作不可撤销。`}
          targetLabel={webFunctions
            .filter((f) => selectedIds.has(f.id))
            .map((f) => f.display_name || f.id)}
          onConfirm={confirmBulkDelete}
        />
      </>
    );
}
