"use client";

import * as React from "react";
import { Loader2 } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Button } from "@/features/testlab/legacy/components/ui/button";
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
import {
  createPerfScenario,
  updatePerfScenario,
  type PerfCategory,
  type PerfScenario,
} from "@/features/testlab/legacy/lib/api/perf-tests";
import { EnvProfileField } from "@/features/testlab/legacy/components/perf/env-profile-field";
import { listDatasets, type DatasetItem } from "@/features/testlab/legacy/lib/api/datasets";
import { Client } from "@langchain/langgraph-sdk";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";
import { PERF_DOMAINS, type PerfDomain } from "@/features/testlab/perf-domain";
import { Sparkles } from "lucide-react";
import { toast } from "sonner";

const CATEGORY_OPTIONS: { value: PerfCategory; label: string }[] = [
  { value: "llm", label: "大模型测试" },
  { value: "agent", label: "智能体测试" },
  { value: "business", label: "常规业务性能测试" },
];

// 五型场景基因组(2026-11-01):选类型即预填关键执行参数,防拍脑袋值
const GENOME_PRESETS: Record<string, Partial<FormState> & { hint: string }> = {
  baseline: {
    hint: "单点参照系:并发 1、60s、随机档位 512-1024、max_tokens 128、error_rate_max=0",
    category: "llm",
    concurrency: "1",
    duration_seconds: "60",
    max_tokens: "128",
    error_rate_max: "0",
  },
  load: {
    hint: "目标压:并发=目标 QPS×基线 L、爬坡 60s、时长 300s、阈值 0.5%",
    concurrency: "64",
    duration_seconds: "300",
    ramp_seconds: "60",
    error_rate_max: "0.5",
    max_tokens: "128",
  },
  sweep: {
    hint: "梯度扫荡:阶梯并发数组、每档独立记录、档间冷却 25s 防热尾互染",
    category: "llm",
    concurrency: "4,8,16,32,64,128,256",
    duration_seconds: "120",
    cooldown_seconds: "25",
    max_tokens: "128",
  },
  hold: {
    hint: "驻点:并发=拐点×0.7、1800s 稳态、爬坡 60s、完率/时延双门禁",
    category: "llm",
    concurrency: "45",
    duration_seconds: "1800",
    ramp_seconds: "60",
    error_rate_max: "0.5",
    max_tokens: "128",
  },
  spike: {
    hint: "尖峰:无爬坡瞬间迸发、120s 短压、观察回摆(配回重跑基线看恢复)",
    category: "llm",
    concurrency: "128",
    duration_seconds: "60",
    ramp_seconds: "0",
    max_tokens: "128",
  },
};

export interface PerfScenarioFormDraft {
  name: string;
  genome: string;
  category: PerfCategory;
  description: string;
  concurrency: string;
  duration_seconds: string;
  total_requests: string;
  ramp_seconds: string;
  timeout_seconds: string;
  cooldown_seconds: string;
  // llm
  env_profile_id: string;
  dataset_id: string;
  dataset_field: string;
  base_url: string;
  model: string;
  api_key: string;
  prompt: string;
  max_tokens: string;
  tokenizer_path: string;
  min_prompt_length: string;
  max_prompt_length: string;
  // agent
  langgraph_url: string;
  graph_id: string;
  message: string;
  // business
  method: string;
  url: string;
  headers_text: string;
  body: string;
  // thresholds
  p95_ms_max: string;
  error_rate_max: string;
  rps_min: string;
  ttft_ms_max: string;
  tokens_per_sec_min: string;
  // pricing(成本核算,元/百万token)
  price_input: string;
  price_output: string;
  price_cached: string;
}

type FormState = PerfScenarioFormDraft;

const EMPTY_FORM: FormState = {
  name: "",
  genome: "",
  category: "business",
  description: "",
  concurrency: "4",
  duration_seconds: "30",
  total_requests: "",
  ramp_seconds: "0",
  timeout_seconds: "",
  cooldown_seconds: "0",
  env_profile_id: "",
  dataset_id: "",
  dataset_field: "",
  base_url: "",
  model: "",
  api_key: "",
  prompt: "",
  max_tokens: "128",
  tokenizer_path: "",
  min_prompt_length: "",
  max_prompt_length: "",
  langgraph_url: "",
  graph_id: "",
  message: "",
  method: "GET",
  url: "",
  headers_text: "",
  body: "",
  p95_ms_max: "",
  error_rate_max: "",
  rps_min: "",
  ttft_ms_max: "",
  tokens_per_sec_min: "",
  price_input: "",
  price_output: "",
  price_cached: "",
};

function scenarioToForm(s: PerfScenario): FormState {
  const c = s.config as Record<string, unknown>;
  const t = s.thresholds as Record<string, number>;
  const pricing = (c.pricing || {}) as Record<string, unknown>;
  const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));
  return {
    ...EMPTY_FORM,
    name: s.name,
    category: s.category,
    description: s.description ?? "",
    concurrency: Array.isArray(c.concurrency)
      ? (c.concurrency as number[]).join(",")
      : str(c.concurrency) || "4",
    duration_seconds: str(c.duration_seconds) || "30",
    total_requests: str(c.total_requests),
    ramp_seconds: str(c.ramp_seconds) || "0",
    timeout_seconds: str(c.timeout_seconds),
    cooldown_seconds: str(c.cooldown_seconds) || "0",
    env_profile_id: str(c.llm_env_profile_id),
    dataset_id: str(c.dataset_id),
    dataset_field: str(c.dataset_field),
    base_url: str(c.base_url),
    model: str(c.model),
    api_key: str(c.api_key),
    prompt: str(c.prompt),
    max_tokens: str(c.max_tokens) || "128",
    tokenizer_path: str(c.tokenizer_path),
    min_prompt_length: str(c.min_prompt_length),
    max_prompt_length: str(c.max_prompt_length),
    langgraph_url: str(c.langgraph_url),
    graph_id: str(c.graph_id),
    message: str(c.message),
    method: str(c.method) || "GET",
    url: str(c.url),
    headers_text:
      c.headers && typeof c.headers === "object"
        ? JSON.stringify(c.headers, null, 2)
        : "",
    body: str(c.body),
    p95_ms_max: str(t.p95_ms_max),
    error_rate_max: str(t.error_rate_max),
    rps_min: str(t.rps_min),
    ttft_ms_max: str(t.ttft_ms_max),
    tokens_per_sec_min: str(t.tokens_per_sec_min),
    price_input: str(pricing.input_per_1m),
    price_output: str(pricing.output_per_1m),
    price_cached: str(pricing.cached_per_1m),
  };
}

// AI 润色允许回填的字段白名单(目标与凭证类字段禁碰,防幻觉压错目标)
const POLISH_ALLOW: Record<PerfCategory, Set<string>> = {
  llm: new Set(["prompt", "max_tokens", "tokenizer_path", "min_prompt_length", "max_prompt_length"]),
  agent: new Set(["message"]),
  business: new Set(["method", "url", "headers", "body"]),
};
const POLISH_COMMON = new Set(["concurrency", "duration_seconds", "total_requests", "ramp_seconds", "timeout_seconds"]);
const POLISH_THRESHOLDS = new Set(["p95_ms_max", "error_rate_max", "rps_min", "ttft_ms_max", "tokens_per_sec_min"]);

function extractPolishJson(text: string): Record<string, unknown> | null {
  const fence = text.match(/```(?:json)?\s*([\s\S]*?)```/);
  const raw = fence ? fence[1] : text;
  const m = raw.match(/\{[\s\S]*\}/);
  if (!m) return null;
  try {
    return JSON.parse(m[0]);
  } catch {
    return null;
  }
}

function Field({
  label,
  children,
  hint,
}: {
  label: string;
  children: React.ReactNode;
  hint?: string;
}) {
  return (
    <div className="space-y-1.5">
      <Label>{label}</Label>
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

export function ScenarioFormDialog({
  projectId,
  scenario,
  open,
  onOpenChange,
  onSaved,
  initialDraft,
  domain,
}: {
  projectId: string;
  scenario: PerfScenario | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
  /** 新建模式下的预填草稿(如从接口库带入 method/url),编辑模式忽略 */
  initialDraft?: Partial<FormState> | null;
  domain?: PerfDomain;
}) {
  const editing = scenario !== null;
  const [form, setForm] = React.useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = React.useState(false);
  const [perfDatasets, setPerfDatasets] = React.useState<DatasetItem[]>([]);
  const { langgraphToken } = useAuth();
  const [polishNote, setPolishNote] = React.useState("");
  const [polishing, setPolishing] = React.useState(false);

  // 润色提交前把阈值行映射成可预览对象
  const buildThresholdsSafe = (): Record<string, number> => {
    const out: Record<string, number> = {};
    for (const k of POLISH_THRESHOLDS) {
      const v = parseFloat((form as unknown as Record<string, string>)[k] || "");
      if (!Number.isNaN(v)) out[k] = v;
    }
    return out;
  };

  const handlePolish = async () => {
    setPolishing(true);
    try {
      const apiUrl = process.env.NEXT_PUBLIC_LANGGRAPH_API_URL || "http://127.0.0.1:2026";
      const client = new Client({
        apiUrl,
        defaultHeaders: langgraphToken ? { Authorization: `Bearer ${langgraphToken}` } : {},
      });
      let draftConfig: Record<string, unknown> = {};
      try {
        draftConfig = buildPayload().config;
      } catch {
        /* 草稿未成形也允许润色 */
      }
      const draft = { name: form.name, category: form.category, config: draftConfig, thresholds: buildThresholdsSafe() };
      const thread = await client.threads.create({});
      const result = await client.runs.wait(thread.thread_id, "perf_agent", {
        input: {
          messages: [{
            role: "user",
            content: `[POLISH_SCENARIO]\n当前草稿(JSON): ${JSON.stringify(draft, null, 2)}\n诉求: ${polishNote.trim() || "按好的压测实践完善这个场景"}`,
          }],
        },
      }) as { messages?: { content?: unknown }[] };
      const msgs = (result?.messages ?? []) as { type?: string; content?: unknown }[];
      const last = [...msgs].reverse().find((m) => m.type !== "human");
      const text = typeof last?.content === "string"
        ? last.content
        : JSON.stringify(last?.content ?? "");
      const patch = extractPolishJson(text);
      if (!patch) throw new Error("AI 未返回可解析的配置 JSON,请换个描述再试");
      const cfg = (patch.config ?? {}) as Record<string, unknown>;
      const th = (patch.thresholds ?? {}) as Record<string, unknown>;
      setForm((f) => {
        const next = { ...f };
        if (typeof patch.name === "string" && patch.name.trim()) next.name = patch.name.trim();
        if (typeof patch.description === "string") next.description = patch.description;
        const allow = POLISH_ALLOW[f.category] ?? new Set<string>();
        for (const [k, v] of Object.entries(cfg)) {
          const key = k as keyof FormState;
          if (POLISH_COMMON.has(k)) {
            (next as Record<string, unknown>)[key] = Array.isArray(v) ? (v as number[]).join(",") : String(v);
          } else if (allow.has(k)) {
            if (k === "headers") {
              (next as Record<string, unknown>)["headers_text"] = typeof v === "string" ? v : JSON.stringify(v, null, 2);
            } else {
              (next as Record<string, unknown>)[key] = String(v);
            }
          }
        }
        for (const [k, v] of Object.entries(th)) {
          if (POLISH_THRESHOLDS.has(k)) (next as Record<string, unknown>)[k] = String(v);
        }
        return next;
      });
      toast.success("AI 润色已回填表单,请检查后保存");
    } catch (e) {
      toast.error("润色失败: " + (e as Error).message);
    } finally {
      setPolishing(false);
    }
  };

  React.useEffect(() => {
    if (open) {
      const modules = domain ? [PERF_DOMAINS[domain].datasetModule, "perf"] : ["perf"];
      Promise.all(modules.map(module => listDatasets(projectId, module as "perf" | "perf_llm" | "perf_business")))
        .then(results => setPerfDatasets(results.flatMap(result => result.items)))
        .catch(() => setPerfDatasets([]));
    }
  }, [open, projectId, domain]);

  const selectedDataset = perfDatasets.find((d) => d.id === form.dataset_id);

  React.useEffect(() => {
    if (open) {
      setForm(
        scenario
          ? scenarioToForm(scenario)
          : { ...EMPTY_FORM, ...(domain ? {category: domain} : {}), ...(initialDraft ?? {}) }
      );
    }
  }, [open, scenario, initialDraft, domain]);

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  const buildPayload = () => {
    const toInt = (v: string) => (v.trim() === "" ? undefined : parseInt(v, 10));
    const toFloat = (v: string) => (v.trim() === "" ? undefined : parseFloat(v));

    // 并发:逗号分隔视为 sweep 扫荡档位数组,单值为标量
    const concParts = form.concurrency.split(",").map((p) => p.trim()).filter(Boolean);
    const concNums = concParts.map((p) => parseInt(p, 10));
    if (concNums.some((n) => Number.isNaN(n))) {
      throw new Error("并发数必须是数字;扫荡档位用逗号分隔,如 4,8,16,32,64,128,256");
    }
    const config: Record<string, unknown> = {
      concurrency:
        concNums.length === 0 ? undefined : concNums.length === 1 ? concNums[0] : concNums,
      duration_seconds: toInt(form.duration_seconds),
      total_requests: toInt(form.total_requests),
      ramp_seconds: toInt(form.ramp_seconds),
      timeout_seconds: toInt(form.timeout_seconds),
      cooldown_seconds: toInt(form.cooldown_seconds),
    };

    if (form.category === "llm") {
      if (form.env_profile_id) {
        // 引用档案:三件套以档案为准,场景不再留存 key
        config.llm_env_profile_id = form.env_profile_id;
      } else {
        if (form.base_url.trim()) config.base_url = form.base_url.trim();
        if (form.model.trim()) config.model = form.model.trim();
        if (form.api_key.trim()) config.api_key = form.api_key.trim();
      }
      if (form.prompt.trim()) config.prompt = form.prompt;
      config.max_tokens = toInt(form.max_tokens);
      if (form.tokenizer_path.trim()) {
        config.tokenizer_path = form.tokenizer_path.trim();
        config.min_prompt_length = toInt(form.min_prompt_length);
        config.max_prompt_length = toInt(form.max_prompt_length);
      }
    } else if (form.category === "agent") {
      if (form.langgraph_url.trim()) config.langgraph_url = form.langgraph_url.trim();
      if (form.graph_id.trim()) config.graph_id = form.graph_id.trim();
      if (form.message.trim()) config.message = form.message;
    } else {
      config.method = form.method;
      config.url = form.url.trim();
      if (form.headers_text.trim()) {
        try {
          config.headers = JSON.parse(form.headers_text);
        } catch {
          throw new Error("headers 不是合法 JSON");
        }
      }
      if (form.body) config.body = form.body;
    }

    // 压测输入数据集(三类通用)
    if (form.dataset_id) {
      config.dataset_id = form.dataset_id;
      if (form.dataset_field.trim()) config.dataset_field = form.dataset_field.trim();
    }

    // 成本核算 pricing(三类通用,有值才写;元/百万token)
    const pricingIn = toFloat(form.price_input);
    const pricingOut = toFloat(form.price_output);
    const pricingCache = toFloat(form.price_cached);
    if (pricingIn !== undefined || pricingOut !== undefined || pricingCache !== undefined) {
      config.pricing = {
        input_per_1m: pricingIn ?? 0,
        output_per_1m: pricingOut ?? 0,
        cached_per_1m: pricingCache ?? 0,
      };
    }

    const thresholds: Record<string, number> = {};
    const addThreshold = (key: string, v: string) => {
      const n = toFloat(v);
      if (n !== undefined && !Number.isNaN(n)) thresholds[key] = n;
    };
    addThreshold("p95_ms_max", form.p95_ms_max);
    addThreshold("error_rate_max", form.error_rate_max);
    addThreshold("rps_min", form.rps_min);
    addThreshold("ttft_ms_max", form.ttft_ms_max);
    addThreshold("tokens_per_sec_min", form.tokens_per_sec_min);

    return {
      name: form.name.trim(),
      category: form.category,
      description: form.description.trim() || undefined,
      config,
      thresholds: Object.keys(thresholds).length ? thresholds : undefined,
    };
  };

  const save = async () => {
    if (!form.name.trim()) {
      toast.error("请输入场景名称");
      return;
    }
    if (form.category === "business" && !form.url.trim()) {
      toast.error("常规业务场景必须填写目标 URL");
      return;
    }
    setSaving(true);
    try {
      const payload = buildPayload();
      if (editing) {
        await updatePerfScenario(projectId, scenario.id, payload);
        toast.success(`场景 ${scenario.identifier} 已更新`);
      } else {
        await createPerfScenario(projectId, payload);
        toast.success("场景已创建");
      }
      onOpenChange(false);
      onSaved();
    } catch (e) {
      toast.error("保存失败: " + (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{editing ? "编辑场景" : "新建场景"}</DialogTitle>
          <DialogDescription>
            {editing
              ? `${scenario.identifier} · ${scenario.category_label}`
              : "配置压测目标与执行参数,未填项使用平台默认值"}
          </DialogDescription>
        </DialogHeader>

        {/* AI 润色:描述诉求,perf_agent 回写配置 */}
        <div className="rounded-md border border-dashed border-violet-300 bg-violet-50/50 p-3 dark:border-violet-800 dark:bg-violet-950/20">
          <div className="flex items-center gap-1.5 text-xs font-medium text-violet-700 dark:text-violet-300">
            <Sparkles className="h-3.5 w-3.5" />
            AI 润色草稿(描述你的压测诉求,AI 帮你完善配置)
          </div>
          <div className="mt-2 flex gap-2">
            <Input
              value={polishNote}
              onChange={(e) => setPolishNote(e.target.value)}
              placeholder="如:给 100 个用户 token 并发 100 压登录 2 分钟,带错误率上限"
              onKeyDown={(e) => {
                if (e.key === "Enter" && !polishing) void handlePolish();
              }}
            />
            <Button
              type="button"
              variant="outline"
              disabled={polishing}
              onClick={() => void handlePolish()}
              className="shrink-0"
            >
              {polishing ? (
                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="mr-1.5 h-3.5 w-3.5" />
              )}
              润色
            </Button>
          </div>
          <p className="mt-1.5 text-xs text-muted-foreground">
            只回填名称/描述/执行参数/阈值等配置;目标 URL、凭证、档案、数据集需自己选定
          </p>
        </div>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <Field label="场景类型">
              <Select
                value={form.genome || "__none__"}
                onValueChange={(v) => {
                  const genome = v === "__none__" ? "" : v;
                  set("genome", genome);
                  const preset = genome ? GENOME_PRESETS[genome] : null;
                  if (preset) {
                    setForm((f) => ({ ...f, ...preset }));
                  }
                }}
              >
                <SelectTrigger>
                  <SelectValue placeholder="自定义(不预填)" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__none__">自定义(不预填)</SelectItem>
                  {Object.entries(GENOME_PRESETS).map(([k, p]) => (
                    <SelectItem key={k} value={k}>
                      {k}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {form.genome && GENOME_PRESETS[form.genome] && (
                <p className="mt-1 text-xs text-muted-foreground">{GENOME_PRESETS[form.genome].hint}</p>
              )}
            </Field>
            <Field label="场景名称">
              <Input
                value={form.name}
                onChange={(e) => set("name", e.target.value)}
                placeholder="如:首页接口 100 并发压测"
              />
            </Field>
            <Field label="类别">
              <Select
                value={form.category}
                onValueChange={(v) => set("category", v as PerfCategory)}
                disabled={editing || !!domain}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CATEGORY_OPTIONS.filter(o => !editing && o.value === "agent" ? false : !domain || o.value === domain).map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>

          <Field label="描述(可选)">
            <Input
              value={form.description}
              onChange={(e) => set("description", e.target.value)}
            />
          </Field>

          {form.category === "llm" && (
            <>
              <EnvProfileField
                projectId={projectId}
                value={form.env_profile_id}
                onChange={(v) => set("env_profile_id", v)}
                active={open}
              />
              {!form.env_profile_id && (
                <>
                  <div className="grid grid-cols-2 gap-3">
                    <Field label="Base URL" hint="留空使用平台 LLM 配置">
                      <Input
                        value={form.base_url}
                        onChange={(e) => set("base_url", e.target.value)}
                        placeholder="https://api.example.com/v1"
                      />
                    </Field>
                    <Field label="模型" hint="留空使用平台默认模型">
                      <Input
                        value={form.model}
                        onChange={(e) => set("model", e.target.value)}
                      />
                    </Field>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <Field label="API Key" hint={editing ? "显示为遮蔽值,保持不变即可" : "留空使用平台配置"}>
                      <Input
                        value={form.api_key}
                        onChange={(e) => set("api_key", e.target.value)}
                        type="password"
                        autoComplete="new-password"
                      />
                    </Field>
                    <Field label="max_tokens">
                      <Input
                        type="number"
                        value={form.max_tokens}
                        onChange={(e) => set("max_tokens", e.target.value)}
                      />
                    </Field>
                  </div>
                </>
              )}
              {form.env_profile_id && (
                <Field label="max_tokens">
                  <Input
                    type="number"
                    value={form.max_tokens}
                    onChange={(e) => set("max_tokens", e.target.value)}
                  />
                </Field>
              )}
              <Field
                label="测试 Prompt"
                hint={form.dataset_id ? "已选数据集,固定 prompt 仅作占位(不生效)" : "留空使用默认压测提示词"}
              >
                <Textarea
                  value={form.prompt}
                  onChange={(e) => set("prompt", e.target.value)}
                  rows={2}
                  disabled={Boolean(form.dataset_id)}
                />
              </Field>
              <div className="grid grid-cols-3 gap-3">
                <Field
                  label="Tokenizer(可选)"
                  hint="HF id/本地路径,配置后按随机长度生成乱码 prompt,防前缀缓存污染基线"
                >
                  <Input
                    value={form.tokenizer_path}
                    onChange={(e) => set("tokenizer_path", e.target.value)}
                    placeholder="如 Qwen/Qwen2.5-7B-Instruct"
                  />
                </Field>
                <Field label="最小输入长度">
                  <Input
                    type="number"
                    value={form.min_prompt_length}
                    onChange={(e) => set("min_prompt_length", e.target.value)}
                    placeholder="128"
                    disabled={!form.tokenizer_path.trim()}
                  />
                </Field>
                <Field label="最大输入长度">
                  <Input
                    type="number"
                    value={form.max_prompt_length}
                    onChange={(e) => set("max_prompt_length", e.target.value)}
                    placeholder="1024"
                    disabled={!form.tokenizer_path.trim()}
                  />
                </Field>
              </div>
            </>
          )}

          {form.category === "agent" && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <Field label="LangGraph 地址" hint="留空默认本平台 http://127.0.0.1:2026">
                  <Input
                    value={form.langgraph_url}
                    onChange={(e) => set("langgraph_url", e.target.value)}
                  />
                </Field>
                <Field label="Graph ID" hint="留空默认 api_agent">
                  <Input
                    value={form.graph_id}
                    onChange={(e) => set("graph_id", e.target.value)}
                  />
                </Field>
              </div>
              <Field label="发送消息" hint="每个并发 worker 独立线程发送该消息,测端到端轮次时延">
                <Textarea
                  value={form.message}
                  onChange={(e) => set("message", e.target.value)}
                  rows={2}
                />
              </Field>
            </>
          )}

          {form.category === "business" && (
            <>
              <div className="grid grid-cols-[120px_1fr] gap-3">
                <Field label="方法">
                  <Select value={form.method} onValueChange={(v) => set("method", v)}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"].map((m) => (
                        <SelectItem key={m} value={m}>
                          {m}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                <Field label="目标 URL">
                  <Input
                    value={form.url}
                    onChange={(e) => set("url", e.target.value)}
                    placeholder="http://127.0.0.1:8002/health"
                  />
                </Field>
              </div>
              <Field label="请求头(JSON,可选)">
                <Textarea
                  value={form.headers_text}
                  onChange={(e) => set("headers_text", e.target.value)}
                  rows={2}
                  className="font-mono text-xs"
                  placeholder='{"Authorization": "Bearer ..."}'
                />
              </Field>
              <Field label="请求体(可选)">
                <Textarea
                  value={form.body}
                  onChange={(e) => set("body", e.target.value)}
                  rows={2}
                  className="font-mono text-xs"
                />
              </Field>
            </>
          )}

          <div>
            <div className="mb-2 text-sm font-medium">压测输入</div>
            <div className="grid grid-cols-[1fr_200px] gap-3">
              <Field
                label="压测数据集(可选)"
                hint={
                  form.category === "llm"
                    ? "数据行逐条作为 prompt(优先级:数据集 > 随机档位 > 固定 prompt)"
                    : form.category === "agent"
                      ? "数据行逐条作为发压消息(各并发交错取行)"
                      : "数据行逐条作为请求体,locust 轮转消费;无命中列时整行 JSON 作为 body"
                }
              >
                <Select
                  value={form.dataset_id || "__none__"}
                  onValueChange={(v) => set("dataset_id", v === "__none__" ? "" : v)}
                >
                  <SelectTrigger>
                    <SelectValue placeholder="不使用数据集" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="__none__">不使用数据集</SelectItem>
                    {perfDatasets.map((d) => (
                      <SelectItem key={d.id} value={d.id}>
                        {d.name}({d.kind_label}
                        {d.row_count ? ` ${d.row_count} 行` : ""})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="列名提取(可选)">
                <Input
                  value={form.dataset_field}
                  onChange={(e) => set("dataset_field", e.target.value)}
                  placeholder="自动探测"
                  disabled={!form.dataset_id || (selectedDataset?.kind === "text")}
                />
              </Field>
            </div>
          </div>

          <div>
            <div className="mb-2 text-sm font-medium">执行参数</div>
            <div className="grid grid-cols-3 gap-3">
              <Field label="并发数" hint="业务≤100 / LLM≤500 / 智能体≤10;逗号分隔多档即拐点扫荡(2~10 档),如 4,8,16,32,64,128,256">
                <Input
                  value={form.concurrency}
                  onChange={(e) => set("concurrency", e.target.value)}
                  placeholder="4 或 4,8,16,32,64,128,256"
                />
              </Field>
              <Field label="压测时长(秒)" hint="5~3600;驻点建议 1800">
                <Input
                  type="number"
                  value={form.duration_seconds}
                  onChange={(e) => set("duration_seconds", e.target.value)}
                />
              </Field>
              <Field label="总请求数(可选)" hint="留空按时长打满">
                <Input
                  type="number"
                  value={form.total_requests}
                  onChange={(e) => set("total_requests", e.target.value)}
                />
              </Field>
              <Field label="爬坡(秒)" hint="并发线性爬升时间">
                <Input
                  type="number"
                  value={form.ramp_seconds}
                  onChange={(e) => set("ramp_seconds", e.target.value)}
                />
              </Field>
              <Field label="档间冷却(秒)" hint="sweep 遵守再用,范围 0-300;让热尾散完再测下一档">
                <Input
                  type="number"
                  value={form.cooldown_seconds}
                  onChange={(e) => set("cooldown_seconds", e.target.value)}
                  placeholder="0(关)"
                />
              </Field>
              <Field label="单请求超时(秒)">
                <Input
                  type="number"
                  value={form.timeout_seconds}
                  onChange={(e) => set("timeout_seconds", e.target.value)}
                />
              </Field>
            </div>
          </div>

          <div>
            <div className="mb-2 text-sm font-medium">通过阈值(可选,未达标记为失败)</div>
            <div className="grid grid-cols-3 gap-3">
              <Field label="P95 时延 ≤ (ms)">
                <Input
                  type="number"
                  value={form.p95_ms_max}
                  onChange={(e) => set("p95_ms_max", e.target.value)}
                />
              </Field>
              <Field label="错误率 ≤ (%)">
                <Input
                  type="number"
                  value={form.error_rate_max}
                  onChange={(e) => set("error_rate_max", e.target.value)}
                />
              </Field>
              <Field label="吞吐 ≥ (req/s)">
                <Input
                  type="number"
                  value={form.rps_min}
                  onChange={(e) => set("rps_min", e.target.value)}
                />
              </Field>
              {form.category === "llm" && (
                <>
                  <Field label="TTFT ≤ (ms)">
                    <Input
                      type="number"
                      value={form.ttft_ms_max}
                      onChange={(e) => set("ttft_ms_max", e.target.value)}
                    />
                  </Field>
                  <Field label="生成速率 ≥ (tok/s)">
                    <Input
                      type="number"
                      value={form.tokens_per_sec_min}
                      onChange={(e) => set("tokens_per_sec_min", e.target.value)}
                    />
                  </Field>
                </>
              )}
            </div>
          </div>
        </div>

        <div className="rounded-lg border border-dashed border-border/60 p-3">
          <div className="mb-2 text-sm font-medium">Token 单价(可选,用于成本核算)</div>
          <p className="mb-3 text-xs text-muted-foreground">
            单位:元/百万 token。运行结束按此单价 × token 消耗算费用写入报告;不同模型场景单价不同,按场景绑定。
          </p>
          <div className="grid grid-cols-3 gap-3">
            <Field label="输入 token 单价">
              <Input
                type="number"
                step="0.01"
                placeholder="如 2.0"
                value={form.price_input}
                onChange={(e) => set("price_input", e.target.value)}
              />
            </Field>
            <Field label="输出 token 单价">
              <Input
                type="number"
                step="0.01"
                placeholder="如 8.0"
                value={form.price_output}
                onChange={(e) => set("price_output", e.target.value)}
              />
            </Field>
            <Field label="缓存命中单价">
              <Input
                type="number"
                step="0.01"
                placeholder="如 0.5"
                value={form.price_cached}
                onChange={(e) => set("price_cached", e.target.value)}
              />
            </Field>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            取消
          </Button>
          <Button onClick={save} disabled={saving}>
            {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
            {editing ? "保存修改" : "创建场景"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
