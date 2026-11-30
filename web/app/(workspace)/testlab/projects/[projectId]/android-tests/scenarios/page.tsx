"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  Smartphone,
  Bot,
  Play,
  FileCode,
  ClipboardList,
  Loader2,
  Usb,
  Keyboard,
  ShieldCheck,
  Sparkles,
  RefreshCw,
  Plus,
  Workflow,
  Cpu,
} from "lucide-react";
import { Assistant } from "@langchain/langgraph-sdk";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { toast } from "sonner";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  createAndroidScenario,
  listAndroidScenarios,
  reorderAndroidScenarios,
  executeAndroidScenarios,
  getAndroidRun,
  cancelAndroidRun,
  listAndroidScriptAttachments,
  bindAndroidScenarioScript,
  type AndroidScriptAttachment,
  type AndroidRun,
  type AndroidTestScenario,
} from "@/features/testlab/legacy/lib/api/android-tests";
import { getProject } from "@/features/testlab/legacy/lib/api/projects";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";
import { ScenarioCardList } from "@/features/testlab/legacy/components/scenario-sort/scenario-card-list";
import { ScenarioDragHandle, useSortableScenarioItem } from "@/features/testlab/legacy/components/scenario-sort/scenario-dnd";
import { collectAllScenarioPages, reorderAndConfirm } from "@/features/testlab/legacy/lib/scenario-order";

function AndroidScenarioCard({ scenario, sortingEnabled, selected, onSelect }: {
  scenario: AndroidTestScenario;
  sortingEnabled: boolean;
  selected: boolean;
  onSelect: () => void;
}) {
  const sortable = useSortableScenarioItem(scenario.id, !sortingEnabled);
  return (
    <div ref={sortable.setNodeRef} style={sortable.style}>
      <div
        role="button"
        tabIndex={0}
        onClick={onSelect}
        onKeyDown={(event) => {
          if ((event.key === "Enter" || event.key === " ") && event.target === event.currentTarget) {
            event.preventDefault();
            onSelect();
          }
        }}
        className={cn(
          "h-full w-full rounded-lg border bg-card p-4 text-left transition-all hover:border-blue-300 hover:bg-accent/50 hover:shadow-sm",
          selected && "border-blue-500 bg-blue-50/70 dark:bg-blue-950/20"
        )}
      >
        <div className="mb-2 flex items-center gap-2">
          <span onClick={(event) => event.stopPropagation()}>
            <ScenarioDragHandle name={scenario.name} disabled={!sortingEnabled} attributes={sortable.attributes} listeners={sortable.listeners} />
          </span>
          <FileCode className="h-4 w-4 text-blue-500 shrink-0" />
          <span className="font-medium truncate">{scenario.name}</span>
          <Badge variant="outline" className="ml-auto text-xs shrink-0">{scenario.priority}</Badge>
          <Badge variant={scenario.script_path ? "secondary" : "outline"} className="text-[10px] shrink-0">{scenario.script_path ? "已绑定脚本" : "未绑定脚本"}</Badge>
        </div>
        <p className="line-clamp-2 text-xs text-muted-foreground">{scenario.description || "暂无描述"}</p>
        <div className="mt-2 text-[11px] text-muted-foreground">{scenario.tags.join(", ")}</div>
      </div>
    </div>
  );
}

type AndroidScenario = {
  id: string;
  name: string;
  description: string;
  priority: "P0" | "P1" | "P2";
  tags: string;
};

type AndroidAiAction =
  | "environment"
  | "playground"
  | "input"
  | "plan"
  | "script"
  | "execute"
  | "artifacts"
  | "full"
  | "devices"
  | "troubleshoot"
  | "appium";
type QuickAction = { title: string; desc: string; icon: React.ElementType; action: AndroidAiAction };

export default function AndroidScenariosPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const [project, setProject] = React.useState<ProjectInfo | null>(null);

  const [appPackage, setAppPackage] = React.useState("");
  const [deviceId, setDeviceId] = React.useState("");
  const [apkPath, setApkPath] = React.useState("");
  const [testGoal, setTestGoal] = React.useState(
    "请为当前 Android App 生成一套登录/核心流程的 Appium + Midscene 端到端测试。"
  );
  const [scenarios, setScenarios] = React.useState<AndroidTestScenario[]>([]);
  const [selectedScenarioId, setSelectedScenarioId] = React.useState<string | null>(null);
  const [scenariosLoading, setScenariosLoading] = React.useState(false);
  const [scenarioLoadError, setScenarioLoadError] = React.useState<string | null>(null);
  const loadedProjectIdRef = React.useRef<string | null>(null);
  const latestScenarioLoadRef = React.useRef<{
    projectId: string;
    sequence: symbol;
  } | null>(null);
  const scenariosRef = React.useRef<AndroidTestScenario[]>([]);
  const selectedScenarioIdRef = React.useRef<string | null>(selectedScenarioId);
  React.useEffect(() => {
    selectedScenarioIdRef.current = selectedScenarioId;
  }, [selectedScenarioId]);
  React.useEffect(() => {
    scenariosRef.current = scenarios;
  }, [scenarios]);
  const [createScenarioOpen, setCreateScenarioOpen] = React.useState(false);
  const [selectedRunIds, setSelectedRunIds] = React.useState<Set<string>>(new Set());
  const [currentRun, setCurrentRun] = React.useState<AndroidRun | null>(null);
  const [executeOpen, setExecuteOpen] = React.useState(false);
  const [executing, setExecuting] = React.useState(false);
  const [cancelling, setCancelling] = React.useState(false);
  const [executionTimeout, setExecutionTimeout] = React.useState("300");
  const [bindingOpen, setBindingOpen] = React.useState(false);
  const [scriptAttachments, setScriptAttachments] = React.useState<AndroidScriptAttachment[]>([]);
  const [selectedAttachmentId, setSelectedAttachmentId] = React.useState("");
  const [loadingScripts, setLoadingScripts] = React.useState(false);
  const [bindingScript, setBindingScript] = React.useState(false);
  const [scriptLoadIssue, setScriptLoadIssue] = React.useState<string | null>(null);
  const [scenarioForm, setScenarioForm] = React.useState<AndroidScenario>({
    id: "",
    name: "",
    description: "",
    priority: "P1",
    tags: "android, appium, midscene",
  });

  const { openChat } = useAIChatPanel();
  const activeRunId = currentRun?.status === "running" || currentRun?.status === "pending"
    ? currentRun.id
    : null;
  const [pollingIssue, setPollingIssue] = React.useState<string | null>(null);
  const [reloadToken, setReloadToken] = React.useState(0);
  React.useEffect(() => {
    setPollingIssue(null);
    if (!activeRunId) return;
    let cancelled = false;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const next = await getAndroidRun(projectId, activeRunId);
        if (!cancelled) {
          setCurrentRun(next);
          setPollingIssue(null);
        }
      } catch (error) {
        if (!cancelled) {
          setPollingIssue("读取运行状态失败，将在后台重试：" + (error as Error).message);
        }
      } finally {
        inFlight = false;
      }
    };
    void poll();
    const timer = window.setInterval(poll, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeRunId, projectId, reloadToken]);

  const buildAssistant = React.useCallback(
    (): Assistant => ({
      assistant_id: "android_agent",
      graph_id: "android_agent",
      config: {
        configurable: {
          project_identifier: projectId,
          scenario_id: selectedScenarioId || "",
          folder_id: "",
          template_type: "android_test",
          app_package: appPackage,
          device_id: deviceId,
          apk_path: apkPath,
        },
      },
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      metadata: {},
      version: 1,
      name: "Android 测试智能体",
      context: {},
    }),
    [projectId, selectedScenarioId, appPackage, deviceId, apkPath]
  );

  React.useEffect(() => {
    const loadProject = async () => {
      try {
        const response = await getProject(projectId);
        if (response.success && response.data) {
          setProject(response.data);
        }
      } catch (error) {
        console.error("Failed to load project info:", error);
      }
    };
    if (projectId) loadProject();
  }, [projectId]);

  const loadScenarios = React.useCallback(async () => {
    const request = { projectId, sequence: Symbol("scenario-load") };
    latestScenarioLoadRef.current = request;
    loadedProjectIdRef.current = null;
    setScenariosLoading(true);
    setScenarioLoadError(null);
    try {
      const all = await collectAllScenarioPages(async (page) =>
        listAndroidScenarios(projectId, { p: page, page_size: 100 })
      );
      if (latestScenarioLoadRef.current !== request) return undefined;
      // 外部标识只标识本次列表来源；响应的 project_id 是内部 UUID，绝不能直接比较二者。
      // 项目切换后，旧请求不得覆盖新列表或重新打开排序；保存时仍由后端校验数据库项目归属。
      loadedProjectIdRef.current = projectId;
      setScenarios(all);
      const currentId = selectedScenarioIdRef.current;
      const current = currentId
        ? all.find((item) => item.id === currentId)
        : all[0];
      if (current && currentId !== current.id) {
        setSelectedScenarioId(current.id);
        setTestGoal(`${current.name}\n${current.description || ""}`.trim());
      } else if (!current) {
        setSelectedScenarioId(null);
      }
      return all;
    } catch (error) {
      if (latestScenarioLoadRef.current !== request) return undefined;
      console.error("Failed to load Android scenarios:", error);
      setScenarios([]);
      setSelectedScenarioId(null);
      setScenarioLoadError(error instanceof Error && error.message ? error.message : "场景加载失败，请重试");
      return undefined;
    } finally {
      if (latestScenarioLoadRef.current === request) {
        setScenariosLoading(false);
      }
    }
  }, [projectId]);

  const handleReorderScenarios = React.useCallback(async (orderedIds: string[]) => {
    if (orderedIds.length === 0) {
      return await loadScenarios();
    }
    if (loadedProjectIdRef.current !== projectId) {
      throw new Error("当前项目场景列表尚未完整加载，已拒绝保存排序");
    }
    const previous = scenariosRef.current;
    if (new Set(previous.map((scenario) => scenario.project_id)).size !== 1) {
      throw new Error("场景列表内部项目归属不一致，已拒绝保存排序");
    }
    const confirmed = await reorderAndConfirm({
      projectIdentifier: projectId,
      folderId: null,
      previous,
      orderedIds,
      save: (identifier, _folderId, items) => reorderAndroidScenarios(identifier, items),
    });
    setScenarios(confirmed);
    return confirmed;
  }, [projectId, loadScenarios]);

  React.useEffect(() => {
    void loadScenarios();
    return () => {
      latestScenarioLoadRef.current = null;
      loadedProjectIdRef.current = null;
    };
  }, [loadScenarios]);

  // AI 助手流完成时的软刷新回调(ref 稳定持有,避免依赖风暴)
  // 2026-11-12 接入 onTestCreated:openChat 第 4 参不再是 undefined。
  const loadScenariosRef = React.useRef(loadScenarios);
  React.useEffect(() => {
    loadScenariosRef.current = loadScenarios;
  }, [loadScenarios]);
  const handleAITestCreated = React.useCallback(() => {
    loadScenariosRef.current();
  }, []);

  const selectedScenario =
    scenarios.find((item) => item.id === selectedScenarioId) || null;

  const openExecution = () => {
    setSelectedRunIds(new Set(selectedScenarioId ? [selectedScenarioId] : []));
    setExecuteOpen(true);
  };
  const executeSelected = async () => {
    const timeout = Number(executionTimeout);
    if (selectedRunIds.size === 0) return toast.error("至少选择一个 Android 场景");
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 3600) return toast.error("超时须为 1~3600 秒整数");
    setExecuting(true);
    try {
      const run = await executeAndroidScenarios(projectId, Array.from(selectedRunIds), {
        device_id: deviceId.trim() || undefined,
        timeout,
      });
      setCurrentRun(run);
      setExecuteOpen(false);
      toast.success(`已创建父运行 ${run.identifier}，正在执行；只生成一份汇总报告`);
    } catch (error) {
      toast.error("执行 Android 场景失败: " + (error as Error).message);
    } finally {
      setExecuting(false);
    }
  };
  const cancelCurrentRun = async () => {
    if (!currentRun || !activeRunId) return;
    setCancelling(true);
    try {
      await cancelAndroidRun(projectId, currentRun.id);
      const final = await getAndroidRun(projectId, currentRun.id);
      setCurrentRun(final);
      toast.success(`父运行 ${currentRun.identifier} 已取消并生成汇总报告`);
    } catch (error) {
      toast.error("取消 Android 父运行失败: " + (error as Error).message);
    } finally {
      setCancelling(false);
    }
  };

  const openScriptBinding = () => {
    setSelectedAttachmentId("");
    setScriptAttachments([]);
    setScriptLoadIssue(null);
    setBindingOpen(true);
  };

  const loadScriptAttachments = async () => {
    setLoadingScripts(true);
    setScriptLoadIssue(null);
    try {
      const result = await listAndroidScriptAttachments(projectId);
      setScriptAttachments(result.items);
    } catch (error) {
      setScriptLoadIssue("读取脚本附件失败：" + (error as Error).message);
    } finally {
      setLoadingScripts(false);
    }
  };

  const bindScript = async () => {
    if (!selectedScenarioId || !selectedAttachmentId) return;
    setBindingScript(true);
    try {
      const next = await bindAndroidScenarioScript(
        projectId,
        selectedScenarioId,
        selectedAttachmentId
      );
      setScenarios((previous) => previous.map((scenario) =>
        scenario.id === next.id ? next : scenario
      ));
      setBindingOpen(false);
      toast.success(`场景「${next.name}」已绑定脚本 ${next.script_path || ""}`);
    } catch (error) {
      toast.error("绑定脚本失败：" + (error as Error).message);
    } finally {
      setBindingScript(false);
    }
  };

  const createScenario = async () => {
    if (!scenarioForm.name.trim()) return;
    try {
      const next = await createAndroidScenario(projectId, {
        name: scenarioForm.name.trim(),
        description: scenarioForm.description.trim(),
        priority: scenarioForm.priority,
        tags: scenarioForm.tags
          .split(",")
          .map((tag) => tag.trim())
          .filter(Boolean),
        app_package: appPackage || undefined,
        device_id: deviceId || undefined,
        apk_path: apkPath || undefined,
      });
      setScenarios((prev) => [...prev.filter((scenario) => scenario.id !== next.id), next]
        .sort((left, right) => left.sort_order - right.sort_order || left.id.localeCompare(right.id)));
      setSelectedScenarioId(next.id);
      setTestGoal(`${next.name}\n${next.description || ""}`.trim());
      setScenarioForm({
        id: "",
        name: "",
        description: "",
        priority: "P1",
        tags: "android, appium, midscene",
      });
      setCreateScenarioOpen(false);
    } catch (error) {
      console.error("Failed to create Android scenario:", error);
    }
  };

  const projectName = project?.name || projectId;
  const scenarioSummary = selectedScenario
    ? `${selectedScenario.name}(${selectedScenario.priority})- ${selectedScenario.description || "暂无描述"}`
    : "未选择";
  const sharedContext = `项目名称: ${projectName}\n项目标识: ${projectId}\n项目描述: ${project?.description || "暂无"}\nApp 包名: ${appPackage || "待确认"}\n设备 ID: ${deviceId || "自动检测或待确认"}\nAPK 路径/安装说明: ${apkPath || "待确认/已安装"}\n当前测试场景: ${scenarioSummary}\n当前 scenario_id: ${selectedScenarioId || "未选择；请先创建或选择场景"}\n测试目标: ${testGoal || "待补充"}`;

  const buildAndroidPrompt = (action: AndroidAiAction) => {
    const actionInstructions: Record<AndroidAiAction, string> = {
      environment:
        "请基于当前项目上下文检测 Android 测试环境。优先调用 setup_android_workspace、check_android_environment、list_android_devices;输出环境状态、设备状态、缺失项和修复命令。",
      playground:
        "请基于当前项目上下文给出 Midscene Android Playground 验证方案。说明如何启动 npx --yes @midscene/android-playground,并设计 Act/Query/Assert/Tap 的验证步骤。",
      input:
        "请基于当前 App 和测试场景分析 Android 输入稳定性风险,给出 keyboardDismissStrategy、autoDismissKeyboard、imeStrategy=always-yadb 的配置建议和脚本示例。",
      plan: "请基于当前测试场景生成 Android 测试计划,并调用 save_android_test_plan 保存成果物。计划需要包含范围、优先级、前置条件、风险点、设备要求、权限弹窗策略和验收标准。",
      script:
        "请基于当前测试场景生成可执行的 Appium + Midscene 链路:默认走 Appium 定位与操作,连续 3 次定位失败时切 Midscene 视觉兜底;产出 save_android_test_script 保存成果物。",
      execute:
        "请基于当前项目最近保存的 Android 测试脚本执行测试。先查询/下载脚本,再执行 execute_android_script,并调用 save_android_test_report 归档报告。",
      artifacts:
        "请调用 list_android_artifacts 查询当前项目 Android 测试成果物,并按测试计划、测试用例、脚本、报告分类总结,指出缺失的下一步动作。",
      full: "请基于当前项目和测试场景执行 Android 全流程测试:环境检查、测试计划、测试用例、Appium/Midscene 脚本、执行报告,并确保所有成果物保存到数据库或 MinIO。",
      devices:
        "请调用 list_android_devices 扫描连接设备,结合当前设备 ID 判断可用性,推荐测试设备,并给出 unauthorized/offline/device 状态处理建议。",
      troubleshoot:
        "请基于当前项目上下文给出 Android 真机/模拟器连接排障方案,覆盖 USB 调试、安全调试、adb devices、驱动、ANDROID_HOME、adb server 重启等。",
      appium:
        "请基于当前测试场景生成 Appium 驱动方案:1) 使用 appium-mcp 提供的 driver 工具初始化会话,platformName=Android、automationName=UiAutomator2、deviceName=当前 device_id;2) 元素定位优先 accessibility id / id / xpath;3) 连续 3 次定位不到时,切换 Midscene 视觉驱动完成本步骤,然后回到 Appium;4) 会话结束调用 quit;5) 把整段脚本按 save_android_test_script 归档。",
    };

    return `${actionInstructions[action]}\n\n【当前上下文】\n${sharedContext}`;
  };

  const openAndroidAction = (action: AndroidAiAction) =>
    openChat(
      "android-tests",
      buildAssistant(),
      "Android 测试智能体",
      handleAITestCreated,
      buildAndroidPrompt(action)
    );

  const quickActions: QuickAction[] = [
    { title: "Appium 驱动方案", desc: "生成 Appium + UiAutomator2 脚本骨架", icon: Cpu, action: "appium" },
    { title: "Midscene 兜底", desc: "定位失败时视觉辅助的降级链路", icon: Bot, action: "script" },
    { title: "环境检查", desc: "ADB、Appium Server、Midscene 模型与 workspace", icon: Usb, action: "environment" },
    { title: "Playground 指引", desc: "零代码验证 Midscene 视觉连接", icon: Bot, action: "playground" },
    { title: "输入法策略", desc: "处理键盘遮挡、英文被中文输入法改写", icon: Keyboard, action: "input" },
    { title: "生成测试计划", desc: "覆盖范围、优先级、权限弹窗和风险", icon: ClipboardList, action: "plan" },
    { title: "生成脚本", desc: "Appium + Midscene TypeScript + Vitest", icon: FileCode, action: "script" },
    { title: "执行与归档报告", desc: "下载脚本、运行、保存 HTML 报告", icon: Play, action: "execute" },
    { title: "查询成果物", desc: "查看计划、用例、脚本、报告附件", icon: FileCode, action: "artifacts" },
    { title: "连接排障", desc: "ADB / USB / 驱动 / server 重启", icon: ShieldCheck, action: "troubleshoot" },
  ];

  return (
    <div className="space-y-4">
      {/* 顶部说明 */}
      <div className="rounded-lg border bg-gradient-to-r from-blue-50 to-purple-50 p-4 dark:from-blue-950/30 dark:to-purple-950/30">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-gradient-to-br from-blue-500 to-purple-500 shadow">
              <Smartphone className="h-5 w-5 text-white" />
            </div>
            <div>
              <h2 className="text-lg font-semibold">Android 场景设计</h2>
              <div className="text-sm text-muted-foreground">
                场景驱动走 <Badge variant="outline" className="mx-0.5 text-[10px]">appium-mcp</Badge>
                链式使用 UiAutomator2;连续 3 次定位失败自动降级{" "}
                <Badge variant="outline" className="mx-0.5 text-[10px]">Midscene</Badge> 视觉兜底
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => openAndroidAction("full")}
              className="bg-gradient-to-r from-blue-500 to-purple-500 text-white border-0 hover:from-blue-600 hover:to-purple-600"
            >
              <Sparkles className="mr-2 h-4 w-4" />
              AI 全流程
            </Button>
            <Button
              size="sm"
              onClick={() => setCreateScenarioOpen(true)}
            >
              <Plus className="mr-2 h-4 w-4" />
              新建场景
            </Button>
          </div>
        </div>
      </div>

      {/* 上下文配置 */}
      <div className="rounded-lg border bg-card p-4">
        <div className="testlab-stats-grid">
          <div className="space-y-1.5">
            <Label htmlFor="app-package">App 包名</Label>
            <Input
              id="app-package"
              placeholder="com.example.app"
              value={appPackage}
              onChange={(e) => setAppPackage(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="device-id">设备序列号</Label>
            <Input
              id="device-id"
              placeholder="emulator-5554 / adb udid"
              value={deviceId}
              onChange={(e) => setDeviceId(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="apk-path">APK 路径 / 安装说明</Label>
            <Input
              id="apk-path"
              placeholder="backend/workspace/android/app.apk"
              value={apkPath}
              onChange={(e) => setApkPath(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="test-goal">测试目标</Label>
            <Input
              id="test-goal"
              placeholder="登录、首页、下单流程"
              value={testGoal}
              onChange={(e) => setTestGoal(e.target.value)}
            />
          </div>
        </div>
        <p className="mt-2 text-xs text-muted-foreground">
          到 <a className="underline" href={`/testlab/projects/${projectId}/android-tests/devices`}>设备列表</a> 页可查看实时 adb 扫描结果。
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-3 border-t pt-3">
          <Button size="sm" variant="outline" onClick={openScriptBinding} disabled={!selectedScenario}>
            <FileCode className="mr-2 h-4 w-4" />绑定已有脚本
          </Button>
          <span className="min-w-0 flex-1 text-xs text-muted-foreground">
            {selectedScenario
              ? selectedScenario.script_path
                ? `当前脚本：${selectedScenario.script_path}`
                : "当前场景尚未绑定脚本；保存附件后需绑定才能参与执行。"
              : "请先选择场景。"}
          </span>
          <Button size="sm" onClick={openExecution} disabled={!selectedScenarioId || !!activeRunId}>
            <Play className="mr-2 h-4 w-4" />执行所选场景
          </Button>
          {currentRun && <Button variant="outline" size="sm" onClick={() => setExecuteOpen(true)}><ClipboardList className="mr-2 h-4 w-4" />运行 {currentRun.identifier}</Button>}
          <Button variant="outline" size="sm" asChild>
            <a href={`/testlab/projects/${projectId}/android-tests/reports`}>查看汇总报告</a>
          </Button>
        </div>
      </div>

      {/* 场景列表 */}
      <div className="rounded-lg border bg-card p-4">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold">测试场景</h3>
            <p className="text-xs text-muted-foreground">
              选择一个场景后,AI 会基于此生成计划、用例、脚本并执行。
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={() => setCreateScenarioOpen(true)}>
            <Plus className="mr-2 h-4 w-4" />
            新建场景
          </Button>
        </div>

        {scenariosLoading ? (
          <div className="rounded-lg border border-dashed bg-background p-8 text-center text-sm text-muted-foreground">
            正在加载 Android 测试场景...
          </div>
        ) : scenarioLoadError ? (
          <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 p-8 text-center text-sm text-destructive">
            <p>场景加载失败：{scenarioLoadError}</p>
            <Button variant="outline" size="sm" className="mt-4" onClick={() => void loadScenarios()}>
              <RefreshCw className="mr-2 h-4 w-4" />重新加载
            </Button>
          </div>
        ) : scenarios.length === 0 ? (
          <div className="rounded-lg border border-dashed bg-background p-8 text-center text-sm text-muted-foreground">
            还没有场景。点击「新建场景」创建第一个,例如「登录流程 - 正常验证码登录」。
          </div>
        ) : (
          <ScenarioCardList scenarios={scenarios} saveOrder={handleReorderScenarios} disabledLabel="项目场景完整加载后可排序">
            {(scenario, sortingEnabled) => (
              <AndroidScenarioCard
                key={scenario.id}
                scenario={scenario}
                sortingEnabled={sortingEnabled}
                selected={selectedScenarioId === scenario.id}
                onSelect={() => {
                  setSelectedScenarioId(scenario.id);
                  setTestGoal(`${scenario.name}\n${scenario.description || ""}`.trim());
                }}
              />
            )}
          </ScenarioCardList>
        )}
      </div>

      {/* 驱动链路说明 */}
      <div className="grid gap-4 md:grid-cols-2">
        <div className="rounded-lg border bg-card p-4">
          <div className="mb-2 flex items-center gap-2 font-medium">
            <Cpu className="h-4 w-4 text-blue-500" />
            Appium 驱动链(主)
          </div>
          <p className="text-xs leading-relaxed text-muted-foreground">
            通过 <code className="rounded bg-muted px-1 py-0.5">appium-mcp</code> 调用 UiAutomator2;
            提供稳定元素定位、输入、滚动、截图、设备信息。
            使用前请在 <a className="underline" href="/settings/mcp">MCP 服务</a> 里启用 appium-mcp
            并启动本地 Appium Server(默认 4723 端口)。
          </p>
        </div>
        <div className="rounded-lg border bg-card p-4">
          <div className="mb-2 flex items-center gap-2 font-medium">
            <Bot className="h-4 w-4 text-purple-500" />
            Midscene 视觉兜底
          </div>
          <p className="text-xs leading-relaxed text-muted-foreground">
            当 Appium 在同一元素上 <strong>连续 3 次定位失败</strong>(NoSuchElement / StaleElementReference)时,
            自动切换到 Midscene 视觉驱动完成当前步骤,然后回到 Appium 继续后续步骤。
            这一策略同样适用于 Web 测试场景。
          </p>
        </div>
      </div>

      {/* 快捷操作 */}
      <div className="rounded-lg border bg-card p-4">
        <div className="mb-3 flex items-center gap-2">
          <Workflow className="h-4 w-4 text-muted-foreground" />
          <h3 className="text-sm font-semibold">快捷操作</h3>
        </div>
        <div className="testlab-card-grid">
          {quickActions.map((item) => (
            <button
              key={item.title}
              onClick={() => openAndroidAction(item.action)}
              className="rounded-lg border bg-card p-3 text-left transition-all hover:border-blue-300 hover:bg-accent/50 hover:shadow-sm"
            >
              <div className="mb-1.5 flex items-center gap-1.5 font-medium text-sm">
                <item.icon className="h-3.5 w-3.5 text-blue-500" />
                {item.title}
              </div>
              <p className="text-xs text-muted-foreground leading-relaxed">
                {item.desc}
              </p>
            </button>
          ))}
        </div>
      </div>

      <Dialog open={bindingOpen} onOpenChange={(open) => {
        if (!bindingScript) setBindingOpen(open);
      }}>
        <DialogContent className="sm:max-w-[620px]">
          <DialogHeader>
            <DialogTitle>绑定已有脚本</DialogTitle>
            <DialogDescription>
              场景「{selectedScenario?.name || "未选择"}」将使用所选脚本执行。仅列出当前项目保存的 TypeScript/JavaScript 附件。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="flex justify-end">
              <Button variant="outline" size="sm" onClick={loadScriptAttachments} disabled={loadingScripts || bindingScript}>
                <RefreshCw className={cn("mr-2 h-4 w-4", loadingScripts && "animate-spin")} />
                {scriptAttachments.length || scriptLoadIssue ? "重新加载" : "加载脚本附件"}
              </Button>
            </div>
            {loadingScripts ? (
              <div className="rounded border border-dashed p-6 text-center text-sm text-muted-foreground">正在读取当前项目的脚本附件...</div>
            ) : scriptLoadIssue ? (
              <div className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">{scriptLoadIssue}</div>
            ) : scriptAttachments.length === 0 ? (
              <div className="rounded border border-dashed p-6 text-center text-sm text-muted-foreground">
                请加载附件。若列表为空，请先通过 Android AI 生成并保存脚本。
              </div>
            ) : (
              <div className="max-h-72 space-y-2 overflow-y-auto rounded border p-3">
                {scriptAttachments.map((attachment) => (
                  <label key={attachment.attachment_id} className={cn(
                    "flex cursor-pointer items-start gap-3 rounded border p-3 text-sm",
                    selectedAttachmentId === attachment.attachment_id && "border-blue-500 bg-blue-50/70 dark:bg-blue-950/20"
                  )}>
                    <input
                      type="radio"
                      name="android-script-attachment"
                      className="mt-1"
                      checked={selectedAttachmentId === attachment.attachment_id}
                      onChange={() => setSelectedAttachmentId(attachment.attachment_id)}
                      disabled={bindingScript}
                    />
                    <span className="min-w-0">
                      <span className="block break-all font-medium">{attachment.file_name}</span>
                      <span className="mt-1 block break-all text-xs text-muted-foreground">{attachment.object_name}</span>
                    </span>
                  </label>
                ))}
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBindingOpen(false)} disabled={bindingScript}>取消</Button>
            <Button onClick={bindScript} disabled={!selectedAttachmentId || bindingScript || loadingScripts}>
              {bindingScript && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}绑定到当前场景
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={executeOpen} onOpenChange={setExecuteOpen}>
        <DialogContent className="flex max-h-[85vh] max-w-2xl flex-col">
          <DialogHeader>
            <DialogTitle>Android 父运行</DialogTitle>
            <DialogDescription>一次选择对应一条运行记录和一份汇总报告，逐场景与逐用例明细保留在报告中。</DialogDescription>
          </DialogHeader>
          {currentRun && (
            <div className="space-y-3 overflow-y-auto">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <strong>{currentRun.identifier}</strong><Badge variant="outline">{currentRun.status}</Badge>
                <span>{currentRun.passed_tests} 通过 / {currentRun.failed_tests} 失败 / {currentRun.skipped_tests} 跳过</span>
              </div>
              {pollingIssue && (
                <div className="flex flex-wrap items-center gap-2 rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
                  <span className="min-w-0 flex-1">{pollingIssue}</span>
                  <Button variant="outline" size="sm" onClick={() => setReloadToken((value) => value + 1)}>
                    <RefreshCw className="mr-2 h-3 w-3" />立即重试
                  </Button>
                </div>
              )}
              {currentRun.error_message && <p className="rounded bg-red-50 p-2 text-xs text-red-700">{currentRun.error_message}</p>}
              {(currentRun.execution_config.scenarios ?? []).map((scenario, index) => (
                <div key={`${String(scenario.scenario_id)}-${index}`} className="rounded border p-2 text-xs">
                  <strong>{String(scenario.name ?? `场景 ${index + 1}`)}</strong>
                  <span className="ml-2">{String(scenario.status ?? "-")}</span>
                  <p className="mt-1 text-muted-foreground">{String(scenario.total ?? 0)} 个用例，{String(scenario.passed ?? 0)} 通过 / {String(scenario.failed ?? 0)} 失败 / {String(scenario.skipped ?? 0)} 跳过</p>
                  {typeof scenario.error_message === "string" && scenario.error_message && <p className="mt-1 text-red-600">{scenario.error_message}</p>}
                </div>
              ))}
              <div className="flex flex-wrap justify-end gap-2 border-t pt-3">
                {!activeRunId && <Button variant="outline" size="sm" onClick={() => { setCurrentRun(null); setSelectedRunIds(new Set(selectedScenarioId ? [selectedScenarioId] : [])); }}>选择新一次执行</Button>}
                {activeRunId && <Button variant="outline" size="sm" disabled={cancelling} onClick={cancelCurrentRun}>{cancelling ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}取消本次父运行</Button>}
                {!activeRunId && <Button size="sm" asChild><a href={`/testlab/projects/${projectId}/android-tests/reports`}>去报告页查看与下载</a></Button>}
              </div>
            </div>
          )}
          {!currentRun && (
            <div className="space-y-3 overflow-y-auto">
              <Label>本次执行场景（可多选）</Label>
              <div className="max-h-64 space-y-2 overflow-y-auto rounded border p-3">
                {scenarios.map((scenario) => (
                  <label key={scenario.id} className="flex items-center gap-2 text-sm">
                    <Checkbox checked={selectedRunIds.has(scenario.id)} onCheckedChange={(checked) => {
                      const next = new Set(selectedRunIds);
                      if (checked === true) next.add(scenario.id); else next.delete(scenario.id);
                      setSelectedRunIds(next);
                    }} />
                    {scenario.name}
                    <Badge variant="outline" className="ml-auto text-xs">{scenario.script_path ? "已绑定脚本" : "无脚本将跳过"}</Badge>
                  </label>
                ))}
              </div>
              <div className="space-y-2"><Label htmlFor="android-manual-timeout">单场景超时（秒）</Label><Input id="android-manual-timeout" type="number" min={1} max={3600} value={executionTimeout} onChange={(event) => setExecutionTimeout(event.target.value)} /></div>
              <DialogFooter><Button variant="outline" onClick={() => setExecuteOpen(false)}>取消</Button><Button disabled={executing} onClick={executeSelected}>{executing && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}创建父运行并执行</Button></DialogFooter>
            </div>
          )}
        </DialogContent>
      </Dialog>
      {/* 新建场景弹层 */}
      <Dialog open={createScenarioOpen} onOpenChange={setCreateScenarioOpen}>
        <DialogContent className="sm:max-w-[560px]">
          <DialogHeader>
            <DialogTitle>新建 Android 测试场景</DialogTitle>
            <DialogDescription>
              创建后可在场景列表中选择,AI 会基于该场景生成计划、用例、脚本并执行。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label>场景名称</Label>
              <Input
                placeholder="例如:登录流程 - 正常验证码登录"
                value={scenarioForm.name}
                onChange={(e) =>
                  setScenarioForm((prev) => ({ ...prev, name: e.target.value }))
                }
              />
            </div>
            <div className="space-y-2">
              <Label>场景描述</Label>
              <Textarea
                rows={5}
                placeholder="描述前置条件、操作路径、断言目标、权限弹窗处理方式等"
                value={scenarioForm.description}
                onChange={(e) =>
                  setScenarioForm((prev) => ({ ...prev, description: e.target.value }))
                }
              />
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>优先级</Label>
                <select
                  className="h-9 w-full rounded-md border bg-background px-3 text-sm"
                  value={scenarioForm.priority}
                  onChange={(e) =>
                    setScenarioForm((prev) => ({
                      ...prev,
                      priority: e.target.value as AndroidScenario["priority"],
                    }))
                  }
                >
                  <option value="P0">P0 - 核心阻断</option>
                  <option value="P1">P1 - 重要功能</option>
                  <option value="P2">P2 - 一般场景</option>
                </select>
              </div>
              <div className="space-y-2">
                <Label>标签</Label>
                <Input
                  placeholder="login, smoke"
                  value={scenarioForm.tags}
                  onChange={(e) =>
                    setScenarioForm((prev) => ({ ...prev, tags: e.target.value }))
                  }
                />
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateScenarioOpen(false)}>
              取消
            </Button>
            <Button onClick={createScenario} disabled={!scenarioForm.name.trim()}>
              创建场景
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
