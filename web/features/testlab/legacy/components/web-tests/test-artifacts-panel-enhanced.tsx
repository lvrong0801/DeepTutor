/**
 * 增强版 Web 子功能测试成果物展示面板
 *
 * 支持默认显示、代码编辑和执行功能
 */

"use client";

import * as React from "react";
import { useState, useEffect, useCallback, useRef } from "react";
import {
  FileText,
  Code,
  ScrollText,
  Download,
  Eye,
  Edit,
  Play,
  Loader2,
  ChevronDown,
  ChevronRight,
  CheckCircle2,
  XCircle,
  RefreshCw,
  Save,
  Terminal,
  Clock,
  FileCode,
  Globe,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { toast } from "sonner";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { MonacoCodeEditor } from "@/features/testlab/legacy/components/editor/MonacoCodeEditor";
import {
  getWebTestRunDetail,
  getWebTestScript,
  listWebTests,
  runWebTest,
  updateWebTestScript,
  type WebTest,
  type WebTestRunDetail,
  webTestReportUrl,
} from "@/features/testlab/legacy/lib/api/web-tests";

interface TestArtifact {
  id: string;
  type: string;
  file_name: string;
  description: string;
  file_size: number;
  content_type: string;
  object_name: string;
  created_at: string;
}

interface EnhancedTestArtifactsPanelProps {
  subFunctionId: string;
  projectId: string;
  onRefresh?: () => void;
  onTestCasesCountChange?: (count: number, subFunctionId?: string) => void;
  executionHeadless?: boolean;
  refreshTrigger?: number;
}

// 测试用例 JSON 附件里解析出的单条用例
interface ParsedCase {
  name: string;
  description: string;
  priority: string;
  steps: any[];
  expected_result: string;
  artifact: TestArtifact;
}

const casePriorityClass = (priority: string) => {
  const v = (priority || "").toLowerCase();
  if (v === "p0" || v === "critical") return "bg-red-500 text-white";
  if (v === "p1" || v === "high") return "bg-orange-500 text-white";
  if (v === "p2" || v === "medium") return "bg-yellow-500 text-white";
  if (v === "p3" || v === "low") return "bg-green-500 text-white";
  return "bg-gray-500 text-white";
};

// 成果物类型映射
const artifactTypeConfig = {
  WEB_TEST_PLAN: {
    icon: FileText,
    label: "测试计划",
    color: "text-blue-500",
    bgColor: "bg-blue-50 dark:bg-blue-950",
    borderColor: "border-blue-200 dark:border-blue-800",
  },
  WEB_TEST_CASE: {
    icon: ScrollText,
    label: "测试用例",
    color: "text-green-500",
    bgColor: "bg-green-50 dark:bg-green-950",
    borderColor: "border-green-200 dark:border-green-800",
  },
  WEB_TEST_SCRIPT: {
    icon: Code,
    label: "测试脚本",
    color: "text-purple-500",
    bgColor: "bg-purple-50 dark:bg-purple-950",
    borderColor: "border-purple-200 dark:border-purple-800",
  },
  WEB_TEST_RESULT: {
    icon: CheckCircle2,
    label: "执行结果",
    color: "text-orange-500",
    bgColor: "bg-orange-50 dark:bg-orange-950",
    borderColor: "border-orange-200 dark:border-orange-800",
  },
  WEB_TEST_REPORT: {
    icon: FileCode,
    label: "测试报告",
    color: "text-pink-500",
    bgColor: "bg-pink-50 dark:bg-pink-950",
    borderColor: "border-pink-200 dark:border-pink-800",
  },
};

export function EnhancedTestArtifactsPanel({
  subFunctionId,
  projectId,
  onRefresh,
  onTestCasesCountChange,
  executionHeadless = true,
  refreshTrigger,
}: EnhancedTestArtifactsPanelProps) {
  const [artifacts, setArtifacts] = useState<TestArtifact[]>([]);
  const [caseItems, setCaseItems] = useState<Record<string, ParsedCase[]>>({});
  const [caseLoadError, setCaseLoadError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [expandedTypes, setExpandedTypes] = useState<Set<string>>(
    new Set([
      "WEB_TEST_PLAN",
      "WEB_TEST_CASE",
      "WEB_TEST_SCRIPT",
      "WEB_TEST_RESULT",
      "WEB_TEST_REPORT",
    ])
  );

  // 编辑状态
  const [editingArtifact, setEditingArtifact] = useState<TestArtifact | null>(
    null
  );
  const [scriptContent, setScriptContent] = useState<string>("");
  const [saving, setSaving] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [loadingScript, setLoadingScript] = useState(false);
  const [webTest, setWebTest] = useState<WebTest | null>(null);
  const [runDetail, setRunDetail] = useState<WebTestRunDetail | null>(null);
  const [runId, setRunId] = useState<string | null>(null);

  // 执行结果状态
  const [executionResult, setExecutionResult] = useState<{
    status: "success" | "error" | "running" | null;
    output: string;
    duration?: number;
  }>({ status: null, output: "" });

  // 使用 ref 存储回调，避免函数引用变化导致无限循环
  const onTestCasesCountChangeRef = useRef(onTestCasesCountChange);
  useEffect(() => {
    onTestCasesCountChangeRef.current = onTestCasesCountChange;
  }, [onTestCasesCountChange]);

  // 加载成果物列表
  const loadArtifacts = useCallback(async () => {
    try {
      setLoading(true);
      console.log(
        "[Enhanced Panel] ===== Loading artifacts for sub-function ====="
      );
      console.log("[Enhanced Panel] Sub-function ID:", subFunctionId);
      console.log("[Enhanced Panel] Project ID:", projectId);

      const apiUrl = `/api/v2/projects/${projectId}/web-functions/sub-functions/${subFunctionId}/artifacts`;
      console.log("[Enhanced Panel] Fetching from:", apiUrl);

      const response = await fetch(apiUrl);
      console.log("[Enhanced Panel] Response status:", response.status);
      console.log("[Enhanced Panel] Response OK:", response.ok);

      if (!response.ok) {
        const errorText = await response.text();
        console.error(
          "[Enhanced Panel] Failed to load artifacts. Status:",
          response.status
        );
        console.error("[Enhanced Panel] Error response:", errorText);
        toast.error(`加载测试成果物失败 (${response.status})`);
        setArtifacts([]);
        return;
      }

      const data = await response.json();
      console.log("[Enhanced Panel] Response data keys:", Object.keys(data));
      console.log("[Enhanced Panel] Full response data:", data);

      // 修复：API 返回格式为 { success: true, data: { artifacts: [...], total: N } }
      const artifacts = data.data?.artifacts || data.artifacts || [];
      console.log("[Enhanced Panel] Total artifacts found:", artifacts.length);
      console.log("[Enhanced Panel] Artifacts:", artifacts);

      if (artifacts.length > 0) {
        console.log(
          "[Enhanced Panel] Artifact types:",
          artifacts.map((a: any) => a.type)
        );
      }

      setArtifacts(artifacts);
      const suites = await listWebTests(projectId, {
        sub_function_id: subFunctionId,
        page_size: 100,
      });
      if (suites.items.length !== 1) {
        setWebTest(null);
        if (suites.items.length > 0) {
          toast.error("场景关联了多个正式测试套件，请先修复关联再执行");
        }
      } else {
        setWebTest(suites.items[0]);
      }

      // 解析每个 web_test_case 附件:逐条用例在 JSON 内容里,附件文件本身只有 1 个
      // 数组 / {test_cases:[...]} / {cases:[...]} 三种结构都兼容
      const caseArtifactList = artifacts.filter(
        (a: TestArtifact) => (a.type || "").toLowerCase() === "web_test_case"
      );
      const caseMap: Record<string, ParsedCase[]> = {};
      let nextCaseLoadError = false;
      for (const caseArtifact of caseArtifactList) {
        try {
          const contentResponse = await fetch(
            `/api/v2/attachments/${caseArtifact.id}/content`
          );
          if (!contentResponse.ok) {
            throw new Error(`附件读取失败 (HTTP ${contentResponse.status})`);
          }
          const contentData = await contentResponse.json();
          if (typeof contentData.content !== "string") {
            throw new Error("附件响应缺少文本内容");
          }
          const parsed = JSON.parse(contentData.content);
          const rawCases = Array.isArray(parsed)
            ? parsed
            : Array.isArray(parsed?.test_cases)
              ? parsed.test_cases
              : parsed?.cases;
          if (!Array.isArray(rawCases)) {
            throw new Error("测试用例 JSON 必须是用例数组或包含用例数组");
          }
          caseMap[caseArtifact.id] = rawCases.map((c: any) => ({
            name: c.name || c.title || "未命名用例",
            description: c.description || "",
            priority: c.priority || "",
            steps: Array.isArray(c.steps) ? c.steps : [],
            expected_result: c.expected_result ?? c.expectedResult ?? "",
            // type 归一为大写,与查看器头部徽标/标题分支一致
            artifact: { ...caseArtifact, type: "WEB_TEST_CASE" },
          }));
        } catch (error) {
          // 任一附件缺漏都不能把不完整的汇总当作真实总数上报。
          nextCaseLoadError = true;
          console.error(
            "[Enhanced Panel] Failed to parse test cases file:",
            error
          );
        }
      }
      setCaseLoadError(nextCaseLoadError);
      setCaseItems(nextCaseLoadError ? {} : caseMap);

      const totalCases = Object.values(caseMap).reduce(
        (sum, arr) => sum + arr.length,
        0
      );
      if (onTestCasesCountChange) {
        if (caseArtifactList.length > 0 && !nextCaseLoadError) {
          console.log("[Enhanced Panel] Verified test cases count:", totalCases);
          // 只有全部附件读取和解析成功，或确定不存在用例附件时才上报。
          onTestCasesCountChangeRef.current?.(totalCases, subFunctionId);
        } else if (nextCaseLoadError) {
          toast.error("部分测试用例读取失败，已保留上一次统计数量，请刷新重试");
        }
      }

      // 移除 onRefresh 调用以避免无限循环
      // 加载成果物不应该触发父组件的全面刷新
      // if (artifacts.length > 0 && onRefresh) {
      //   onRefresh();
      // }
    } catch (error) {
      console.error("[Enhanced Panel] Failed to load artifacts:", error);
      setArtifacts([]);
    } finally {
      setLoading(false);
    }
  }, [subFunctionId, projectId]);

  useEffect(() => {
    if (subFunctionId) {
      console.log(
        "[Enhanced Panel] Loading artifacts for sub-function:",
        subFunctionId
      );
      loadArtifacts();
    }
  }, [subFunctionId, refreshTrigger, loadArtifacts]);

  // 加载脚本内容
  const loadScriptContent = async (artifact: TestArtifact) => {
    try {
      // 立即打开弹窗并显示loading
      setEditingArtifact(artifact);
      setScriptContent(""); // 清空之前的内容
      setLoadingScript(true);

      console.log(
        "[Enhanced Panel] Loading script content for artifact:",
        artifact.id
      );

      if (artifact.type.toUpperCase() === "WEB_TEST_SCRIPT") {
        if (!webTest) {
          throw new Error("该场景尚未保存正式 WebTest 套件，无法查看或试跑");
        }
        setScriptContent(await getWebTestScript(projectId, webTest.id));
      } else {
        const response = await fetch(`/api/v2/attachments/${artifact.id}/content`);
        if (!response.ok) throw new Error(`附件读取失败 (HTTP ${response.status})`);
        const data = await response.json();
        setScriptContent(data.content || "");
      }
    } catch (error) {
      console.error("[Enhanced Panel] Failed to load script content:", error);
      toast.error("加载脚本内容失败");
      setEditingArtifact(null); // 关闭弹窗
    } finally {
      setLoadingScript(false);
    }
  };

  // 保存脚本
  const saveScript = async () => {
    if (!editingArtifact) return;

    try {
      setSaving(true);
      if (editingArtifact.type.toUpperCase() === "WEB_TEST_SCRIPT") {
        if (!webTest) {
          throw new Error("该场景尚未保存正式 WebTest 套件，无法保存脚本");
        }
        await updateWebTestScript(projectId, webTest.id, scriptContent);
      } else {
        const response = await fetch(
          `/api/v2/attachments/${editingArtifact.id}/content`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ content: scriptContent }),
          }
        );
        if (!response.ok) throw new Error(`附件保存失败 (HTTP ${response.status})`);
      }
      await loadArtifacts();
      toast.success("脚本与场景附件已同步保存");
      setEditingArtifact(null);
    } catch (error) {
      console.error("Failed to save script:", error);
      toast.error("保存脚本失败");
    } finally {
      setSaving(false);
    }
  };

  /** 执行编辑后的内容前先保存，避免 pytest 仍运行旧版本。 */
  const ensureScriptSaved = async (targetArtifact: TestArtifact): Promise<WebTest> => {
    if (!webTest) {
      throw new Error("该场景没有唯一正式 WebTest 套件，请先重新生成或联系管理员修复关联");
    }
    if (
      targetArtifact.type.toUpperCase() === "WEB_TEST_SCRIPT" &&
      editingArtifact?.id === targetArtifact.id &&
      !loadingScript
    ) {
      await updateWebTestScript(projectId, webTest.id, scriptContent);
    }
    return webTest;
  };

  const executeScript = async (artifact?: TestArtifact) => {
    const targetArtifact = artifact || editingArtifact;
    if (!targetArtifact) return;
    if (executing) return;

    try {
      setExecuting(true);
      setRunDetail(null);
      setRunId(null);
      setExecutionResult({
        status: "running",
        output: `正在${executionHeadless ? "无头" : "可见 Chrome"}执行正式 pytest 套件...\n运行结果会独立保存到测试报告。`,
      });
      const suite = await ensureScriptSaved(targetArtifact);
      const result = await runWebTest(projectId, suite.id, {
        headless: executionHeadless,
      });
      setRunId(result.run_id);
      const detail = await getWebTestRunDetail(projectId, result.run_id);
      setRunDetail(detail);
      setExecutionResult({ status: null, output: "" });
      const failed = detail.status === "completed" ? 0 : 1;
      const toastMethod = failed ? toast.error : toast.success;
      toastMethod(`运行 ${detail.identifier} 已结束：${detail.passed} 通过，${detail.failed} 失败，${detail.skipped} 跳过`);
      await loadArtifacts();
    } catch (error) {
      console.error("Failed to execute web test:", error);
      setExecutionResult({
        status: "error",
        output: `执行请求失败：${error instanceof Error ? error.message : "未知错误"}`,
      });
      toast.error("执行脚本失败");
    } finally {
      setExecuting(false);
    }
  };

  // 切换展开/折叠
  const toggleExpand = (type: string) => {
    setExpandedTypes((prev) => {
      const next = new Set(prev);
      if (next.has(type)) {
        next.delete(type);
      } else {
        next.add(type);
      }
      return next;
    });
  };

  // 按类型分组成果物，每个类型内按创建时间降序排序（最新的在前）
  // 修复：将小写类型转换为大写，以匹配 artifactTypeConfig
  const groupedArtifacts = artifacts.reduce(
    (acc, artifact) => {
      // 将小写类型转换为大写（web_test_script -> WEB_TEST_SCRIPT）
      const normalizedType = artifact.type.toUpperCase();
      if (!acc[normalizedType]) {
        acc[normalizedType] = [];
      }
      // 创建新对象，修改 type 为大写，以便后续比较
      acc[normalizedType].push({
        ...artifact,
        type: normalizedType
      });
      return acc;
    },
    {} as Record<string, TestArtifact[]>
  );

  // 对每个分组内的 artifacts 按创建时间降序排序
  Object.keys(groupedArtifacts).forEach((type) => {
    groupedArtifacts[type].sort(
      (a, b) =>
        new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
    );
  });

  // Debug: Log grouped artifacts
  console.log("[Enhanced Panel] ===== Rendering artifacts =====");
  console.log("[Enhanced Panel] Total artifacts:", artifacts.length);
  console.log("[Enhanced Panel] Grouped artifacts:", Object.keys(groupedArtifacts));
  console.log("[Enhanced Panel] Expanded types:", Array.from(expandedTypes));
  Object.entries(groupedArtifacts).forEach(([type, items]) => {
    console.log(
      `[Enhanced Panel] Type ${type}: ${items.length} items, expanded: ${expandedTypes.has(type)}`
    );
  });

  if (loading) {
    return (
      <div className="flex flex-col items-center justify-center py-12">
        <Loader2 className="h-8 w-8 animate-spin text-primary mb-3" />
        <p className="text-sm text-muted-foreground">加载测试成果物中...</p>
      </div>
    );
  }

  if (artifacts.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-16 px-4 text-center border-2 border-dashed rounded-xl bg-gradient-to-br from-blue-50/50 to-purple-50/50 dark:from-blue-950/20 dark:to-purple-950/20">
        <div className="relative">
          <div className="absolute inset-0 bg-gradient-to-r from-blue-400 to-purple-400 rounded-full blur-xl opacity-20 animate-pulse"></div>
          <FileText className="relative h-20 w-20 text-muted-foreground mb-4" />
        </div>
        <p className="text-lg font-semibold mb-2 bg-gradient-to-r from-blue-600 to-purple-600 bg-clip-text text-transparent">
          暂无测试成果物
        </p>
        <p className="text-sm text-muted-foreground max-w-md mb-4">
          该子功能尚未生成测试成果物。点击下方按钮开始生成测试计划、测试用例和测试脚本。
        </p>
        <Button
          variant="outline"
          size="sm"
          onClick={loadArtifacts}
          className="gap-2 hover:bg-gradient-to-r hover:from-blue-50 hover:to-purple-50"
        >
          <RefreshCw className="h-4 w-4" />
          刷新
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* 成果物统计卡片 - 自适应网格布局 */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 mb-4">
        {Object.entries(groupedArtifacts).map(([type, items]) => {
          const config = artifactTypeConfig[type as keyof typeof artifactTypeConfig];
          if (!config) return null;
          const Icon = config.icon;
          // 测试用例显示解析出的用例条数,其余类型显示附件文件数
          const caseCount =
            type === "WEB_TEST_CASE"
              ? items.reduce((s, it) => s + (caseItems[it.id]?.length || 0), 0)
              : 0;
          const statCount = type === "WEB_TEST_CASE"
            ? <span data-testid="verified-case-count">{caseLoadError ? "—" : caseCount}</span>
            : items.length;
          return (
            <div
              key={`stat-${type}`}
              className={cn(
                "rounded-lg p-3 border-2 cursor-pointer transition-all hover:shadow-md",
                config.borderColor,
                config.bgColor,
                expandedTypes.has(type) && "ring-2 ring-offset-2 ring-primary/50"
              )}
              onClick={() => toggleExpand(type)}
            >
              <div className="flex items-center gap-2 mb-1">
                <Icon className={cn("h-4 w-4", config.color)} />
                <span className="text-xs font-medium text-muted-foreground truncate">
                  {config.label}
                </span>
              </div>
              <div className="text-2xl font-bold">{statCount}</div>
            </div>
          );
        })}
      </div>

      {/* 成果物列表 */}
      {Object.entries(groupedArtifacts).map(([type, items]) => {
        const config = artifactTypeConfig[type as keyof typeof artifactTypeConfig];
        if (!config) return null;

        const Icon = config.icon;
        const isExpanded = expandedTypes.has(type);
        // 测试用例类型按解析出的逐条用例展示,其余类型按附件文件展示
        const caseList =
          type === "WEB_TEST_CASE"
            ? items.flatMap((it) => caseItems[it.id] || [])
            : [];

        return (
          <div
            key={type}
            className={cn(
              "rounded-xl border-2 bg-card shadow-sm overflow-hidden transition-all",
              config.borderColor,
              isExpanded && "shadow-lg"
            )}
          >
            {/* 标题栏 */}
            <button
              onClick={() => toggleExpand(type)}
              className={cn(
                "w-full px-4 py-3 transition-all flex items-center justify-between",
                "hover:bg-gradient-to-r",
                type === "WEB_TEST_PLAN" && "hover:from-blue-50/50 hover:to-blue-100/50",
                type === "WEB_TEST_CASE" && "hover:from-green-50/50 hover:to-green-100/50",
                type === "WEB_TEST_SCRIPT" && "hover:from-purple-50/50 hover:to-purple-100/50"
              )}
            >
              <div className="flex items-center gap-3">
                <div className={cn("p-2 rounded-lg", config.bgColor)}>
                  <Icon className={cn("h-5 w-5", config.color)} />
                </div>
                <div className="text-left">
                  <span className="font-semibold text-sm block">
                    {config.label}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {type === "WEB_TEST_CASE" && caseLoadError
                      ? "用例读取失败，统计已保留"
                      : type === "WEB_TEST_CASE"
                        ? `${caseList.length} 条用例`
                        : `${items.length} 个附件`}
                  </span>
                </div>
              </div>
              {isExpanded ? (
                <ChevronDown className="h-5 w-5 text-muted-foreground transition-transform" />
              ) : (
                <ChevronRight className="h-5 w-5 text-muted-foreground transition-transform" />
              )}
            </button>

            {/* 内容区域 */}
            {isExpanded && (
              <div className="border-t border-border/50 p-3 space-y-2 bg-gradient-to-br from-background to-muted/20">
                {type === "WEB_TEST_CASE" && caseList.length > 0
                  ? caseList.map((c, idx) => (
                  <div
                    key={`${c.artifact.id}-case-${idx}`}
                    className={cn(
                      "group rounded-lg border bg-background p-4 hover:shadow-lg transition-all cursor-pointer",
                      "hover:border-primary/50"
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 mb-2">
                          <p className="text-sm font-semibold truncate group-hover:text-primary transition-colors">
                            {c.name}
                          </p>
                          {c.priority && (
                            <Badge className={cn("text-xs shrink-0", casePriorityClass(c.priority))}>
                              {c.priority}
                            </Badge>
                          )}
                        </div>
                        {c.description && (
                          <p className="text-xs text-muted-foreground line-clamp-2 mb-2">
                            {c.description}
                          </p>
                        )}
                        <div className="flex items-center gap-3 text-xs text-muted-foreground">
                          {c.steps.length > 0 && <span>{c.steps.length} 个步骤</span>}
                          <span className="flex items-center gap-1">
                            <Clock className="h-3 w-3" />
                            {new Date(c.artifact.created_at).toLocaleString("zh-CN")}
                          </span>
                        </div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 px-3 gap-2 hover:bg-green-50 hover:text-green-600"
                          onClick={() => loadScriptContent(c.artifact)}
                          title="查看用例详情"
                        >
                          <Eye className="h-4 w-4" />
                          <span className="text-xs">查看</span>
                        </Button>
                      </div>
                    </div>
                  </div>
                ))
                  : items.map((artifact) => (
                  <div
                    key={artifact.id}
                    className={cn(
                      "group rounded-lg border bg-background p-4 hover:shadow-lg transition-all cursor-pointer",
                      "hover:border-primary/50"
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2 mb-2">
                          <p className="text-sm font-semibold truncate group-hover:text-primary transition-colors">
                            {artifact.file_name}
                          </p>
                          <Badge variant="outline" className="text-xs shrink-0">
                            {(artifact.file_size / 1024).toFixed(1)} KB
                          </Badge>
                        </div>
                        <p className="text-xs text-muted-foreground line-clamp-2 mb-2">
                          {artifact.description}
                        </p>
                        <div className="flex items-center gap-2 text-xs text-muted-foreground">
                          <Clock className="h-3 w-3" />
                          <span>
                            {new Date(artifact.created_at).toLocaleString("zh-CN")}
                          </span>
                        </div>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        {artifact.type === "WEB_TEST_SCRIPT" ? (
                          <>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-blue-50 hover:text-blue-600"
                              onClick={() => loadScriptContent(artifact)}
                              title="编辑脚本"
                            >
                              <Edit className="h-4 w-4" />
                              <span className="text-xs">编辑</span>
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-green-50 hover:text-green-600"
                              onClick={() => executeScript(artifact)}
                              title={webTest ? `${executionHeadless ? "无头" : "可见 Chrome"}执行正式套件` : "缺少唯一正式 WebTest 套件"}
                              disabled={!webTest || executing}
                            >
                              {executing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
                              <span className="text-xs">{executing ? "执行中" : "执行"}</span>
                            </Button>
                          </>
                        ) : artifact.type === "WEB_TEST_RESULT" ? (
                          <>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-orange-50 hover:text-orange-600"
                              onClick={() => loadScriptContent(artifact)}
                              title="查看详情"
                            >
                              <Eye className="h-4 w-4" />
                              <span className="text-xs">查看</span>
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-slate-50 hover:text-slate-600"
                              onClick={() => {
                                // TODO: 实现下载功能
                                toast.info("下载功能开发中...");
                              }}
                              title="下载报告"
                            >
                              <Download className="h-4 w-4" />
                            </Button>
                          </>
                        ) : artifact.type === "WEB_TEST_REPORT" ? (
                          <>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-pink-50 hover:text-pink-600"
                              onClick={async () => {
                                try {
                                  // 获取报告查看器 URL
                                  const response = await fetch(
                                    `/api/v2/attachments/${artifact.id}/report-viewer`
                                  );
                                  if (!response.ok) {
                                    toast.error("无法打开测试报告");
                                    return;
                                  }
                                  const data = await response.json();
                                  // 在新窗口中打开报告
                                  window.open(data.index_url, "_blank");
                                } catch (error) {
                                  console.error("打开报告失败:", error);
                                  toast.error("打开报告失败");
                                }
                              }}
                              title="查看报告"
                            >
                              <Eye className="h-4 w-4" />
                              <span className="text-xs">查看</span>
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-slate-50 hover:text-slate-600"
                              onClick={() => {
                                // 下载 ZIP 文件
                                window.open(
                                  `/api/v2/attachments/${artifact.id}/download`,
                                  "_blank"
                                );
                              }}
                              title="下载 ZIP"
                            >
                              <Download className="h-4 w-4" />
                            </Button>
                          </>
                        ) : (
                          <>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-purple-50 hover:text-purple-600"
                              onClick={() => loadScriptContent(artifact)}
                              title="查看内容"
                            >
                              <Eye className="h-4 w-4" />
                              <span className="text-xs">查看</span>
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-9 px-3 gap-2 hover:bg-slate-50 hover:text-slate-600"
                              onClick={() => {
                                // TODO: 实现下载功能
                                toast.info("下载功能开发中...");
                              }}
                              title="下载文件"
                            >
                              <Download className="h-4 w-4" />
                            </Button>
                          </>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}

      {runDetail && (
        <section
          data-testid="web-test-run-result"
          className="rounded-xl border bg-card p-4 space-y-3"
          aria-live="polite"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {runDetail.status === "completed" ? (
                <CheckCircle2 className="h-5 w-5 text-green-600" />
              ) : (
                <XCircle className="h-5 w-5 text-red-600" />
              )}
              <strong>真实运行记录 {runDetail.identifier}</strong>
              <Badge variant="outline">{runDetail.status}</Badge>
            </div>
            <div className="flex gap-2">
              {runDetail.has_report && runId ? (
                <Button size="sm" variant="outline" asChild>
                  <a href={webTestReportUrl(projectId, runId, "allure")} target="_blank" rel="noreferrer">
                    查看 Allure 报告
                  </a>
                </Button>
              ) : (
                <Button size="sm" variant="outline" disabled>查看 Allure 报告</Button>
              )}
              {runDetail.has_junit && runId ? (
                <Button size="sm" variant="outline" asChild>
                  <a href={webTestReportUrl(projectId, runId, "junit")} target="_blank" rel="noreferrer">
                    下载 JUnit
                  </a>
                </Button>
              ) : (
                <Button size="sm" variant="outline" disabled>下载 JUnit</Button>
              )}
            </div>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 text-center text-sm">
            <div className="rounded-md bg-muted/40 p-2">总数<strong className="block text-lg">{runDetail.total}</strong></div>
            <div className="rounded-md bg-green-50 dark:bg-green-950/30 p-2">通过<strong className="block text-lg text-green-600">{runDetail.passed}</strong></div>
            <div className="rounded-md bg-red-50 dark:bg-red-950/30 p-2">失败<strong className="block text-lg text-red-600">{runDetail.failed}</strong></div>
            <div className="rounded-md bg-muted/40 p-2">跳过<strong className="block text-lg">{runDetail.skipped}</strong></div>
            <div className="rounded-md bg-muted/40 p-2">耗时<strong className="block text-lg">{((runDetail.duration_ms || 0) / 1000).toFixed(2)}s</strong></div>
          </div>
          {runDetail.error_message && (
            <pre className="max-h-60 overflow-auto whitespace-pre-wrap rounded bg-red-50 dark:bg-red-950/20 p-3 text-xs text-red-800 dark:text-red-200">
              {runDetail.error_message}
            </pre>
          )}
          {(runDetail.execution_config.cases?.length || 0) > 0 && (
            <div className="space-y-2" aria-label="逐用例运行结果">
              {runDetail.execution_config.cases?.map((item, index) => (
                <details key={`${item.classname || "case"}-${item.name || index}-${index}`} className="rounded border p-2 text-xs">
                  <summary className="cursor-pointer font-medium">
                    {item.status === "passed" ? "✓" : item.status === "skipped" ? "○" : "✗"} {item.name || `用例 ${index + 1}`} · {item.status || "unknown"} · {((item.duration_ms || 0) / 1000).toFixed(2)}s
                  </summary>
                  {(item.message || item.trace) && (
                    <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap text-muted-foreground">{item.message || item.trace}</pre>
                  )}
                </details>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 代码编辑器弹窗 */}
      {editingArtifact && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
          <div className="bg-background rounded-xl shadow-2xl w-full max-w-7xl h-[90vh] flex flex-col border-2 border-border">
            {/* 头部 */}
            <div
              className={cn(
                "flex items-center justify-between px-6 py-4 border-b shrink-0",
                editingArtifact.type === "WEB_TEST_SCRIPT" &&
                  "bg-gradient-to-r from-blue-50/50 to-purple-50/50 dark:from-blue-950/20 dark:to-purple-950/20",
                editingArtifact.type === "WEB_TEST_RESULT" &&
                  "bg-gradient-to-r from-orange-50/50 to-amber-50/50 dark:from-orange-950/20 dark:to-amber-950/20",
                editingArtifact.type === "WEB_TEST_REPORT" &&
                  "bg-gradient-to-r from-pink-50/50 to-rose-50/50 dark:from-pink-950/20 dark:to-rose-950/20",
                (editingArtifact.type === "WEB_TEST_PLAN" ||
                  editingArtifact.type === "WEB_TEST_CASE") &&
                  "bg-gradient-to-r from-green-50/50 to-emerald-50/50 dark:from-green-950/20 dark:to-emerald-950/20"
              )}
            >
              <div className="flex items-center gap-3">
                <div
                  className={cn(
                    "p-2 rounded-lg",
                    editingArtifact.type === "WEB_TEST_SCRIPT" &&
                      "bg-purple-100 dark:bg-purple-900",
                    editingArtifact.type === "WEB_TEST_RESULT" &&
                      "bg-orange-100 dark:bg-orange-900",
                    editingArtifact.type === "WEB_TEST_REPORT" &&
                      "bg-pink-100 dark:bg-pink-900",
                    (editingArtifact.type === "WEB_TEST_PLAN" ||
                      editingArtifact.type === "WEB_TEST_CASE") &&
                      "bg-green-100 dark:bg-green-900"
                  )}
                >
                  {editingArtifact.type === "WEB_TEST_SCRIPT" && (
                    <Code className="h-5 w-5 text-purple-600 dark:text-purple-400" />
                  )}
                  {editingArtifact.type === "WEB_TEST_RESULT" && (
                    <CheckCircle2 className="h-5 w-5 text-orange-600 dark:text-orange-400" />
                  )}
                  {editingArtifact.type === "WEB_TEST_REPORT" && (
                    <FileCode className="h-5 w-5 text-pink-600 dark:text-pink-400" />
                  )}
                  {editingArtifact.type === "WEB_TEST_PLAN" && (
                    <FileText className="h-5 w-5 text-blue-600 dark:text-blue-400" />
                  )}
                  {editingArtifact.type === "WEB_TEST_CASE" && (
                    <ScrollText className="h-5 w-5 text-green-600 dark:text-green-400" />
                  )}
                </div>
                <div>
                  <h3 className="text-lg font-bold">
                    {editingArtifact.type === "WEB_TEST_SCRIPT" && "编辑测试脚本"}
                    {editingArtifact.type === "WEB_TEST_RESULT" && "查看执行结果"}
                    {editingArtifact.type === "WEB_TEST_REPORT" && "查看测试报告"}
                    {editingArtifact.type === "WEB_TEST_PLAN" && "查看测试计划"}
                    {editingArtifact.type === "WEB_TEST_CASE" && "查看测试用例"}
                  </h3>
                  <div className="text-sm text-muted-foreground flex items-center gap-2">
                    <span>{editingArtifact.file_name}</span>
                    <Badge variant="outline" className="text-xs">
                      {(editingArtifact.file_size / 1024).toFixed(1)} KB
                    </Badge>
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    loadScriptContent(editingArtifact);
                    setExecutionResult({ status: null, output: "" });
                    toast.success("已重置为原始内容");
                  }}
                  disabled={loadingScript || executing}
                  className="gap-2"
                >
                  <RefreshCw className="h-4 w-4" />
                  重置
                </Button>
                {editingArtifact.type === "WEB_TEST_SCRIPT" && (
                  <>
                    <Button
                      variant="default"
                      size="sm"
                      onClick={saveScript}
                      disabled={saving || loadingScript || executing}
                      className="gap-2"
                    >
                      {saving ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Save className="h-4 w-4" />
                      )}
                      保存
                    </Button>
                    <Button
                      variant="default"
                      size="sm"
                      onClick={() => executeScript()}
                      disabled={!webTest || saving || loadingScript || executing}
                      className="gap-2 bg-gradient-to-r from-green-600 to-emerald-600 hover:from-green-700 hover:to-emerald-700"
                    >
                      {executing ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Play className="h-4 w-4" />
                      )}
                      执行测试
                    </Button>
                  </>
                )}
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => {
                    setEditingArtifact(null);
                    setExecutionResult({ status: null, output: "" });
                  }}
                  disabled={loadingScript || executing}
                  className="hover:bg-red-50 hover:text-red-600"
                >
                  <XCircle className="h-5 w-5" />
                </Button>
              </div>
            </div>

            {/* 主内容区域 - 分为编辑器和执行结果 */}
            <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
              {/* 编辑器区域 */}
              <div
                className={cn(
                  "flex-1 min-h-0 overflow-hidden bg-background relative border-r",
                  executionResult.status && "lg:w-1/2"
                )}
              >
                {loadingScript || scriptContent === "" ? (
                  <div className="absolute inset-0 z-10 flex items-center justify-center bg-background">
                    <div className="flex flex-col items-center gap-3">
                      <Loader2 className="h-8 w-8 animate-spin text-primary" />
                      <p className="text-sm text-muted-foreground">
                        {loadingScript ? "加载脚本内容中..." : "准备编辑器..."}
                      </p>
                    </div>
                  </div>
                ) : (
                  <div className="h-full w-full">
                    <MonacoCodeEditor
                      key={`editor-${editingArtifact.id}`}
                      value={scriptContent}
                      onChange={setScriptContent}
                      language={
                        editingArtifact.file_name.endsWith(".json")
                          ? "json"
                          : editingArtifact.file_name.endsWith(".py")
                            ? "python"
                            : "typescript"
                      }
                      readOnly={loadingScript || editingArtifact.type !== "WEB_TEST_SCRIPT"}
                      height="100%"
                      minimap={true}
                      fontSize={14}
                      onSave={saveScript}
                    />
                  </div>
                )}
              </div>

              {/* 执行结果区域 */}
              {executionResult.status && (
                <div
                  className={cn(
                    "flex-1 min-h-0 flex flex-col bg-slate-50 dark:bg-slate-950",
                    "lg:w-1/2"
                  )}
                >
                  {/* 结果头部 */}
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
                      {executionResult.duration && (
                        <Badge variant="outline" className="text-xs">
                          {executionResult.duration.toFixed(2)}s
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

                  {/* 结果内容 */}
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
                  <FileCode className="h-3 w-3" />
                  <span>
                    {editingArtifact.file_name.endsWith(".json")
                      ? "JSON"
                      : editingArtifact.file_name.endsWith(".py")
                        ? "Python"
                        : "TypeScript"}
                  </span>
                </div>
                <div className="flex items-center gap-1">
                  <Clock className="h-3 w-3" />
                  <span>
                    创建于{" "}
                    {new Date(editingArtifact.created_at).toLocaleString("zh-CN")}
                  </span>
                </div>
              </div>
              <div className="text-xs text-muted-foreground">
                {editingArtifact.type === "WEB_TEST_SCRIPT" ? (
                  <span>按 Ctrl+S 保存 • 点击"执行测试"运行脚本</span>
                ) : (
                  <span>只读模式</span>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
