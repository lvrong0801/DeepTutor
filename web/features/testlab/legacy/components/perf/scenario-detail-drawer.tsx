"use client";

import * as React from "react";
import { Loader2, FileCode2, Gauge, ListChecks, RefreshCw, TrendingUp, Zap } from "lucide-react";
import {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerHeader,
  DrawerTitle,
} from "@/features/testlab/legacy/components/ui/drawer";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/features/testlab/legacy/components/ui/tabs";
import { MonacoCodeEditor } from "@/features/testlab/legacy/components/editor/MonacoCodeEditor";
import {
  backfillSweepHold,
  getPerfScenarioScript,
  getSweepAnalysis,
  isSweepScenario,
  type PerfScenario,
  type PerfScriptFile,
  type SweepAnalysis,
} from "@/features/testlab/legacy/lib/api/perf-tests";
import { toast } from "sonner";

const CATEGORY_BADGE: Record<string, string> = {
  llm: "bg-purple-100 text-purple-700 border-transparent",
  agent: "bg-amber-100 text-amber-700 border-transparent",
  business: "bg-blue-100 text-blue-700 border-transparent",
};

const CASE_KIND_BADGE: Record<string, string> = {
  目标: "bg-cyan-100 text-cyan-700 border-transparent",
  负载: "bg-indigo-100 text-indigo-700 border-transparent",
  阈值断言: "bg-rose-100 text-rose-700 border-transparent",
};

const THRESHOLD_ASSERT: Record<string, (v: unknown) => string> = {
  p95_ms_max: (v) => `P95 时延 ≤ ${v} ms`,
  error_rate_max: (v) => `错误率 ≤ ${v} %`,
  rps_min: (v) => `吞吐 ≥ ${v} req/s`,
  ttft_ms_max: (v) => `平均首 token 时延 ≤ ${v} ms`,
  tokens_per_sec_min: (v) => `平均生成速率 ≥ ${v} tok/s`,
};

function fmtValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "-";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

interface DerivedCase {
  no: string;
  title: string;
  kind: string;
  steps: string[];
}

/** 从场景 config + thresholds 派生压测验证点(性能场景无用例实体,配置即契约) */
function deriveCases(s: PerfScenario): DerivedCase[] {
  const c = s.config as Record<string, unknown>;
  const cases: DerivedCase[] = [];

  const target: DerivedCase = { no: "TC-001", title: "目标请求", kind: "目标", steps: [] };
  if (s.category === "business") {
    target.title = "目标接口请求";
    target.steps = [
      `${c.method || "GET"} ${c.url || "-"}`,
      c.headers && Object.keys(c.headers as object).length > 0
        ? `请求头: ${Object.keys(c.headers as object).length} 项自定义`
        : "请求头: 默认",
      c.body ? `请求体: ${fmtValue(c.body)}` : "请求体: 无",
      "判定: 响应状态码 < 400 记为成功,token 桶按固定间隔发压",
    ];
  } else if (s.category === "llm") {
    target.title = "目标大模型推理";
    target.steps = [
      `模型: ${c.model || "平台默认"}`,
      `Endpoint: ${c.base_url || "平台默认"}/chat/completions(流式)`,
      `max_tokens: ${fmtValue(c.max_tokens)}`,
      `prompt: ${fmtValue(c.prompt)}`,
      c.min_prompt_length && c.max_prompt_length
        ? `随机输入档位: ${c.min_prompt_length}~${c.max_prompt_length} tokens(防前缀缓存)`
        : "固定 prompt 输入",
      "指标: TTFT(首 token,含推理增量)、完整时延、生成速率(tok/s)",
    ];
  } else {
    target.title = "目标智能体轮次";
    target.steps = [
      `图: ${c.graph_id || "api_agent"} @ ${c.langgraph_url || "本平台 LangGraph"}`,
      `消息: ${fmtValue(c.message)}`,
      c.context ? `context: ${fmtValue(c.context)}` : "context: 无",
      "每并发 worker 持独立线程,经 runs/wait 统计端到端轮次时延",
    ];
  }
  cases.push(target);

  // sweep 扫荡:每档并发展开为一条独立用例(类似 API 测试的用例列表)
  if (Array.isArray(c.concurrency)) {
    const shared = [
      `压测时长: ${fmtValue(c.duration_seconds)}s · 爬坡: ${fmtValue(c.ramp_seconds)}s · 单请求超时: ${fmtValue(c.timeout_seconds)}s`,
      `总请求量: ${c.total_requests ?? "不限(时长内持续发压)"}`,
    ];
    (c.concurrency as number[]).forEach((tier, i) => {
      cases.push({
        no: `TC-${String(i + 2).padStart(3, "0")}`,
        title: `档位 · 并发 ${tier}`,
        kind: "负载",
        steps: [
          `并发: ${tier}(该档独立一条运行记录,与其他档互不污染)`,
          ...shared,
          "判定: 产出本档 RPS / tokens/s / p95 / TTFT p95 / error_rate,供扫荡拐点分析三选一判定",
        ],
      });
    });
  } else {
    cases.push({
      no: "TC-002",
      title: "负载模型",
      kind: "负载",
      steps: [
        `并发: ${fmtValue(c.concurrency)}`,
        `压测时长: ${fmtValue(c.duration_seconds)}s`,
        `爬坡: ${fmtValue(c.ramp_seconds)}s`,
        `总请求量: ${c.total_requests ?? "不限(时长内持续发压)"}`,
        `单请求超时: ${fmtValue(c.timeout_seconds)}s`,
      ],
    });
  }

  let n = Array.isArray(c.concurrency)
    ? (c.concurrency as number[]).length + 2
    : 3;
  for (const [k, v] of Object.entries(s.thresholds || {})) {
    const fmt = THRESHOLD_ASSERT[k];
    if (!fmt) continue;
    cases.push({
      no: `TC-${String(n).padStart(3, "0")}`,
      title: fmt(v),
      kind: "阈值断言",
      steps: ["压测完成后聚合指标,违反该断言即判定本次运行 failed"],
    });
    n += 1;
  }
  return cases;
}

function scriptLanguage(name: string): string {
  if (name.endsWith(".py")) return "python";
  if (name.endsWith(".json")) return "json";
  if (name.endsWith(".md")) return "markdown";
  return "plaintext";
}

interface Props {
  projectId: string;
  scenario: PerfScenario | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ScenarioDetailDrawer({ projectId, scenario, open, onOpenChange }: Props) {
  const [script, setScript] = React.useState<{
    script_path: string;
    content: string;
    files?: PerfScriptFile[];
  } | null>(null);
  const [scriptLoading, setScriptLoading] = React.useState(false);
  const [scriptFile, setScriptFile] = React.useState("perf_test.py");
  const [analysis, setAnalysis] = React.useState<SweepAnalysis | null>(null);
  const [analysisErr, setAnalysisErr] = React.useState<string | null>(null);
  const [backfilling, setBackfilling] = React.useState(false);
  const [backfilled, setBackfilled] = React.useState(false);

  const sweep = scenario ? isSweepScenario(scenario) : false;

  const loadScript = React.useCallback(async () => {
    if (!scenario) return;
    setScriptLoading(true);
    try {
      const res = await getPerfScenarioScript(projectId, scenario.id);
      setScript(res);
    } catch {
      setScript(null);
    } finally {
      setScriptLoading(false);
    }
  }, [projectId, scenario]);

  const loadAnalysis = React.useCallback(async () => {
    if (!scenario) return;
    setAnalysisErr(null);
    try {
      setAnalysis(await getSweepAnalysis(projectId, scenario.id));
    } catch (e) {
      setAnalysis(null);
      setAnalysisErr((e as Error).message);
    }
  }, [projectId, scenario]);

  React.useEffect(() => {
    setScript(null);
    setScriptFile("perf_test.py");
    setAnalysis(null);
    setAnalysisErr(null);
    setBackfilled(false);
  }, [scenario?.id]);

  React.useEffect(() => {
    if (open && scenario && !script && !scriptLoading) {
      loadScript();
    }
    if (open && scenario && isSweepScenario(scenario) && !analysis && !analysisErr) {
      loadAnalysis();
    }
  }, [open, scenario, script, scriptLoading, loadScript, analysis, analysisErr, loadAnalysis]);

  const handleBackfill = async () => {
    if (!scenario) return;
    setBackfilling(true);
    try {
      const hold = await backfillSweepHold(projectId, scenario.id);
      setBackfilled(true);
      toast.success(`驻点场景 ${hold.identifier} 已创建:并发 ${analysis?.waterline_concurrency},时长 1800s`);
    } catch (e) {
      toast.error("回填失败: " + (e as Error).message);
    } finally {
      setBackfilling(false);
    }
  };

  if (!scenario) return null;
  const c = scenario.config as Record<string, unknown>;
  const thresholds = scenario.thresholds || {};
  const cases = deriveCases(scenario);
  const files =
    script?.files && script.files.length > 0
      ? script.files
      : script
        ? [{ name: "perf_test.py", content: script.content }]
        : [];
  const activeFile = files.find((f) => f.name === scriptFile) ?? files[0];

  return (
    <Drawer open={open} onOpenChange={onOpenChange}>
      <DrawerContent
        direction="right"
        showCloseButton={false}
        className="h-full w-[720px] border-l rounded-none"
      >
        <DrawerHeader className="flex flex-row items-start justify-between space-y-0 border-b pb-4">
          <div className="min-w-0 space-y-1.5">
            <DrawerTitle className="flex items-center gap-2">
              <Gauge className="h-5 w-5 text-blue-500" />
              <span className="font-mono text-sm">{scenario.identifier}</span>
              <span className="truncate">{scenario.name}</span>
              <Badge className={`text-xs ${CATEGORY_BADGE[scenario.category] ?? ""}`}>
                {scenario.category_label}
              </Badge>
            </DrawerTitle>
            {scenario.description && (
              <p className="text-sm text-muted-foreground">{scenario.description}</p>
            )}
          </div>
          <DrawerClose asChild>
            <Button variant="outline" size="sm" className="shrink-0">
              关闭
            </Button>
          </DrawerClose>
        </DrawerHeader>

        <div className="flex-1 space-y-6 overflow-y-auto p-4">
          {/* sweep 拐点分析(仅并发数组场景) */}
          {sweep && (
            <section>
              <div className="mb-2 flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <TrendingUp className="h-4 w-4 text-muted-foreground" />
                  <h4 className="text-sm font-medium">扫荡拐点分析</h4>
                </div>
                <Button size="sm" variant="ghost" onClick={loadAnalysis}>
                  <RefreshCw className="mr-1 h-3.5 w-3.5" />
                  刷新
                </Button>
              </div>

              {analysisErr && (
                <p className="text-sm text-muted-foreground">{analysisErr}</p>
              )}
              {!analysisErr && !analysis && (
                <div className="flex items-center justify-center py-8">
                  <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                </div>
              )}
              {analysis && (
                <div className="space-y-3">
                  <div className="rounded-md border">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="border-b bg-muted/50 text-muted-foreground">
                          <th className="px-2 py-1.5 text-left font-medium">并发</th>
                          <th className="px-2 py-1.5 text-left font-medium">运行</th>
                          <th className="px-2 py-1.5 text-right font-medium">RPS</th>
                          <th className="px-2 py-1.5 text-right font-medium">tok/s</th>
                          <th className="px-2 py-1.5 text-right font-medium">p95(ms)</th>
                          <th className="px-2 py-1.5 text-right font-medium">TTFT p95</th>
                          <th className="px-2 py-1.5 text-right font-medium">错误率%</th>
                          <th className="px-2 py-1.5 text-left font-medium">判定</th>
                        </tr>
                      </thead>
                      <tbody>
                        {analysis.tiers.map((t) => (
                          <tr
                            key={t.concurrency}
                            className={`border-b last:border-0 ${
                              analysis.found && t.concurrency === analysis.knee_concurrency
                                ? "bg-rose-50"
                                : ""
                            }`}
                          >
                            <td className="px-2 py-1.5 font-mono font-medium">{t.concurrency}</td>
                            <td className="px-2 py-1.5 font-mono text-muted-foreground">
                              {t.identifier ?? "-"}
                              {t.status && t.status !== "completed" && t.status !== "failed" && (
                                <span className="ml-1">({t.status})</span>
                              )}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono">{t.rps ?? "-"}</td>
                            <td className="px-2 py-1.5 text-right font-mono">
                              {t.tokens_per_sec ?? "-"}
                              {t.bw_growth_pct !== undefined && (
                                <span className="ml-1 text-muted-foreground">
                                  ({t.bw_growth_pct > 0 ? "+" : ""}{t.bw_growth_pct}%)
                                </span>
                              )}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono">
                              {t.p95_ms ?? "-"}
                              {t.p95_growth_pct !== undefined && t.p95_growth_pct > 0 && (
                                <span className="ml-1 text-muted-foreground">+{t.p95_growth_pct}%</span>
                              )}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono">
                              {t.ttft_p95_ms != null ? `${Math.round(t.ttft_p95_ms)}ms` : "-"}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono">{t.error_rate ?? "-"}</td>
                            <td className="px-2 py-1.5">
                              {t.hits.length > 0 ? (
                                <span className="text-rose-600">{t.hits.join(";")}</span>
                              ) : (
                                <span className="text-green-600">通过</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  <div className="rounded-md border p-3">
                    {analysis.found ? (
                      <div className="flex items-start justify-between gap-3">
                        <div className="space-y-1 text-sm">
                          <div>
                            拐点并发 <span className="font-mono font-semibold text-rose-600">{analysis.knee_concurrency}</span>
                            {analysis.peak_tokens_per_sec != null && (
                              <> · 峰值 <span className="font-mono font-semibold">{analysis.peak_tokens_per_sec}</span> tok/s</>
                            )}
                          </div>
                          <div className="text-muted-foreground">
                            生产水位 = 拐点 ×0.7 = <span className="font-mono font-semibold text-foreground">{analysis.waterline_concurrency}</span> 并发
                          </div>
                        </div>
                        <Button
                          size="sm"
                          disabled={backfilling || backfilled}
                          onClick={handleBackfill}
                        >
                          {backfilling ? (
                            <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Zap className="mr-1.5 h-3.5 w-3.5" />
                          )}
                          {backfilled ? "已生成驻点场景" : "生成驻点场景(30min)"}
                        </Button>
                      </div>
                    ) : (
                      <p className="text-sm text-muted-foreground">
                        未检测到拐点——当前档位未触顶。可上调最高档(如 ×2)重新执行该场景再分析。
                      </p>
                    )}
                  </div>

                  <p className="text-xs text-muted-foreground">
                    判据:{analysis.rules.join(";")}。基线 TTFT 默认取本组最低档。
                  </p>
                </div>
              )}
            </section>
          )}

          {/* 测试用例 */}
          <section>
            <div className="mb-2 flex items-center gap-1.5">
              <ListChecks className="h-4 w-4 text-muted-foreground" />
              <h4 className="text-sm font-medium">测试用例</h4>
              <span className="text-xs text-muted-foreground">
                {cases.length} 条(由场景配置与阈值派生)
              </span>
            </div>
            <div className="space-y-2">
              {cases.map((tc) => (
                <div key={tc.no} className="rounded-md border p-3">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs text-muted-foreground">{tc.no}</span>
                    <span className="text-sm font-medium">{tc.title}</span>
                    <Badge className={`text-xs ${CASE_KIND_BADGE[tc.kind] ?? ""}`}>
                      {tc.kind}
                    </Badge>
                  </div>
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-muted-foreground">
                    {tc.steps.map((step, i) => (
                      <li key={i} className="break-all leading-relaxed">
                        {step}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </section>

          {/* 压测配置 */}
          <section>
            <h4 className="mb-2 text-sm font-medium">压测配置</h4>
            <div className="rounded-md border">
              {Object.keys(c).length === 0 ? (
                <p className="p-3 text-sm text-muted-foreground">使用平台默认配置</p>
              ) : (
                <table className="w-full">
                  <tbody>
                    {Object.entries(c).map(([k, v]) => (
                      <tr key={k} className="border-b last:border-0">
                        <td className="w-40 px-3 py-1.5 font-mono text-xs text-muted-foreground">
                          {k}
                        </td>
                        <td
                          className="max-w-[460px] truncate px-3 py-1.5 font-mono text-xs"
                          title={fmtValue(v)}
                        >
                          {fmtValue(v)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </section>

          {/* 阈值判定 */}
          <section>
            <h4 className="mb-2 text-sm font-medium">阈值判定</h4>
            {Object.keys(thresholds).length === 0 ? (
              <p className="text-sm text-muted-foreground">未配置阈值</p>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {Object.entries(thresholds).map(([k, v]) => (
                  <Badge key={k} variant="outline" className="text-xs">
                    {THRESHOLD_ASSERT[k] ? THRESHOLD_ASSERT[k](v) : `${k}: ${fmtValue(v)}`}
                  </Badge>
                ))}
              </div>
            )}
          </section>

          {/* 测试脚本 */}
          <section className="pb-2">
            <div className="mb-2 flex items-center justify-between">
              <div className="flex items-center gap-1.5">
                <FileCode2 className="h-4 w-4 text-muted-foreground" />
                <h4 className="text-sm font-medium">测试脚本</h4>
              </div>
              {script && (
                <span className="font-mono text-xs text-muted-foreground">
                  {script.script_path}
                </span>
              )}
            </div>
            {scriptLoading ? (
              <div className="flex items-center justify-center py-16">
                <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
              </div>
            ) : script ? (
              <div className="space-y-2">
                <p className="text-xs text-muted-foreground">
                  脚本由平台按场景配置自动渲染,每次发起压测时重写(此处只读);修改场景配置后自动再生。
                </p>
                {files.length > 1 ? (
                  <Tabs value={activeFile?.name} onValueChange={setScriptFile}>
                    <TabsList>
                      {files.map((f) => (
                        <TabsTrigger key={f.name} value={f.name} className="font-mono text-xs">
                          {f.name}
                        </TabsTrigger>
                      ))}
                    </TabsList>
                    {files.map((f) => (
                      <TabsContent key={f.name} value={f.name}>
                        <div className="h-[420px]">
                          <MonacoCodeEditor
                            value={f.content}
                            onChange={() => {}}
                            language={scriptLanguage(f.name)}
                            readOnly
                            height="420px"
                          />
                        </div>
                      </TabsContent>
                    ))}
                  </Tabs>
                ) : (
                  <div className="h-[420px]">
                    <MonacoCodeEditor
                      value={activeFile?.content ?? ""}
                      onChange={() => {}}
                      language={scriptLanguage(activeFile?.name ?? "")}
                      readOnly
                      height="420px"
                    />
                  </div>
                )}
              </div>
            ) : (
              <div className="flex flex-col items-center justify-center rounded-md border py-14 text-muted-foreground">
                <FileCode2 className="mb-2 h-8 w-8" />
                <p className="text-sm">该场景尚未生成脚本</p>
                <Button size="sm" variant="outline" className="mt-3" onClick={loadScript}>
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                  重试加载
                </Button>
              </div>
            )}
          </section>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
