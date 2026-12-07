"use client";

import * as React from "react";
import { Eye, EyeOff, Loader2, Pencil, Plus, Server, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter,
  DialogHeader, DialogTitle, DialogTrigger,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import {
  createPerfWorker, deletePerfWorker, listPerfWorkers,
  testPerfWorker, updatePerfWorker, type PerfWorker, type PerfWorkerRuntime,
} from "@/features/testlab/legacy/lib/api/perf-workers";

const EMPTY_FORM = { name: "", host: "", username: "root", password: "" };
export function PressureHostManager({ projectId, onChanged }: { projectId: string; onChanged: () => void }) {
  const [open, setOpen] = React.useState(false);
  const [items, setItems] = React.useState<PerfWorker[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [editing, setEditing] = React.useState<PerfWorker | null>(null);
  const [form, setForm] = React.useState(EMPTY_FORM);
  const [formOpen, setFormOpen] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [deleting, setDeleting] = React.useState<PerfWorker | null>(null);
  const [busy, setBusy] = React.useState("");
  const [showPassword, setShowPassword] = React.useState(false);
  const [runtime, setRuntime] = React.useState<Record<string, PerfWorkerRuntime>>({});

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const result = await listPerfWorkers(projectId);
      setItems(result.items);
      onChanged();
    } catch (error) { toast.error(`加载压测机失败：${(error as Error).message}`); }
    finally { setLoading(false); }
  }, [projectId, onChanged]);

  React.useEffect(() => { if (open) void load(); }, [open, load]);

  const update = (key: keyof typeof EMPTY_FORM, value: string) => {
    setForm(prev => ({ ...prev, [key]: value }));
  };
  const openForm = (worker?: PerfWorker) => {
    setEditing(worker || null);
    setForm(worker ? {
      name: worker.name, host: worker.host,
      username: worker.username || "root", password: "",
    } : EMPTY_FORM);
    setFormOpen(true);
  };
  const value = (key: keyof typeof EMPTY_FORM) => form[key] || undefined;
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!form.name.trim() || !form.host.trim()) { toast.error("名称和地址不能为空"); return; }
    if (!editing && !form.password) { toast.error("请输入 SSH 密码"); return; }
    const payload = {
      name: form.name.trim(), host: form.host.trim(), port: 22,
      username: form.username.trim() || "root", password: value("password"),
    };
    setSaving(true);
    try {
      if (editing) await updatePerfWorker(projectId, editing.id, payload);
      else await createPerfWorker(projectId, payload);
      toast.success(editing ? "压测机已更新" : "压测机已添加");
      setFormOpen(false);
      await load();
    } catch (error) { toast.error(`保存失败：${(error as Error).message}`); }
    finally { setSaving(false); }
  };
  const test = async (worker: PerfWorker) => {
    setBusy(worker.id);
    try {
      const result = await testPerfWorker(projectId, worker.id);
      setRuntime(previous => ({ ...previous, [worker.id]: result }));
      if (result.success) toast.success(result.message);
      else toast.error(result.message);
    } catch (error) { toast.error(`运行环境检查失败：${(error as Error).message}`); }
    finally { setBusy(""); }
  };
  const remove = async () => {
    if (!deleting) return;
    setBusy(deleting.id);
    try {
      await deletePerfWorker(projectId, deleting.id);
      toast.success(`压测机「${deleting.name}」已移除，历史运行快照仍保留`);
      setDeleting(null);
      await load();
    } catch (error) { toast.error(`删除失败：${(error as Error).message}`); }
    finally { setBusy(""); }
  };

  return <>
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" title="管理压测机，执行前需要显式选择">
          <Server className="mr-1.5 h-4 w-4" />压测机
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>压测机管理</DialogTitle>
          <DialogDescription>认证信息不会回显。每台机器都可检测 SSH 及 EvalScope、pytest、Locust 运行环境，执行压测脚本前需要选择就绪的机器。</DialogDescription>
        </DialogHeader>
        <div className="flex items-center justify-between">
          <span className="text-sm text-muted-foreground">{loading ? "加载中…" : `共 ${items.length} 台压测机`}</span>
          <Button type="button" size="sm" onClick={() => openForm()}><Plus className="h-4 w-4" />添加压测机</Button>
        </div>
        <div className="max-h-[55vh] space-y-2 overflow-y-auto">
          {items.length === 0 && !loading ? <p className="rounded-md border border-dashed p-5 text-center text-sm text-muted-foreground">尚未配置压测机。请先添加 SSH 主机与有效凭据。</p> : items.map(worker => (
            <div key={worker.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3">
              <div className="min-w-0"><div className="flex items-center gap-2"><span className="font-medium">{worker.name}</span><Badge variant="outline">SSH</Badge></div>
                <div className="mt-1 text-sm text-muted-foreground">{worker.username}@{worker.host}:{worker.port} · {worker.identifier}</div>
              </div>
              <div className="flex items-center gap-1">
                <Button type="button" variant="ghost" size="sm" disabled={Boolean(busy)} onClick={() => void test(worker)}>{busy === worker.id ? <Loader2 className="h-4 w-4 animate-spin" /> : null}检测运行环境</Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => openForm(worker)} aria-label={`编辑${worker.name}`}><Pencil className="h-4 w-4" /></Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => setDeleting(worker)} aria-label={`删除${worker.name}`}><Trash2 className="h-4 w-4 text-red-500" /></Button>
              </div>
              {runtime[worker.id] ? <div className="w-full border-t pt-2 text-sm">
                <p className="mb-2 text-muted-foreground">{runtime[worker.id].message}</p>
                {(["llm", "business"] as const).map(category => {
                  const check = runtime[worker.id].dependencies?.[category];
                  return <div key={category} className="mt-1 flex flex-wrap items-center gap-2">
                    <span>{category === "llm" ? "大模型性能（EvalScope）" : "业务性能（pytest / Locust）"}</span>
                    <Badge variant="outline">{check?.available ? "就绪" : "未就绪"}</Badge>
                    {check?.error ? <span className="break-all text-xs text-red-500">{check.error}</span> : null}
                  </div>;
                })}
                <p className="mt-2 break-all text-xs text-muted-foreground">{runtime[worker.id].python_executable}</p>
              </div> : null}
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
    <Dialog open={formOpen} onOpenChange={setFormOpen}>
      <DialogContent>
        <DialogHeader><DialogTitle>{editing ? "编辑压测机" : "添加压测机"}</DialogTitle>
          <DialogDescription>填写名称、IP、用户名和密码，SSH 使用默认 22 端口。检测只导入执行依赖，不发起模型生成请求或业务压测。</DialogDescription></DialogHeader>
        <form id="pressure-host-form" onSubmit={save} className="space-y-3">
          <div className="space-y-1"><label className="text-sm" htmlFor="worker-name">名称 *</label><Input id="worker-name" required value={form.name} onChange={event => update("name", event.target.value)} placeholder="如：算力压测机-01" /></div>
          <div className="space-y-1"><label className="text-sm" htmlFor="worker-host">IP *</label><Input id="worker-host" required value={form.host} onChange={event => update("host", event.target.value)} placeholder="10.0.0.12" /></div>
          <div className="space-y-1"><label className="text-sm" htmlFor="worker-user">用户名 *</label><Input id="worker-user" required value={form.username} onChange={event => update("username", event.target.value)} /></div>
          <div className="space-y-1"><label className="text-sm" htmlFor="worker-password">密码{editing ? "（留空则保留）" : " *"}</label>
            <div className="relative"><Input id="worker-password" type={showPassword ? "text" : "password"} autoComplete="new-password" className="pr-10" value={form.password} onChange={event => update("password", event.target.value)} />
              <button type="button" className="absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground" onClick={() => setShowPassword(prev => !prev)} aria-label={showPassword ? "隐藏密码" : "显示密码"} title={showPassword ? "隐藏密码" : "显示密码"}>
                {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>
        </form>
        <DialogFooter><Button type="button" variant="outline" onClick={() => setFormOpen(false)}>取消</Button><Button form="pressure-host-form" disabled={saving}>{saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}保存</Button></DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog open={Boolean(deleting)} onOpenChange={value => { if (!value) setDeleting(null); }}>
      <DialogContent><DialogHeader><DialogTitle>删除压测机</DialogTitle><DialogDescription>确认移除「{deleting?.name}」？活动运行将禁止删除，历史运行保留机器快照而非凭据。</DialogDescription></DialogHeader>
        <DialogFooter><Button type="button" variant="outline" onClick={() => setDeleting(null)}>取消</Button><Button type="button" variant="destructive" onClick={() => void remove()} disabled={Boolean(busy)}>确认删除</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </>;
}
