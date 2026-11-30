"use client";

import * as React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { toast } from "sonner";
import {
  ArrowRight,
  CheckCircle2,
  Circle,
  ClipboardList,
  Globe,
  History,
  Loader2,
  MessageSquare,
  Paperclip,
  Play,
  RotateCcw,
  Square,
  X,
} from "lucide-react";
import type { Assistant } from "@langchain/langgraph-sdk";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/features/testlab/legacy/components/ui/popover";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { DesignChat } from "@/features/testlab/legacy/components/langgraph/DesignChat";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import {
  CASE_TYPES,
  CASE_TYPE_LABELS,
  PRIORITIES,
  TASK_KIND_LABELS,
  TASK_STATUS_LABELS,
  testcaseGenApi,
  streamTaskEvents,
  parseSourceFile,
  parseSourceUrl,
  SOURCE_FILE_ACCEPT,
  type GenTask,
  type ParsedWebPage,
  type SourceItem,
} from "@/features/testlab/legacy/lib/api/testcase-gen";

interface ScenarioItem {
  name: string;
  module?: string | null;
  flow_kind?: string;
  actors?: string[];
}

interface PointItem {
  id?: string;
  scenario?: string;
  title: string;
  module?: string | null;
  test_category?: string;
  priority_suggested?: string;
  design_methods?: string[];
  source_quotes?: { source: string; quote: string }[];
}

interface CaseItem {
  title: string;
  module?: string | null;
  priority?: string;
  design_methods?: string[];
}

function SourceFileUpload({
  projectId,
  disabled,
  onParsed,
}: {
  projectId: string;
  disabled: boolean;
  onParsed: (text: string) => void;
}) {
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [note, setNote] = React.useState<{ ok: boolean; text: string } | null>(null);

  const handleFile = async (file: File) => {
    setBusy(true);
    setNote(null);
    try {
      const result = await parseSourceFile(projectId, file);
      onParsed(result.text);
      setNote({
        ok: true,
        text: `已导入 ${result.filename}(${result.chars} 字${result.truncated ? ",超长已截断" : ""})`,
      });
    } catch (error) {
      setNote({ ok: false, text: (error as Error).message });
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
      <input
        ref={inputRef}
        type="file"
        accept={SOURCE_FILE_ACCEPT}
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void handleFile(file);
        }}
      />
      <button
        type="button"
        disabled={disabled || busy}
        onClick={() => inputRef.current?.click()}
        className="inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
      >
        {busy ? (
          <Loader2 className="h-3 w-3 animate-spin" />
        ) : (
          <Paperclip className="h-3 w-3" />
        )}
        {busy ? "解析中…" : "上传文档"}
      </button>
      <span className="text-xs text-muted-foreground/70">
        支持 Word / PDF / Excel / 图片等
      </span>
      {note && (
        <span className={cn("text-xs", note.ok ? "text-emerald-600" : "text-destructive")}>
          {note.text}
        </span>
      )}
    </div>
  );
}

function WebPageSourceInput({
  projectId,
  disabled,
  onParsed,
}: {
  projectId: string;
  disabled: boolean;
  onParsed: (page: ParsedWebPage) => void;
}) {
  const [url, setUrl] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [notes, setNotes] = React.useState<{ ok: boolean; text: string }[]>([]);
  const [progress, setProgress] = React.useState<{ done: number; total: number } | null>(null);

  const urlCount = React.useMemo(
    () => url.split(/\r?\n/).map((s) => s.trim()).filter(Boolean).length,
    [url]
  );

  const handleFetch = async () => {
    const urls = url.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (urls.length === 0 || busy) return;
    setBusy(true);
    setNotes([]);
    setProgress({ done: 0, total: urls.length });
    const seen = new Set<string>();
    const results: { ok: boolean; text: string }[] = [];
    for (const u of urls) {
      if (seen.has(u)) {
        results.push({ ok: false, text: `跳过重复:${u}` });
        setNotes([...results]);
        continue;
      }
      seen.add(u);
      try {
        const page = await parseSourceUrl(projectId, u);
        onParsed(page);
        results.push({
          ok: true,
          text: `已抓取「${page.title}」(${page.chars} 字${page.truncated ? ",超长已截断" : ""})`,
        });
      } catch (error) {
        results.push({ ok: false, text: `${u}:${(error as Error).message}` });
      }
      setNotes([...results]);
      setProgress((p) => (p ? { ...p, done: p.done + 1 } : p));
    }
    setUrl("");
    setProgress(null);
    setBusy(false);
  };

  return (
    <div className="mt-1.5 space-y-1">
      <div className="flex gap-1.5">
        <Textarea
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          disabled={disabled || busy}
          placeholder={"https://…\nhttps://…(每行一个,可一次粘贴多个公开页面)"}
          className="min-h-[52px] text-xs"
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void handleFetch();
            }
          }}
        />
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={disabled || busy || urlCount === 0}
          onClick={() => void handleFetch()}
          className="h-8 shrink-0 self-end text-xs"
        >
          {busy ? (
            <Loader2 className="mr-1 h-3 w-3 animate-spin" />
          ) : (
            <Globe className="mr-1 h-3 w-3" />
          )}
          {busy
            ? progress && progress.total > 1
              ? `抓取中 ${progress.done}/${progress.total}…`
              : "抓取中…"
            : urlCount > 1
              ? `抓取 ${urlCount} 个网页`
              : "抓取网页"}
        </Button>
      </div>
      {notes.map((n, i) => (
        <p key={i} className={cn("text-xs", n.ok ? "text-emerald-600" : "text-destructive")}>
          {n.text}
        </p>
      ))}
    </div>
  );
}

const STAGES_REVIEW = ["调研", "场景建模", "提取测试点"];
const STAGES_DIRECT = [...STAGES_REVIEW, "生成用例"];
const TASKS_PAGE = 50;

export default function TestDesignPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const { openChat } = useAIChatPanel();

  const buildAssistant = React.useCallback((): Assistant => ({
    assistant_id: "testcase_generator_agent",
    graph_id: "testcase_generator_agent",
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
    name: "测试用例 AI 助手",
    context: {},
  }), [projectId]);

  // 表单状态
  const [mode, setMode] = React.useState<"review" | "direct">("review");
  const [objective, setObjective] = React.useState("");
  const [requirementText, setRequirementText] = React.useState("");
  const [openapiText, setOpenapiText] = React.useState("");
  const [existingCasesText, setExistingCasesText] = React.useState("");
  const [webPages, setWebPages] = React.useState<ParsedWebPage[]>([]);
  const [kbEnabled, setKbEnabled] = React.useState(true);
  const [chatNotes, setChatNotes] = React.useState("");
  const [caseTypes, setCaseTypes] = React.useState<string[]>(["functional"]);
  const [priority, setPriority] = React.useState("");

  // 运行态
  const [phase, setPhase] = React.useState<"idle" | "running" | "done" | "error">("idle");
  const [activeStage, setActiveStage] = React.useState("");
  const [doneStages, setDoneStages] = React.useState<Set<string>>(new Set());
  const [notices, setNotices] = React.useState<string[]>([]);
  const [scenarios, setScenarios] = React.useState<ScenarioItem[]>([]);
  const [points, setPoints] = React.useState<PointItem[]>([]);
  const [cases, setCases] = React.useState<CaseItem[]>([]);
  const [batchId, setBatchId] = React.useState("");
  const [errorText, setErrorText] = React.useState("");
  const [taskId, setTaskId] = React.useState("");

  // 任务中心
  const [recentTasks, setRecentTasks] = React.useState<GenTask[]>([]);
  const [tasksTotal, setTasksTotal] = React.useState(0);
  const [tasksLoading, setTasksLoading] = React.useState(false);
  const [tasksOpen, setTasksOpen] = React.useState(false);

  const stopRef = React.useRef<(() => void) | null>(null);
  const bottomRef = React.useRef<HTMLDivElement | null>(null);

  const stages = mode === "review" ? STAGES_REVIEW : STAGES_DIRECT;
  const canSubmit =
    phase !== "running" &&
    objective.trim().length > 0 &&
    (requirementText.trim() ||
      openapiText.trim() ||
      existingCasesText.trim() ||
      true);

  const resetRun = React.useCallback(() => {
    stopRef.current?.();
    stopRef.current = null;
    setPhase("idle");
    setActiveStage("");
    setDoneStages(new Set());
    setNotices([]);
    setScenarios([]);
    setPoints([]);
    setCases([]);
    setBatchId("");
    setErrorText("");
    setTaskId("");
  }, []);

  const buildSources = React.useCallback((): SourceItem[] => {
    const sources: SourceItem[] = [];
    if (requirementText.trim())
      sources.push({ kind: "requirement_text", payload: requirementText.trim() });
    if (openapiText.trim())
      sources.push({ kind: "openapi", payload: openapiText.trim() });
    if (existingCasesText.trim())
      sources.push({ kind: "existing_cases", payload: existingCasesText.trim() });
    webPages.forEach((page) =>
      sources.push({
        kind: "web_page",
        payload: { name: page.title || page.url, text: page.text },
      })
    );
    if (chatNotes.trim())
      sources.push({
        kind: "chat_notes",
        payload:
          "以下为用户与 AI 助手围绕本次测试目标的多轮对话补充(澄清与偏好),提取测试点时必须一并考虑:\n" +
          chatNotes,
      });
    if (kbEnabled) sources.push({ kind: "knowledge_base", payload: "rag" });
    return sources;
  }, [requirementText, openapiText, existingCasesText, webPages, chatNotes, kbEnabled]);

  const handleTranscript = React.useCallback((text: string) => {
    setChatNotes((prev) => (prev === text ? prev : text));
  }, []);

  const attachTask = React.useCallback(
    (id: string) => {
      setTaskId(id);
      setPhase("running");
      stopRef.current?.();
      stopRef.current = streamTaskEvents(projectId, id, {
        onEvent: (ev) => {
          switch (ev.type) {
            case "stage_start":
              setActiveStage(String(ev.stage || ""));
              break;
            case "stage_end": {
              const stage = String(ev.stage || "");
              setDoneStages((prev) => new Set(prev).add(stage));
              setActiveStage((cur) => (cur === stage ? "" : cur));
              break;
            }
            case "progress":
              if (ev.content)
                setNotices((prev) => [...prev.slice(-19), String(ev.content)]);
              break;
            case "scenario_map":
              setScenarios((ev.scenarios as ScenarioItem[]) || []);
              break;
            case "test_point":
              if (ev.point) setPoints((prev) => [...prev, ev.point as PointItem]);
              break;
            case "case":
              if (ev.case) setCases((prev) => [...prev, ev.case as CaseItem]);
              break;
            case "analysis_summary":
              if (ev.analysis_batch_id) setBatchId(String(ev.analysis_batch_id));
              break;
            case "batch_summary":
              if (ev.analysis_batch_id) setBatchId(String(ev.analysis_batch_id));
              break;
            case "cancelled":
              setPhase("done");
              setNotices((prev) => [...prev.slice(-19), "任务已取消"]);
              break;
            case "complete":
              setPhase("done");
              break;
            case "error":
              setPhase("error");
              setErrorText(String(ev.content || "执行失败"));
              break;
          }
          bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
        },
        onError: (err) => {
          setPhase("error");
          setErrorText(err.message);
        },
        onDone: () => {
          // 终态后再对齐一次任务状态(重连/回放场景下兜底)
          void testcaseGenApi
            .getTask(projectId, id)
            .then((t) => {
              if (t.status === "done") setPhase("done");
              else if (t.status === "error") {
                setPhase("error");
                setErrorText((cur) => cur || t.error || "执行失败");
              } else if (t.status === "cancelled") setPhase("done");
            })
            .catch(() => undefined);
        },
      });
    },
    [projectId]
  );

  const handleSubmit = React.useCallback(async () => {
    resetRun();
    try {
      const task = await testcaseGenApi.createTask(projectId, {
        kind: "analyze",
        objective: objective.trim(),
        mode,
        sources: buildSources(),
        count: 0,
        case_types: caseTypes,
        priority,
      });
      attachTask(task.id);
    } catch (error) {
      toast.error((error as Error).message || "任务创建失败");
    }
  }, [projectId, objective, mode, buildSources, caseTypes, priority, resetRun, attachTask]);

  const handleCancel = React.useCallback(async () => {
    if (!taskId) return;
    try {
      await testcaseGenApi.cancelTask(projectId, taskId);
    } catch (error) {
      toast.error((error as Error).message);
    }
  }, [projectId, taskId]);

  const loadTasks = React.useCallback(
    async (offset: number, append: boolean): Promise<GenTask[]> => {
      setTasksLoading(true);
      try {
        const { tasks, total } = await testcaseGenApi.listTasks(
          projectId,
          TASKS_PAGE,
          offset
        );
        setRecentTasks((prev) => (append ? [...prev, ...tasks] : tasks));
        setTasksTotal(total);
        return tasks;
      } catch {
        return [];
      } finally {
        setTasksLoading(false);
      }
    },
    [projectId]
  );

  // AI 助手流完成时的软刷新回调:重置分页重新拉首页任务。
  // loadTasks 带签名 (offset, append),回调固定从头开始刷即可。
  // 2026-11-12 接入 onTestCreated:openChat 第 4 参不再是 undefined。
  const loadTasksRef = React.useRef(loadTasks);
  React.useEffect(() => {
    loadTasksRef.current = loadTasks;
  }, [loadTasks]);
  const handleAITestCreated = React.useCallback(() => {
    loadTasksRef.current(0, false);
  }, []);

  const resumeTask = React.useCallback(
    (id: string) => {
      resetRun();
      attachTask(id);
      setTasksOpen(false);
    },
    [resetRun, attachTask]
  );

  React.useEffect(() => {
    // 进入页面:加载历史任务;若有进行中任务,自动恢复其实时进度
    void loadTasks(0, false).then((tasks) => {
      const running = tasks.find(
        (t) => t.status === "running" || t.status === "pending"
      );
      if (running) attachTask(running.id);
    });
    return () => stopRef.current?.();
  }, [loadTasks, attachTask]);

  return (
    <>
      <div className="testlab-split-workspace">
        {/* 左侧:表单 */}
        <div data-testlab-pane className="testlab-form-pane">
          <div>
            <h1 className="text-lg font-semibold">用例设计</h1>
            <p className="mt-1 text-sm text-muted-foreground">
              描述测试目标,AI 调研素材并生成结构化测试用例。
            </p>
          </div>

          {/* 生成方式 */}
          <section>
            <p className="mb-2 text-sm font-medium">生成方式</p>
            <div className="grid gap-2">
              <button
                type="button"
                disabled={phase === "running"}
                onClick={() => setMode("review")}
                className={cn(
                  "rounded-lg border p-3 text-left transition-colors",
                  mode === "review"
                    ? "border-primary bg-primary/5"
                    : "hover:bg-muted/50"
                )}
              >
                <p className="text-sm font-medium">先提取测试点供我评审</p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  推荐:测试点带原文引用、可编辑,质量更高、可追溯。
                </p>
              </button>
              <button
                type="button"
                disabled={phase === "running"}
                onClick={() => setMode("direct")}
                className={cn(
                  "rounded-lg border p-3 text-left transition-colors",
                  mode === "direct"
                    ? "border-primary bg-primary/5"
                    : "hover:bg-muted/50"
                )}
              >
                <p className="text-sm font-medium">直接生成用例</p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  一键到底,测试点自动通过(仍会留存溯源链)。
                </p>
              </button>
            </div>
          </section>

          {/* 测试目标 */}
          <section>
            <p className="mb-2 text-sm font-medium">测试目标</p>
            <Textarea
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              disabled={phase === "running"}
              placeholder="例:为token工厂登录场景设计测试用例"
              className="min-h-20"
            />
          </section>

          {/* 生成来源 */}
          <section className="space-y-3">
            <div>
              <p className="text-sm font-medium">生成来源</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                可叠加使用:素材越充分,用例越贴合实际。
              </p>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">
                需求文档
              </label>
              <Textarea
                value={requirementText}
                onChange={(e) => setRequirementText(e.target.value)}
                disabled={phase === "running"}
                placeholder="粘贴需求文档片段(功能说明、验收标准、用户故事)…"
                className="min-h-20"
              />
              <SourceFileUpload
                projectId={projectId}
                disabled={phase === "running"}
                onParsed={(text) =>
                  setRequirementText((prev) =>
                    prev.trim() ? `${prev.trimEnd()}\n\n${text}` : text
                  )
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">
                接口文档 (OpenAPI)
              </label>
              <Textarea
                value={openapiText}
                onChange={(e) => setOpenapiText(e.target.value)}
                disabled={phase === "running"}
                placeholder="粘贴 OpenAPI / Swagger 文档(JSON 或 YAML)…"
                className="min-h-16"
              />
              <SourceFileUpload
                projectId={projectId}
                disabled={phase === "running"}
                onParsed={(text) =>
                  setOpenapiText((prev) =>
                    prev.trim() ? `${prev.trimEnd()}\n\n${text}` : text
                  )
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">
                已有用例
              </label>
              <Textarea
                value={existingCasesText}
                onChange={(e) => setExistingCasesText(e.target.value)}
                disabled={phase === "running"}
                placeholder="粘贴团队已有用例,新用例将沿用相同格式与粒度…"
                className="min-h-16"
              />
              <SourceFileUpload
                projectId={projectId}
                disabled={phase === "running"}
                onParsed={(text) =>
                  setExistingCasesText((prev) =>
                    prev.trim() ? `${prev.trimEnd()}\n\n${text}` : text
                  )
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted-foreground">
                前端网页
              </label>
              <WebPageSourceInput
                projectId={projectId}
                disabled={phase === "running"}
                onParsed={(page) =>
                  setWebPages((prev) =>
                    prev.some((p) => p.url === page.url) ? prev : [...prev, page]
                  )
                }
              />
              {webPages.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {webPages.map((page) => (
                    <span
                      key={page.url}
                      className="inline-flex items-center gap-1 rounded-full border bg-muted/40 px-2 py-0.5 text-xs"
                      title={page.url}
                    >
                      <Globe className="h-3 w-3 text-muted-foreground" />
                      <span className="max-w-40 truncate">{page.title || page.url}</span>
                      <button
                        type="button"
                        aria-label="移除该网页"
                        disabled={phase === "running"}
                        onClick={() =>
                          setWebPages((prev) => prev.filter((p) => p.url !== page.url))
                        }
                        className="text-muted-foreground hover:text-foreground disabled:opacity-50"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <p className="mt-1 text-xs text-muted-foreground/70">
                抓取页面正文与表单/按钮/链接清单,按页面真实交互元素设计用例;仅支持公开可访问页面
              </p>
            </div>
            <div className="flex items-center justify-between rounded-md border px-3 py-2">
              <div>
                <p className="text-xs font-medium text-muted-foreground">
                  知识库检索 (RAG)
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground/70">
                  从已配置的知识库检索领域资料,作为生成参考
                </p>
              </div>
              <Switch
                checked={kbEnabled}
                onCheckedChange={setKbEnabled}
                disabled={phase === "running"}
              />
            </div>
            {chatNotes && (
              <div className="rounded-md border border-primary/30 bg-primary/5 px-3 py-2">
                <p className="text-xs font-medium text-primary">
                  已捕获对话补充({chatNotes.length} 字)
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  下方与助手的对话将作为补充来源,随任务自动纳入
                </p>
              </div>
            )}
          </section>

          {/* 用例类型 */}
          <section>
            <p className="mb-2 text-sm font-medium">用例类型</p>
            <div className="flex flex-wrap gap-1.5">
              {CASE_TYPES.map((type) => {
                const selected = caseTypes.includes(type);
                return (
                  <button
                    key={type}
                    type="button"
                    disabled={phase === "running"}
                    onClick={() =>
                      setCaseTypes((prev) =>
                        selected
                          ? prev.filter((x) => x !== type)
                          : [...prev, type]
                      )
                    }
                    className={cn(
                      "rounded-md border px-2.5 py-1 text-xs transition-colors",
                      selected
                        ? "border-primary bg-primary/10 text-primary"
                        : "text-muted-foreground hover:bg-muted"
                    )}
                  >
                    {CASE_TYPE_LABELS[type]}
                  </button>
                );
              })}
            </div>
          </section>

          {/* 优先级 */}
          <section>
            <div>
              <label className="mb-1.5 block text-sm font-medium">优先级倾向</label>
              <Select
                value={priority || "__auto__"}
                onValueChange={(v) => setPriority(v === "__auto__" ? "" : v)}
                disabled={phase === "running"}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__auto__">自动分配</SelectItem>
                  {PRIORITIES.map((p) => (
                    <SelectItem key={p} value={p}>
                      {p}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </section>

          {/* 操作按钮 */}
          <div className="flex gap-2 pt-1">
            {phase === "running" ? (
              <Button variant="secondary" className="flex-1" onClick={handleCancel}>
                <Square className="mr-2 h-4 w-4" />
                取消任务
              </Button>
            ) : (
              <Button className="flex-1" disabled={!canSubmit} onClick={handleSubmit}>
                <Play className="mr-2 h-4 w-4" />
                {mode === "review" ? "开始提取测试点" : "开始生成用例"}
              </Button>
            )}
          </div>
        </div>

        {/* 右侧:进度与实时产出 */}
        <div data-testlab-main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto rounded-lg border bg-card">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2.5 2xl:px-4">
            <div className="flex items-center gap-1.5 overflow-x-auto">
              {stages.map((stage, i) => {
                const done = doneStages.has(stage);
                const active = activeStage === stage;
                return (
                  <React.Fragment key={stage}>
                    {i > 0 && <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/50" />}
                    <span
                      className={cn(
                        "flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1 text-xs",
                        done
                          ? "border-green-500/50 bg-green-500/10 text-green-700 dark:text-green-400"
                          : active
                            ? "border-primary bg-primary/10 text-primary"
                            : "text-muted-foreground"
                      )}
                    >
                      {done ? (
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    ) : active ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Circle className="h-3.5 w-3.5" />
                      )}
                      {stage}
                    </span>
                  </React.Fragment>
                );
              })}
            </div>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={() => openChat("test-cases", buildAssistant(), "测试用例 AI 助手", handleAITestCreated, undefined, "split")}
                className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0 shadow-md hover:shadow-lg transition-all"
              >
                <MessageSquare className="mr-1.5 h-3.5 w-3.5" />
                AI 助手
              </Button>
              {(phase === "done" || phase === "error") && (
                <Button variant="outline" size="sm" onClick={resetRun}>
                  <RotateCcw className="mr-1 h-3.5 w-3.5" />
                  重新开始
                </Button>
              )}
              <Popover open={tasksOpen} onOpenChange={setTasksOpen}>
                <PopoverTrigger asChild>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      void loadTasks(0, false);
                    }}
                  >
                    <History className="mr-1 h-3.5 w-3.5" />
                    历史任务
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" className="w-96 p-0">
                  <div className="border-b px-3 py-2 text-sm font-medium">
                    历史任务{tasksTotal > 0 ? `(共 ${tasksTotal} 条)` : ""}
                  </div>
                  <div className="max-h-80 overflow-y-auto">
                    {recentTasks.length === 0 && !tasksLoading && (
                      <p className="p-4 text-sm text-muted-foreground">暂无任务</p>
                    )}
                    {recentTasks.map((task) => {
                      const active = task.status === "running" || task.status === "pending";
                      return (
                        <div
                          key={task.id}
                          role="button"
                          tabIndex={0}
                          title={active ? "点击恢复实时进度" : "点击查看任务回放"}
                          onClick={() => resumeTask(task.id)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") resumeTask(task.id);
                          }}
                          className={cn(
                            "flex cursor-pointer items-center justify-between gap-2 border-b px-3 py-2 last:border-0 hover:bg-muted/60",
                            task.id === taskId && "bg-primary/5"
                          )}
                        >
                          <div className="min-w-0">
                            <p className="flex items-center gap-1.5 truncate text-sm">
                              {active && (
                                <Loader2 className="h-3 w-3 shrink-0 animate-spin text-primary" />
                              )}
                              {TASK_KIND_LABELS[task.kind] || task.kind}
                            </p>
                            <p className="truncate text-xs text-muted-foreground">
                              {String((task.payload as { objective?: string }).objective || task.id)}
                            </p>
                            <p className="text-xs text-muted-foreground">
                              {task.created_at ? new Date(task.created_at).toLocaleString() : ""}
                            </p>
                          </div>
                          <div className="flex shrink-0 items-center gap-1.5">
                            <Badge
                              variant={
                                task.status === "done"
                                  ? "default"
                                  : task.status === "error"
                                    ? "destructive"
                                    : "secondary"
                              }
                            >
                              {TASK_STATUS_LABELS[task.status] || task.status}
                            </Badge>
                            {(task.status === "error" || task.status === "cancelled") && (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 px-2"
                                onClick={async (e) => {
                                  e.stopPropagation();
                                  try {
                                    await testcaseGenApi.retryTask(projectId, task.id);
                                    resumeTask(task.id);
                                  } catch (error) {
                                    toast.error((error as Error).message);
                                  }
                                }}
                              >
                                <RotateCcw className="h-3.5 w-3.5" />
                              </Button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                    {tasksLoading && (
                      <p className="flex items-center justify-center gap-1.5 p-3 text-xs text-muted-foreground">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        加载中…
                      </p>
                    )}
                    {!tasksLoading && recentTasks.length < tasksTotal && (
                      <button
                        type="button"
                        className="w-full p-2 text-center text-xs text-primary hover:bg-muted/60"
                        onClick={() => void loadTasks(recentTasks.length, true)}
                      >
                        加载更多(还剩 {tasksTotal - recentTasks.length} 条)
                      </button>
                    )}
                  </div>
                </PopoverContent>
              </Popover>
            </div>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto p-4">
            {phase === "idle" && (
              <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
                <ClipboardList className="h-10 w-10 text-muted-foreground/40" />
                <p className="max-w-sm text-sm text-muted-foreground">
                  {mode === "review"
                    ? "填写左侧的测试目标与素材,点击「开始提取测试点」。场景与测试点将实时出现在这里,完成后前往评审。"
                    : "填写左侧的测试目标与素材,点击「开始生成用例」。场景、测试点与用例将实时出现在这里。"}
                </p>
              </div>
            )}

            {phase === "error" && (
              <div className="mb-3 rounded-lg border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive">
                {errorText || "执行失败"}
              </div>
            )}

            {notices.length > 0 && (
              <div className="mb-4 space-y-1">
                {notices.map((n, i) => (
                  <p key={i} className="text-xs text-muted-foreground">
                    · {n}
                  </p>
                ))}
              </div>
            )}

            {scenarios.length > 0 && (
              <section className="mb-5">
                <p className="mb-2 text-sm font-medium">
                  业务场景 <Badge variant="secondary">{scenarios.length}</Badge>
                </p>
                <div className="grid grid-cols-1 gap-2 @[620px]:grid-cols-2">
                  {scenarios.map((sc, i) => (
                    <div key={i} className="rounded-lg border p-3">
                      <div className="flex items-center gap-2">
                        <Badge
                          variant={
                            sc.flow_kind === "exception" ? "secondary" : "outline"
                          }
                        >
                          {sc.flow_kind === "exception" ? "异常流" : "主流程"}
                        </Badge>
                        <span className="text-sm font-medium">{sc.name}</span>
                      </div>
                      <p className="mt-1 text-xs text-muted-foreground">
                        {sc.module || "通用"}
                        {sc.actors?.length ? ` · ${sc.actors.join(", ")}` : ""}
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {points.length > 0 && (
              <section className="mb-5">
                <p className="mb-2 text-sm font-medium">
                  测试点 <Badge variant="secondary">{points.length}</Badge>
                </p>
                <div className="space-y-2">
                  {points.map((point, i) => (
                    <div key={point.id || i} className="rounded-lg border p-3">
                      <div className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-sm font-medium">
                          {point.title}
                        </span>
                        <Badge variant="outline">{point.priority_suggested}</Badge>
                        <Badge variant="secondary">
                          {CASE_TYPE_LABELS[point.test_category || ""] || point.test_category}
                        </Badge>
                      </div>
                      <p className="mt-1 text-xs text-muted-foreground">
                        {point.scenario ? `场景:${point.scenario} · ` : ""}
                        {point.module || "通用"}
                        {point.design_methods?.length
                          ? ` · ${point.design_methods.join("/")}`
                          : ""}
                      </p>
                      {point.source_quotes?.[0] && (
                        <p className="mt-1.5 border-l-2 pl-2 text-xs italic text-muted-foreground/80">
                          “{point.source_quotes[0].quote.slice(0, 120)}”
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}

            {cases.length > 0 && (
              <section className="mb-5">
                <p className="mb-2 text-sm font-medium">
                  生成用例 <Badge variant="secondary">{cases.length}</Badge>
                </p>
                <div className="space-y-2">
                  {cases.map((c, i) => (
                    <div key={i} className="rounded-lg border p-3">
                      <div className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-sm font-medium">
                          {c.title}
                        </span>
                        {(c.design_methods || []).map((m) => (
                          <Badge key={m} variant="secondary" className="shrink-0">
                            {m}
                          </Badge>
                        ))}
                        <Badge variant="outline">{c.priority}</Badge>
                      </div>
                      <p className="mt-1 text-xs text-muted-foreground">{c.module || "通用"}</p>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {phase === "done" && batchId && (
              <div className="rounded-lg border border-green-500/30 bg-green-500/10 px-4 py-3">
                <p className="text-sm font-medium text-green-700 dark:text-green-400">
                  {mode === "review"
                    ? `提取完成:${scenarios.length} 个场景,${points.length} 个测试点。`
                    : `生成完成:${cases.length} 条用例(草稿)已入库。`}
                </p>
                {mode !== "review" && cases.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-green-700/80 dark:text-green-400/80">
                    {["P0", "P1", "P2", "P3"].map((p) => {
                      const n = cases.filter((c) => c.priority === p).length;
                      return n > 0 ? (
                        <span key={p} className="rounded-full border border-green-500/30 px-2 py-0.5">
                          {p} × {n}
                        </span>
                      ) : null;
                    })}
                    {Object.entries(
                      cases.reduce<Record<string, number>>((acc, c) => {
                        for (const m of c.design_methods || []) {
                          acc[m] = (acc[m] || 0) + 1;
                        }
                        return acc;
                      }, {})
                    ).map(([m, n]) => (
                      <span key={m} className="rounded-full border border-green-500/30 px-2 py-0.5">
                        {m} × {n}
                      </span>
                    ))}
                  </div>
                )}
                <div className="mt-2 flex flex-wrap gap-2">
                  {mode === "review" ? (
                    <Link href={`/testlab/projects/${projectId}/test-cases/review?batch=${batchId}`}>
                      <Button size="sm">
                        前往评审
                        <ArrowRight className="ml-1 h-3.5 w-3.5" />
                      </Button>
                    </Link>
                  ) : (
                    <Link href={`/testlab/projects/${projectId}/test-cases/library?batch=${batchId}`}>
                      <Button size="sm">
                        前往用例库
                        <ArrowRight className="ml-1 h-3.5 w-3.5" />
                      </Button>
                    </Link>
                  )}
                  {mode === "review" && chatNotes && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="border-green-500/50 bg-transparent text-green-700 hover:bg-green-500/10 dark:text-green-400"
                      onClick={handleSubmit}
                    >
                      携带对话补充({chatNotes.length} 字),重新提取测试点
                    </Button>
                  )}
                </div>
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* 下方:与用例设计助手对话(对话内容作为补充来源,随提取自动纳入) */}
          <div className="flex h-[300px] shrink-0 flex-col border-t 2xl:h-[360px] max-sm:h-[280px]">
            <DesignChat projectId={projectId} onTranscriptChange={handleTranscript} />
          </div>
        </div>
      </div>
    </>
  );
}
