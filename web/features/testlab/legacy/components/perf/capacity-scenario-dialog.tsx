"use client";

import * as React from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/features/testlab/legacy/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/features/testlab/legacy/components/ui/select";
import { createPerfScenario, updatePerfScenario, type PerfScenario } from "@/features/testlab/legacy/lib/api/perf-tests";
import { toast } from "sonner";

interface Props { projectId: string; open: boolean; onOpenChange: (open: boolean) => void; scenario?: PerfScenario | null; onSaved: () => void; }

function schedulePreview(text: string, end: number): number[] | null {
  const parts = text.trim().split(/以后|之后/, 2);
  if (parts.length !== 2) return null;
  const prefix = [...new Set((parts[0].match(/\d+/g) || []).map(Number).filter(n => n > 0))];
  const match = parts[1].match(/(?:步进|递增|每步)\s*(\d+)/);
  if (!match || !prefix.length) return null;
  const step = Number(match[1]);
  const tiers = [...prefix];
  for (let value = prefix[prefix.length - 1] + step; value <= end; value += step) tiers.push(value);
  return tiers;
}

export function CapacityScenarioDialog({ projectId, open, onOpenChange, scenario, onSaved }: Props) {
  const [name, setName] = React.useState("模型产能极限");
  const [datasetEnabled, setDatasetEnabled] = React.useState(true);
  const [agentEnabled, setAgentEnabled] = React.useState(false);
  const [inputTokens, setInputTokens] = React.useState("8192");
  const [outputTokens, setOutputTokens] = React.useState("1024");
  const [model, setModel] = React.useState("");
  const [baseUrl, setBaseUrl] = React.useState("");
  const [apiKey, setApiKey] = React.useState("");
  const [hostname, setHostname] = React.useState("");
  const [start, setStart] = React.useState("128");
  const [step, setStep] = React.useState("32");
  const [end, setEnd] = React.useState("544");
  const [schedule, setSchedule] = React.useState("");
  const [discard, setDiscard] = React.useState("180");
  const [measure, setMeasure] = React.useState("1800");
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    const cfg = (scenario?.config || {}) as Record<string, any>;
    const forms: string[] = cfg.forms || [cfg.form || "dataset"];
    setName(scenario?.name || "模型产能极限");
    setDatasetEnabled(forms.includes("dataset"));
    setAgentEnabled(forms.includes("agent"));
    setInputTokens(String(cfg.workloads?.dataset?.input_tokens ?? 8192));
    setOutputTokens(String(cfg.workloads?.dataset?.output_tokens ?? 1024));
    setModel(cfg.model || "");
    setBaseUrl(cfg.base_url || "");
    setApiKey(cfg.api_key || "");
    setHostname(cfg.expected_hostname || "");
    setStart(String(cfg.scan?.start_concurrency ?? 128));
    setStep(String(cfg.scan?.step ?? 32));
    setEnd(String(cfg.scan?.end_concurrency ?? 544));
    setDiscard(String(cfg.scan?.discard_s ?? 180));
    setMeasure(String(cfg.scan?.measure_s ?? 1800));
    const levels: number[] | undefined = cfg.scan?.explicit_tiers;
    const previousStep = levels && levels.length > 1 ? levels[levels.length - 1] - levels[levels.length - 2] : (cfg.scan?.step ?? 32);
    setSchedule(cfg.scan_description || (levels ? `${levels.slice(0, -1).join("、")}以后步进${previousStep}，直到${levels[levels.length - 1]}` : ""));
  }, [open, scenario]);

  const save = async () => {
    setBusy(true);
    try {
      const { form: _oldForm, ...previous } = ((scenario?.config || {}) as Record<string, any>);
      const forms = [...(datasetEnabled ? ["dataset"] : []), ...(agentEnabled ? ["agent"] : [])];
      const config = {
        ...previous,
        engine: "capacity_framework", scenario_type: "llm_capacity", forms, model,
        workloads: { dataset: { input_tokens: Number(inputTokens), output_tokens: Number(outputTokens) } },
        base_url: baseUrl, api_key: apiKey, expected_hostname: hostname,
        credential_env: "MODEL_GATEWAY_API_KEY", scan_description: schedule.trim(),
        scan: { start_concurrency: Number(start), step: Number(step), end_concurrency: Number(end),
          discard_s: Number(discard), measure_s: Number(measure), cooldown_s: 30, terminal_grace_s: 1800 },
        concurrency_guard: previous.concurrency_guard || { total_limit: 1024, per_key_limit: 544, key_count: 1 },
        execution: previous.execution || { slo_stop_policy: "observe_and_continue", request_timeout_s: 1800, connect_timeout_s: 30 },
      };
      const description = "capacity_framework 自治产能扫描；DATASET/AGENT 分别保存 plan、SQLite 和报告。首次生产执行前必须配置与本次 plan 绑定的真实 usage 校准。";
      if (scenario) await updatePerfScenario(projectId, scenario.id, { name, category: "llm", config, description });
      else await createPerfScenario(projectId, { name, category: "llm", config, description });
      toast.success("产能极限场景已保存");
      onOpenChange(false);
      onSaved();
    } catch (error) { toast.error((error as Error).message); }
    finally { setBusy(false); }
  };

  const preview = schedule.trim() ? schedulePreview(schedule, Number(end)) : null;
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-3xl overflow-y-auto max-h-[90vh]">
      <DialogHeader><DialogTitle>{scenario ? "编辑产能极限场景" : "新增产能极限场景"}</DialogTitle>
        <DialogDescription>两个形态可单选或双选；双选时按顺序独立测量并保存各自的原始证据。</DialogDescription></DialogHeader>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div className="sm:col-span-2"><Label>场景名称</Label><Input value={name} onChange={e => setName(e.target.value)} /></div>
        <div className="rounded-lg border p-3"><Label>DATASET 负载</Label>
          <Select value={datasetEnabled ? "enabled" : "disabled"} onValueChange={v => setDatasetEnabled(v === "enabled")}>
            <SelectTrigger className="mt-2"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="disabled">不执行 DATASET</SelectItem><SelectItem value="enabled">执行 DATASET 单请求负载</SelectItem></SelectContent></Select>
          {datasetEnabled && <div className="mt-3 grid grid-cols-2 gap-2"><div><Label>输入 token</Label><Input type="number" min="1" value={inputTokens} onChange={e => setInputTokens(e.target.value)} /></div>
            <div><Label>输出 token</Label><Input type="number" min="1" value={outputTokens} onChange={e => setOutputTokens(e.target.value)} /></div></div>}
        </div>
        <div className="rounded-lg border p-3"><Label>AGENT 负载</Label>
          <Select value={agentEnabled ? "enabled" : "disabled"} onValueChange={v => setAgentEnabled(v === "enabled")}>
            <SelectTrigger className="mt-2"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="disabled">不执行 AGENT</SelectItem><SelectItem value="enabled">执行 AGENT 五轮合成工具上下文</SelectItem></SelectContent></Select>
          <p className="mt-3 text-xs leading-5 text-muted-foreground">AGENT 是模型请求形态，不是重新启用已下线的智能体性能模块；不执行真实业务工具。</p>
        </div>
        <div><Label>模型 ID（大小写敏感）</Label><Input value={model} onChange={e => setModel(e.target.value)} placeholder="例如 Kimi-K3" /></div>
        <div><Label>OpenAI 兼容根地址</Label><Input value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="http://主机:端口/v1" /></div>
        <div><Label>模型网关 API Key</Label><Input type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder="仅经远端内存环境注入" /></div>
        <div><Label>压测机真实 hostname</Label><Input value={hostname} onChange={e => setHostname(e.target.value)} placeholder="压测机 hostname 的实际值" /></div>
        <div><Label>起始并发</Label><Input type="number" value={start} onChange={e => setStart(e.target.value)} /></div>
        <div><Label>步进（32 的倍数）</Label><Input type="number" value={step} onChange={e => setStep(e.target.value)} /></div>
        <div><Label>最高计划边界</Label><Input type="number" value={end} onChange={e => setEnd(e.target.value)} /></div>
        <div className="grid grid-cols-2 gap-2"><div><Label>每档剔除秒数</Label><Input type="number" min="1" value={discard} onChange={e => setDiscard(e.target.value)} /></div><div><Label>有效测量秒数</Label><Input type="number" min="1" value={measure} onChange={e => setMeasure(e.target.value)} /></div></div>
        <div className="sm:col-span-2"><Label>自然语言阶梯需求（留空则使用上面的等差阶梯）</Label>
          <Textarea value={schedule} onChange={e => setSchedule(e.target.value)} rows={3} placeholder="例如：从1并发开始，1、2、4、8、16、32、64、128以后步进32，直到544（此时上方起始=1，最高=544）" />
          <p className="mt-1 text-xs text-muted-foreground">阶梯前半段需要逐项列全；步进和结束值必须能精确到达，不自动猜测或截断。保存时后端再次校验。</p>
          {preview && <div className="mt-2 rounded bg-muted p-2 text-xs leading-5">将执行：{preview.join(" → ")}{preview[preview.length - 1] !== Number(end) && <span className="ml-2 text-destructive">（不能与最高边界精确衔接）</span>}</div>}
        </div>
      </div>
      <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm leading-6 text-amber-950">真实 usage 校准仍须与每个形态的本次不可变 plan 一一对应。默认剔除 180 秒、测量 1800 秒都可以在上方自行调整。</div>
      <DialogFooter><Button variant="outline" onClick={() => onOpenChange(false)}>取消</Button><Button disabled={busy || (!datasetEnabled && !agentEnabled)} onClick={save}>{busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}保存场景</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
