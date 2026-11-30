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
} from "lucide-react";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { APITestList, APITestDialog } from "@/features/testlab/legacy/components/api-tests";
import { APIEndpointSidebar } from "@/features/testlab/legacy/components/api-tests/api-endpoint-sidebar";
import { APIParseDialog } from "@/features/testlab/legacy/components/api-tests/api-parse-dialog";
import { APIEndpointList } from "@/features/testlab/legacy/components/api-tests/APIEndpointList";
import { CreateEndpointDialog } from "@/features/testlab/legacy/components/api-tests/create-endpoint-dialog";
import { APIFolderTree } from "@/features/testlab/legacy/components/api-tests/folder-tree";
import type { APIFolderTreeRef } from "@/features/testlab/legacy/components/api-tests/folder-tree";
import { ScenarioListPanel } from "@/features/testlab/legacy/components/scenario-tests/scenario-list-panel";
import { ScenarioOrchestrationView } from "@/features/testlab/legacy/components/scenario-tests/scenario-orchestration-view";
import { ScenarioExecutionMonitor } from "@/features/testlab/legacy/components/scenario-tests/scenario-execution-monitor";
import { ScenarioCreateDialog } from "@/features/testlab/legacy/components/scenario-tests/scenario-create-dialog";
import { AIGenerateScenarioDialog } from "@/features/testlab/legacy/components/scenario-tests/ai-generate-scenario-dialog";
import { ScenarioDetailSidebar } from "@/features/testlab/legacy/components/scenario-tests/scenario-detail-sidebar";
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
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/features/testlab/legacy/components/ui/tabs";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { Assistant } from "@langchain/langgraph-sdk";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  getFolderAPITests,
  createAPITest,
  updateAPITest,
  deleteAPITest,
  runAPITest,
} from "@/features/testlab/legacy/lib/api/api-tests";
import {
  listAPIEndpoints,
  type APIEndpoint,
} from "@/features/testlab/legacy/lib/api/api-endpoints";
import {
  createFolder,
  updateFolder,
  deleteFolder,
} from "@/features/testlab/legacy/lib/api/folders";
import { listScenarios, executeScenario } from "@/features/testlab/legacy/lib/api/scenarios";
import type {
  FolderInfo,
  FolderCreate,
} from "@/features/testlab/legacy/lib/api/types";
import type { APITest, CreateAPITestRequest } from "@/features/testlab/legacy/lib/api/api-tests";
import type { Scenario, ScenarioExecutionCandidate } from "@/features/testlab/legacy/types/scenario";

type TestMode = "endpoint" | "scenario";
type ScenarioViewMode = "orchestrate" | "monitor";

export default function APITestsPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const { t } = useLanguage();

  // 文件夹树 ref
  const folderTreeRef = React.useRef<APIFolderTreeRef>(null);

  // 模式切换状态
  const [testMode, setTestMode] = React.useState<TestMode>("endpoint");

  // 接口测试相关状态
  const [apiTests, setApiTests] = React.useState<APITest[]>([]);
  const [apiEndpoints, setApiEndpoints] = React.useState<APIEndpoint[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [selectedFolderId, setSelectedFolderId] = React.useState<string | null>(null);
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());
  const [selectedEndpointId, setSelectedEndpointId] = React.useState<string | null>(null);
  const [showEndpointSidebar, setShowEndpointSidebar] = React.useState(false);

  // 场景测试相关状态
  const [scenarios, setScenarios] = React.useState<Scenario[]>([]);
  const [selectedScenarioId, setSelectedScenarioId] = React.useState<string | null>(null);
  const [scenarioViewMode, setScenarioViewMode] = React.useState<ScenarioViewMode>("orchestrate");
  const [showScenarioSidebar, setShowScenarioSidebar] = React.useState(false);
  const [scenarioDialogOpen, setScenarioDialogOpen] = React.useState(false);
  const [scenarioRefreshTrigger, setScenarioRefreshTrigger] = React.useState(0);

  // 分页和筛选
  const [page, setPage] = React.useState(1);
  const [pageSize, setPageSize] = React.useState(20);
  const [total, setTotal] = React.useState(0);
  const [searchQuery, setSearchQuery] = React.useState("");
  const [formatFilter, setFormatFilter] = React.useState("");

  // 对话框状态
  const [apiTestDialogOpen, setApiTestDialogOpen] = React.useState(false);
  const [editingAPITest, setEditingAPITest] = React.useState<APITest | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const [deleteDialogOpen, setDeleteDialogOpen] = React.useState(false);
  const [deletingAPITest, setDeletingAPITest] = React.useState<APITest | null>(null);
  const [folderDialogOpen, setFolderDialogOpen] = React.useState(false);
  const [editingFolder, setEditingFolder] = React.useState<FolderInfo | null>(null);
  const [folderParentId, setFolderParentId] = React.useState<string | undefined>();
  const [folderFormData, setFolderFormData] = React.useState<FolderCreate>({
    name: "",
    description: "",
  });
  const [deleteFolderDialogOpen, setDeleteFolderDialogOpen] = React.useState(false);
  const [deletingFolder, setDeletingFolder] = React.useState<FolderInfo | null>(null);
  const [createAPITestFolder, setCreateAPITestFolder] = React.useState<FolderInfo | null>(null);
  const [selectedFolderName, setSelectedFolderName] = React.useState<string | undefined>();
  const [aiGenerateDialogOpen, setAiGenerateDialogOpen] = React.useState(false);
  const [apiParseDialogOpen, setApiParseDialogOpen] = React.useState(false);
  const [aiGenerateScenarioDialogOpen, setAiGenerateScenarioDialogOpen] = React.useState(false);
  const [createEndpointDialogOpen, setCreateEndpointDialogOpen] = React.useState(false);

  // AI 聊天状态（按 项目+模块 持久化，切走再切回可恢复面板与对话）
  const { openChat, activeModule } = useAIChatPanel();
  const isAIChatOpen = activeModule === "api-tests";

  const buildAssistant = React.useCallback((candidate?: ScenarioExecutionCandidate): Assistant => ({
    assistant_id: "api_agent",
    graph_id: "api_agent",
    config: {
      configurable: {
        project_identifier: projectId,
        folder_id: selectedFolderId || "",
        template_type: testMode === "endpoint" ? "api_test" : "scenario_test",
        ...(candidate ? { api_execution_candidate: candidate } : {}),
      }
    },
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    metadata: {},
    version: 1,
    name: testMode === "endpoint" ? t("apiTests.apiTestAssistant") : t("apiTests.scenarioTestAssistant"),
    context: {},
  }), [projectId, selectedFolderId, testMode]);

  // 加载 API 测试数据
  const loadAPITests = React.useCallback(async () => {
    if (testMode !== "endpoint") return;

    try {
      setLoading(true);

      // 加载端点列表（无论是根目录还是子文件夹，都加载对应的 endpoints）
      const endpoints = await listAPIEndpoints(projectId, {
        folder_id: selectedFolderId || undefined,  // undefined 表示加载所有根目录的端点
      });
      setApiEndpoints(endpoints);

      const params = {
        page,
        page_size: pageSize,
        search: searchQuery || undefined,
        script_format: formatFilter && formatFilter !== "all" ? formatFilter : undefined,
      };

      let response;
      if (selectedFolderId) {
        response = await getFolderAPITests(projectId, selectedFolderId, params);
      } else {
        const { listAPITests } = await import("@/features/testlab/legacy/lib/api/api-tests");
        response = await listAPITests(projectId, params);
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

      setApiTests(items);
      setTotal(total);
    } catch (error) {
      console.error("Failed to load API tests:", error);
      toast.error(t("apiTests.loadAPITestsFailed"));
    } finally {
      setLoading(false);
    }
  }, [projectId, selectedFolderId, page, pageSize, searchQuery, formatFilter, testMode]);

  // 加载场景测试数据
  const loadScenarios = React.useCallback(async () => {
    if (testMode !== "scenario") return;

    try {
      setLoading(true);
      const result = await listScenarios(projectId, { page: 1, page_size: 100 });
      setScenarios(result.items);
    } catch (error) {
      console.error("Failed to load scenarios:", error);
      toast.error(t("apiTests.loadScenariosFailed"));
    } finally {
      setLoading(false);
    }
  }, [projectId, testMode]);

  // 根据模式加载数据
  React.useEffect(() => {
    if (projectId) {
      if (testMode === "endpoint") {
        loadAPITests();
      } else {
        loadScenarios();
      }
    }
  }, [projectId, testMode, loadAPITests, loadScenarios]);

  // AI 助手流完成时的软刷新回调(双刷 endpoint + scenario,因为 onFinish 不知道用户切到哪个 tab;
  // 两者内部都有 testMode 早退保护,空刷零成本)。ref 稳定持有避免依赖风暴。
  // 2026-11-12 接入 onTestCreated:openChat 第 4 参不再是 undefined。
  const loadAPITestsRef = React.useRef(loadAPITests);
  const loadScenariosRef = React.useRef(loadScenarios);
  React.useEffect(() => {
    loadAPITestsRef.current = loadAPITests;
  }, [loadAPITests]);
  React.useEffect(() => {
    loadScenariosRef.current = loadScenarios;
  }, [loadScenarios]);
  const handleAITestCreated = React.useCallback(() => {
    loadAPITestsRef.current();
    loadScenariosRef.current();
  }, []);

  const handleSelectFolder = (folder: FolderInfo | null) => {
    setSelectedFolderId(folder?.id || null);
    setSelectedFolderName(folder?.name);
    setPage(1);
    setSelectedIds(new Set());
  };

  // 处理创建接口
  const handleCreateAPIEndpoint = (folderId?: string | null) => {
    setCreateEndpointDialogOpen(true);
  };

  // 处理接口创建成功
  const handleEndpointCreated = () => {
    loadAPITests();
    folderTreeRef.current?.refresh();
  };

  const handleSelectScenario = (scenarioId: string) => {
    setSelectedScenarioId(scenarioId);
    setShowScenarioSidebar(false); // 不自动打开详情侧边栏，避免遮挡编辑按钮
    setScenarioViewMode("orchestrate");
  };

  const handleCloseScenarioSidebar = () => {
    setShowScenarioSidebar(false);
  };

  const handleOpenScenarioSidebar = () => {
    setShowScenarioSidebar(true);
  };

  const handleScenarioCreated = (scenarioId: string) => {
    setSelectedScenarioId(scenarioId);
    setScenarioDialogOpen(false);
    setScenarioRefreshTrigger(prev => prev + 1);
    toast.success(t("apiTests.scenarioCreated"));
  };

  // 处理提交文件夹
  const handleSubmitFolder = async () => {
    if (!folderFormData.name.trim()) {
      toast.error(t("apiTests.folderNameRequired"));
      return;
    }
    try {
      setSubmitting(true);
      if (editingFolder) {
        // 编辑文件夹 - 使用本地更新
        const response = await updateFolder(projectId, editingFolder.id, folderFormData);
        toast.success(t("apiTests.folderUpdateSuccess"));
        setFolderDialogOpen(false);
        // 本地更新文件夹
        if (response.success && response.data) {
          folderTreeRef.current?.updateFolderLocally(editingFolder.id, response.data);
        }
      } else {
        // 创建文件夹 - 使用本地添加
        const response = await createFolder(projectId, {
          ...folderFormData,
          parent_id: folderParentId,
          folder_type: "api_test",  // 指定为 API 测试类型文件夹
        });
        toast.success(t("apiTests.folderCreateSuccess"));
        setFolderDialogOpen(false);
        // 本地添加文件夹
        if (response.success && response.data) {
          folderTreeRef.current?.addFolderLocally(response.data, folderParentId || null);
        }
      }
    } catch (error) {
      console.error("Failed to save folder:", error);
      toast.error(editingFolder ? t("apiTests.folderUpdateFailed") : t("apiTests.folderCreateFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  // 处理删除文件夹
  const handleDeleteFolder = async () => {
    if (!deletingFolder) return;

    try {
      await deleteFolder(projectId, deletingFolder.id);
      toast.success(t("apiTests.folderDeleteSuccess"));
      setDeleteFolderDialogOpen(false);
      setDeletingFolder(null);

      // 如果删除的是当前选中的文件夹，清空选中状态
      if (selectedFolderId === deletingFolder.id) {
        setSelectedFolderId(null);
        setSelectedFolderName(undefined);
        setApiEndpoints([]);
        setApiTests([]);
      }

      // 刷新文件夹树
      folderTreeRef.current?.refresh();
    } catch (error) {
      console.error("Failed to delete folder:", error);
      toast.error(error instanceof Error && error.message ? error.message : t("apiTests.folderDeleteFailed"));
    }
  };

  return (
    <>
      <div data-layout="responsive-panels" className="testlab-workspace relative flex min-h-0 overflow-hidden rounded-lg border bg-card">
        <div className="flex h-full w-full">
          {/* 左侧面板 (320px) */}
          <div className="testlab-nav-pane border-r bg-muted/10">
            {/* 模式切换 Tab */}
            <div className="p-3 border-b bg-background">
              <Tabs value={testMode} onValueChange={(v) => setTestMode(v as TestMode)}>
                <TabsList className="w-full grid grid-cols-2">
                  <TabsTrigger value="endpoint" className="gap-1.5 data-[state=active]:bg-green-50 data-[state=active]:text-green-700 data-[state=active]:border-green-200">
                    <FileCode className="h-4 w-4" />
                    {t("apiTests.endpointTest")}
                  </TabsTrigger>
                  <TabsTrigger value="scenario" className="gap-1.5 data-[state=active]:bg-purple-50 data-[state=active]:text-purple-700 data-[state=active]:border-purple-200">
                    <Workflow className="h-4 w-4" />
                    {t("apiTests.scenarioTest")}
                  </TabsTrigger>
                </TabsList>
              </Tabs>
            </div>

            {/* 文件夹树 / 场景列表 */}
            <div className="flex-1 overflow-hidden">
              {testMode === "endpoint" ? (
                <APIFolderTree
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
                  onCreateAPIEndpoint={handleCreateAPIEndpoint}
                  onSelectAPIEndpoint={(endpointId) => {
                    setSelectedEndpointId(endpointId);
                    setShowEndpointSidebar(true);
                  }}
                  selectedAPIEndpointId={selectedEndpointId}
                />
              ) : (
                <ScenarioListPanel
                  key={scenarioRefreshTrigger}
                  projectId={projectId}
                  selectedScenarioId={selectedScenarioId}
                  onSelectScenario={handleSelectScenario}
                />
              )}
            </div>

            {/* 底部操作按钮 */}
            <div className="p-3 border-t bg-background">
              {testMode === "endpoint" ? (
                <Button
                  variant="outline"
                  size="sm"
                  className="w-full justify-start gap-2"
                  onClick={() => setAiGenerateDialogOpen(true)}
                >
                  <Plus className="h-4 w-4" />
                  {t("apiTests.aiGenerateTests")}
                </Button>
              ) : (
                <Button
                  variant="outline"
                  size="sm"
                  className="w-full justify-start gap-2"
                  onClick={() => setScenarioDialogOpen(true)}
                >
                  <Plus className="h-4 w-4" />
                  {t("apiTests.manuallyCreateScenario")}
                </Button>
              )}
            </div>
          </div>

          {/* 中间主区域 */}
          <div className="flex-1 flex flex-col min-h-0 bg-background">
            {/* 工具栏 */}
            <div className="flex items-center justify-between border-b px-4 py-3 bg-muted/20">
              <div className="flex items-center gap-2">
                {testMode === "endpoint" ? (
                  <>
                    <Layers className="h-5 w-5 text-blue-500" />
                    <div>
                      <h2 className="text-lg font-semibold">
                        {selectedFolderName || t("apiTests.allEndpoints")}
                      </h2>
                      <p className="text-xs text-muted-foreground">
                        {apiEndpoints.length}{t("apiTests.endpointsCount")}
                      </p>
                    </div>
                  </>
                ) : (
                  <>
                    <Workflow className="h-5 w-5 text-purple-500" />
                    <div>
                      <h2 className="text-lg font-semibold">
                        {scenarioViewMode === "orchestrate" ? t("apiTests.scenarioOrchestration") : t("apiTests.executionMonitor")}
                      </h2>
                      <p className="text-xs text-muted-foreground">
                        {scenarios.length}{t("apiTests.scenariosCount")}
                      </p>
                    </div>
                  </>
                )}
              </div>

              <div className="flex items-center gap-2">
                {testMode === "endpoint" ? (
                  <>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setApiParseDialogOpen(true)}
                    >
                      <FileCode className="mr-2 h-4 w-4" />
                      {t("apiTests.parseAPI")}
                    </Button>
                    <Button
                      size="sm"
                      onClick={() => openChat("api-tests", buildAssistant(), testMode === "endpoint" ? t("apiTests.apiTestAssistant") : t("apiTests.scenarioTestAssistant"), handleAITestCreated, undefined, "split")}
                      className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                    >
                      <MessageSquare className="mr-2 h-4 w-4" />
                      {t("apiTests.aiAssistant")}
                    </Button>
                  </>
                ) : (
                  <>
                    <Button
                      size="sm"
                      onClick={() => setAiGenerateScenarioDialogOpen(true)}
                      className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all gap-2"
                    >
                      <Sparkles className="h-4 w-4" />
                      {t("apiTests.aiGenerateScenarios")}
                    </Button>
                    <div className="flex bg-muted p-1 rounded-lg">
                      <Button
                        variant={scenarioViewMode === "orchestrate" ? "default" : "ghost"}
                        size="sm"
                        className="h-8 px-3"
                        onClick={() => setScenarioViewMode("orchestrate")}
                      >
                        <Layers className="h-4 w-4 mr-1" />
                        {t("apiTests.orchestrate")}
                      </Button>
                      <Button
                        variant={scenarioViewMode === "monitor" ? "default" : "ghost"}
                        size="sm"
                        className="h-8 px-3"
                        onClick={() => setScenarioViewMode("monitor")}
                      >
                        <Play className="h-4 w-4 mr-1" />
                        {t("apiTests.monitor")}
                      </Button>
                    </div>
                    <Button
                      size="sm"
                      onClick={() => openChat("api-tests", buildAssistant(), t("apiTests.scenarioTestAssistant"), handleAITestCreated, undefined, "split")}
                      className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
                    >
                      <MessageSquare className="mr-2 h-4 w-4" />
                      {t("apiTests.aiAssistant")}
                    </Button>
                  </>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    if (testMode === "endpoint") {
                      loadAPITests();
                    } else {
                      setScenarioRefreshTrigger(prev => prev + 1);
                    }
                  }}
                >
                  <RefreshCw className="h-4 w-4" />
                </Button>
              </div>
            </div>

            {/* 模式内容区域 */}
            <div className="flex-1 overflow-hidden relative flex flex-col">
              {testMode === "endpoint" ? (
                /* 接口列表 - 占满主区域 */
                <div className="flex-1 min-h-0 overflow-y-auto">
                  <APIEndpointList
                    endpoints={apiEndpoints}
                    loading={loading}
                    selectedEndpointId={selectedEndpointId}
                    onSelectEndpoint={(endpointId) => {
                      setSelectedEndpointId(endpointId);
                      setShowEndpointSidebar(true);
                    }}
                    onSearch={() => {}}
                    folderName={selectedFolderName}
                  />
                </div>
              ) : (
                <>
                  {/* Scenario test mode */}
                  {scenarioViewMode === "orchestrate" ? (
                    <div className="flex-1 min-h-0 overflow-y-auto p-6">
                      <ScenarioOrchestrationView
                        projectId={projectId}
                        scenarioId={selectedScenarioId}
                        onScenarioUpdate={() => setScenarioRefreshTrigger(prev => prev + 1)}
                        onOpenSidebar={handleOpenScenarioSidebar}
                      />
                    </div>
                  ) : (
                    <div className="flex-1 min-h-0 overflow-y-auto p-6">
                      <ScenarioExecutionMonitor
                        scenarioId={selectedScenarioId}
                      />
                    </div>
                  )}
                </>
              )}
            </div>
          </div>

          {/* 右侧悬浮详情侧边栏 */}
          {testMode === "endpoint" && showEndpointSidebar && selectedEndpointId && (
            <div
              className={cn(
                "absolute right-0 top-0 z-30 h-full w-[min(600px,100%)] bg-background transition-transform duration-300 ease-in-out border-l shadow-xl",
                showEndpointSidebar ? "translate-x-0" : "translate-x-full"
              )}
            >
              <APIEndpointSidebar
                endpointId={selectedEndpointId}
                projectId={projectId}
                onClose={() => {
                  setShowEndpointSidebar(false);
                  setSelectedEndpointId(null);
                  loadAPITests();
                }}
                onGenerateTest={() => {
                  setShowEndpointSidebar(false);
                  openChat("api-tests", buildAssistant(), testMode === "endpoint" ? t("apiTests.apiTestAssistant") : t("apiTests.scenarioTestAssistant"), handleAITestCreated, t("apiTests.generateTestsForEndpoint", { id: selectedEndpointId }), "split");
                }}
                onOpenAIChat={(prompt) => {
                  setShowEndpointSidebar(false);
                  openChat("api-tests", buildAssistant(), testMode === "endpoint" ? t("apiTests.apiTestAssistant") : t("apiTests.scenarioTestAssistant"), handleAITestCreated, prompt, "split");
                }}
                onRefresh={() => {
                  loadAPITests();
                  folderTreeRef.current?.refresh();
                }}
              />
            </div>
          )}

          {testMode === "scenario" && showScenarioSidebar && selectedScenarioId && (
            <div
              className={cn(
                "absolute right-0 top-0 z-30 h-full w-[min(500px,100%)] bg-background transition-transform duration-300 ease-in-out border-l shadow-xl",
                showScenarioSidebar ? "translate-x-0" : "translate-x-full"
              )}
            >
              <ScenarioDetailSidebar
                scenarioId={selectedScenarioId}
                projectId={projectId}
                onClose={() => {
                  setShowScenarioSidebar(false);
                  // 不要 setSelectedScenarioId(null)，保持场景选中状态
                }}
                onScenarioUpdated={() => {
                  setScenarioRefreshTrigger(prev => prev + 1);
                }}
                onOpenAIChat={(prompt, candidate) => {
                  // 只有本次用户明确选择的场景和 Origin 进入候选；后端再授权，不能从 prompt 推断。
                  setShowScenarioSidebar(false);
                  openChat("api-tests", buildAssistant(candidate), t("apiTests.scenarioTestAssistant"), handleAITestCreated, prompt, "split");
                }}
              />
            </div>
          )}
        </div>
      </div>

      {/* 各种对话框 */}
        {/* API解析对话框 */}
        <APIParseDialog
          open={apiParseDialogOpen}
          onOpenChange={setApiParseDialogOpen}
          projectIdentifier={projectId}
          onSuccess={() => {
            toast.success(t("apiTests.apiDocParseSuccess"));
            loadAPITests();
            folderTreeRef.current?.refresh();
          }}
        />

        {/* 创建接口对话框 */}
        <CreateEndpointDialog
          open={createEndpointDialogOpen}
          onOpenChange={setCreateEndpointDialogOpen}
          projectId={projectId}
          folderId={selectedFolderId}
          onSuccess={handleEndpointCreated}
        />

        {/* 场景AI生成对话框 */}
        <AIGenerateScenarioDialog
          open={aiGenerateScenarioDialogOpen}
          onOpenChange={setAiGenerateScenarioDialogOpen}
          projectIdentifier={projectId}
          onOpenChat={(prompt) => {
            openChat("api-tests", buildAssistant(), testMode === "endpoint" ? t("apiTests.apiTestAssistant") : t("apiTests.scenarioTestAssistant"), handleAITestCreated, prompt, "split");
          }}
        />

        {/* 场景创建对话框 */}
        <ScenarioCreateDialog
          open={scenarioDialogOpen}
          onOpenChange={setScenarioDialogOpen}
          projectId={projectId}
          onSuccess={handleScenarioCreated}
        />

        {/* 文件夹对话框 */}
        <Dialog open={folderDialogOpen} onOpenChange={setFolderDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>
                {editingFolder ? t("apiTests.editFolder") : t("apiTests.createFolder")}
              </DialogTitle>
              <DialogDescription>
                {editingFolder ? t("apiTests.editFolderInfo") : t("apiTests.createNewFolder")}
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="folder-name">{t("apiTests.folderNameLabel")}</Label>
                <Input
                  id="folder-name"
                  value={folderFormData.name}
                  onChange={(e) =>
                    setFolderFormData({ ...folderFormData, name: e.target.value })
                  }
                  placeholder={t("apiTests.enterFolderName")}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="folder-description">{t("apiTests.descriptionLabel")}</Label>
                <Textarea
                  id="folder-description"
                  value={folderFormData.description}
                  onChange={(e) =>
                    setFolderFormData({
                      ...folderFormData,
                      description: e.target.value,
                    })
                  }
                  placeholder={t("apiTests.enterDescription")}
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
          title={t("apiTests.deleteFolderTitle")}
          description={t("apiTests.deleteFolderMessage", { name: deletingFolder?.name || "" })}
          targetLabel={deletingFolder?.name}
          confirmLabel={t("common.delete")}
          cancelLabel={t("common.cancel")}
          onConfirm={handleDeleteFolder}
        />
      </>
    );
}
