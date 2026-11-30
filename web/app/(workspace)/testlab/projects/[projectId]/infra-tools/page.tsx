"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  Wrench,
  Plus,
  Loader2,
  RefreshCw,
  Database,
  Server,
  Pencil,
  Trash2,
  Zap,
  MessageSquare,
} from "lucide-react";
import type { Assistant } from "@langchain/langgraph-sdk";
import { useAIChatPanel } from "@/features/testlab/legacy/providers/AIChatPanelProvider";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import {
  createInfraTarget,
  deleteInfraTarget,
  listInfraTargets,
  testInfraTarget,
  updateInfraTarget,
  type InfraTarget,
  type InfraTargetKind,
  type InfraTargetPayload,
} from "@/features/testlab/legacy/lib/api/infra-tools";
import { toast } from "sonner";

const KIND_META: Record<InfraTargetKind, { label: string; icon: typeof Database; hint: string }> = {
  postgres: { label: "PostgreSQL", icon: Database, hint: "host/端口5432/库名/账号密码" },
  mysql: { label: "MySQL", icon: Database, hint: "host/端口3306/库名/账号密码" },
  sqlite: { label: "SQLite", icon: Database, hint: "文件绝对路径(drive 为 database 字段)" },
  ssh: { label: "SSH 服务器", icon: Server, hint: "host/端口22/用户名+密码或私钥路径" },
};

const EMPTY_FORM = {
  name: "",
  kind: "postgres" as InfraTargetKind,
  host: "",
  port: "",
  database: "",
  username: "",
  password: "",
  ssh_key_path: "",
  allow_write: false,
  description: "",
  // SSH 隧道支持
  ssh_tunnel_host: "",
  ssh_tunnel_port: "",
  ssh_tunnel_username: "",
  ssh_tunnel_password: "",
};

export default function InfraToolsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const [items, setItems] = React.useState<InfraTarget[]>([]);
  const [loading, setLoading] = React.useState(true);
  const { openChat } = useAIChatPanel();
  const buildAssistant = React.useCallback((infraTargetId?: string): Assistant => ({
    assistant_id: "infra_agent",
    graph_id: "infra_agent",
    config: {
      configurable: {
        project_identifier: projectId,
        folder_id: "",
        ...(infraTargetId ? { infra_target_id: infraTargetId } : {}),
      },
    },
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    metadata: {},
    version: 1,
    name: "工具库 AI 助手",
    context: {},
  }), [projectId]);

  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<InfraTarget | null>(null);
  const [form, setForm] = React.useState(EMPTY_FORM);
  const [saving, setSaving] = React.useState(false);
  const [testingId, setTestingId] = React.useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<InfraTarget | null>(null);
  const [deleteBusy, setDeleteBusy] = React.useState(false);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const r = await listInfraTargets(projectId);
      setItems(r.items);
    } catch (e) {
      toast.error("加载工具库失败: " + (e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  React.useEffect(() => {
    load();
  }, [load]);

  const set = (k: keyof typeof EMPTY_FORM, v: string | boolean) =>
    setForm((f) => ({ ...f, [k]: v }));

  const openNew = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setDialogOpen(true);
  };

  const openEdit = (t: InfraTarget) => {
    setEditing(t);
    setForm({
      name: t.name,
      kind: t.kind,
      host: t.host ?? "",
      port: t.port != null ? String(t.port) : "",
      database: t.database ?? "",
      username: t.username ?? "",
      password: t.password ?? "",
      ssh_key_path: t.ssh_key_path ?? "",
      allow_write: t.allow_write,
      description: t.description ?? "",
      ssh_tunnel_host: t.ssh_tunnel_host ?? "",
      ssh_tunnel_port: t.ssh_tunnel_port != null ? String(t.ssh_tunnel_port) : "",
      ssh_tunnel_username: t.ssh_tunnel_username ?? "",
      ssh_tunnel_password: t.ssh_tunnel_password ?? "",
    });
    setDialogOpen(true);
  };

  const save = async () => {
    const target: InfraTargetPayload = {
      name: form.name.trim(),
      kind: form.kind,
      host: form.host.trim() || undefined,
      port: form.port.trim() ? parseInt(form.port.trim(), 10) : undefined,
      database: form.database.trim() || undefined,
      username: form.username.trim() || undefined,
      password: form.password || undefined,
      ssh_key_path: form.ssh_key_path.trim() || undefined,
      allow_write: form.allow_write,
      description: form.description.trim() || undefined,
      ssh_tunnel_host: form.ssh_tunnel_host.trim() || undefined,
      ssh_tunnel_port: form.ssh_tunnel_port.trim() ? parseInt(form.ssh_tunnel_port.trim(), 10) : undefined,
      ssh_tunnel_username: form.ssh_tunnel_username.trim() || undefined,
      ssh_tunnel_password: form.ssh_tunnel_password || undefined,
    };
    if (!target.name) {
      toast.error("请输入目标名");
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await updateInfraTarget(projectId, editing.id, target);
        toast.success(`目标「${target.name}」已更新`);
      } else {
        const created = await createInfraTarget(projectId, target);
        toast.success(`目标 ${created.identifier}「${created.name}」已创建`);
      }
      setDialogOpen(false);
      load();
    } catch (e) {
      toast.error("保存失败: " + (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (t: InfraTarget) => {
    setTestingId(t.id);
    try {
      const r = await testInfraTarget(projectId, t.id);
      if (r.success) {
        toast.success(`${t.name} 连通 OK(${r.latency_ms}ms): ${r.message}`);
      } else {
        toast.error(`${t.name} 连接失败(${r.latency_ms}ms): ${r.message}`);
      }
    } catch (e) {
      toast.error("连接测试失败: " + (e as Error).message);
    } finally {
      setTestingId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    try {
      await deleteInfraTarget(projectId, deleteTarget.id);
      toast.success(`目标 ${deleteTarget.identifier} 已删除`);
      setDeleteTarget(null);
      load();
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setDeleteBusy(false);
    }
  };

  const meta = KIND_META[form.kind];

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold flex items-center gap-2">
            <Wrench className="h-5 w-5 text-amber-500" />
            工具库
          </h2>
          <p className="text-sm text-muted-foreground">
            注册项目内的数据库与 SSH 服务器;任意 agent 可按名调用(list_infra_targets /
            run_sql_query / run_ssh_command)。写权限由每个目标的 allow_write 开关控制
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={load}>
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
          <Button onClick={openNew}>
            <Plus className="mr-1.5 h-4 w-4" />
            新建目标
          </Button>
          <Button
            variant="outline"
            onClick={() =>
              openChat("infra-tools", buildAssistant(), "工具库 AI 助手", () => load(), undefined, "split")
            }
          >
            <MessageSquare className="mr-1.5 h-4 w-4" />
            AI 助手
          </Button>
        </div>
      </div>

      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      ) : items.length === 0 ? (
        <div className="text-center py-16 border-2 border-dashed rounded-lg bg-muted/10 text-muted-foreground">
          <Wrench className="h-12 w-12 mx-auto mb-3 opacity-60" />
          <p className="text-sm">还没有注册资源——点右上角「新建目标」加第一个数据库或服务器</p>
        </div>
      ) : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {items.map((t) => {
            const M = KIND_META[t.kind];
            return (
              <div key={t.id} className="rounded-lg border bg-card p-4 space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex items-center gap-2">
                    <M.icon className="h-4 w-4 shrink-0 text-amber-500" />
                    <span className="truncate font-medium">{t.name}</span>
                    <Badge variant="outline" className="shrink-0 text-xs font-mono">
                      {t.identifier}
                    </Badge>
                  </div>
                  <Badge className={t.allow_write ? "bg-rose-100 text-rose-700" : "bg-green-100 text-green-700"}>
                    {t.allow_write ? "可写" : "只读"}
                  </Badge>
                </div>
                <div className="font-mono text-xs text-muted-foreground truncate" title={`${t.host ?? t.database ?? ""}`}>
                  {M.label}
                  {t.host && ` · ${t.host}${t.port ? `:${t.port}` : ""}`}
                  {t.database && ` · ${t.database}`}
                  {t.username && ` · ${t.username}`}
                </div>
                {t.description && (
                  <p className="text-xs text-muted-foreground line-clamp-2">{t.description}</p>
                )}
                <div className="flex items-center gap-1.5 pt-1">
                  <Button size="sm" variant="outline" disabled={testingId !== null} onClick={() => handleTest(t)}>
                    {testingId === t.id ? (
                      <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Zap className="mr-1 h-3.5 w-3.5" />
                    )}
                    测试
                  </Button>
                  {t.kind === "sqlite" && !t.allow_write && (
                    <Button size="sm" variant="outline" onClick={() => openChat(
                      "infra-tools", buildAssistant(t.id), "工具库 AI 助手", () => load(),
                      `请只查询已选择的 SQLite 目标 ${t.name}，只使用 SELECT/EXPLAIN 和 write=false，不得写入或更换目标。先列出可用表，再给出可由用户确认的查询。`, "split",
                    )}>
                      <MessageSquare className="mr-1 h-3.5 w-3.5" />AI 查询
                    </Button>
                  )}
                  <Button size="sm" variant="ghost" onClick={() => openEdit(t)}>
                    <Pencil className="h-3.5 w-3.5" />
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setDeleteTarget(t)}>
                    <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle>{editing ? "编辑目标" : "新建目标"}</DialogTitle>
            <DialogDescription>{meta.hint}</DialogDescription>
          </DialogHeader>

          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label>目标名</Label>
                <Input
                  value={form.name}
                  onChange={(e) => set("name", e.target.value)}
                  placeholder="如 b300-ops-pg / llm-node-1"
                />
              </div>
              <div className="space-y-1.5">
                <Label>类型</Label>
                <Select
                  value={form.kind}
                  onValueChange={(v) => set("kind", v as InfraTargetKind)}
                  disabled={!!editing}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(KIND_META).map(([k, m]) => (
                      <SelectItem key={k} value={k}>
                        {m.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            {form.kind !== "sqlite" && (
              <div className="grid grid-cols-[2fr_1fr] gap-3">
                <div className="space-y-1.5">
                  <Label>host</Label>
                  <Input value={form.host} onChange={(e) => set("host", e.target.value)}
                         placeholder="10.99.134.35" />
                </div>
                <div className="space-y-1.5">
                  <Label>端口</Label>
                  <Input value={form.port} onChange={(e) => set("port", e.target.value)}
                         placeholder={form.kind === "postgres" ? "5432" : form.kind === "mysql" ? "3306" : "22"} />
                </div>
              </div>
            )}

            {form.kind !== "ssh" && (
              <div className="grid grid-cols-3 gap-3">
                <div className="space-y-1.5 col-span-2">
                  <Label>{form.kind === "sqlite" ? "数据库文件路径" : "库名"}</Label>
                  <Input value={form.database} onChange={(e) => set("database", e.target.value)}
                         placeholder={form.kind === "sqlite" ? "D:/data/db.sqlite" : "mydb"} />
                </div>
              </div>
            )}
            {form.kind !== "sqlite" && (
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label>用户名</Label>
                  <Input value={form.username} onChange={(e) => set("username", e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label>密码{editing ? "(遮蔽回显,不动即不改)" : ""}</Label>
                  <Input value={form.password} onChange={(e) => set("password", e.target.value)}
                         type="password" autoComplete="new-password" />
                </div>
              </div>
            )}

            {form.kind === "ssh" && (
              <div className="space-y-1.5">
                <Label>私钥路径(优先;留空用密码)</Label>
                <Input value={form.ssh_key_path} onChange={(e) => set("ssh_key_path", e.target.value)}
                       placeholder="D:/keys/id_ed25519" />
              </div>
            )}

            {/* SSH 隧道配置 */}
            {form.kind !== "sqlite" && form.kind !== "ssh" && (
              <div className="rounded-md border p-3 space-y-3 bg-muted/20">
                <div className="text-sm font-medium flex items-center gap-2">
                  <Server className="h-4 w-4 text-amber-500" />
                  SSH 隧道(可选,数据库在内网时通过跳板机访问)
                </div>
                <div className="grid grid-cols-[2fr_1fr] gap-3">
                  <div className="space-y-1.5">
                    <Label>跳板机地址</Label>
                    <Input value={form.ssh_tunnel_host} onChange={(e) => set("ssh_tunnel_host", e.target.value)}
                           placeholder="10.99.135.249" />
                  </div>
                  <div className="space-y-1.5">
                    <Label>端口</Label>
                    <Input value={form.ssh_tunnel_port} onChange={(e) => set("ssh_tunnel_port", e.target.value)}
                           placeholder="22" />
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1.5">
                    <Label>跳板机用户名</Label>
                    <Input value={form.ssh_tunnel_username} onChange={(e) => set("ssh_tunnel_username", e.target.value)}
                           placeholder="root" />
                  </div>
                  <div className="space-y-1.5">
                    <Label>跳板机密码{editing ? "(遮蔽回显,不动即不改)" : ""}</Label>
                    <Input value={form.ssh_tunnel_password} onChange={(e) => set("ssh_tunnel_password", e.target.value)}
                           type="password" autoComplete="new-password" />
                  </div>
                </div>
              </div>
            )}

            <div className="space-y-1.5">
              <Label>描述(可选)</Label>
              <Input value={form.description} onChange={(e) => set("description", e.target.value)} />
            </div>

            <div className="flex items-center justify-between rounded-md border p-3">
              <div>
                <div className="text-sm font-medium">允许写操作(allow_write)</div>
                <p className="text-xs text-muted-foreground">
                  开启后:SQL DML/DDL 与任意 SSH 命令放行;关闭:agent 只能只读(SELECT/白名单命令)
                </p>
              </div>
              <Switch checked={form.allow_write} onCheckedChange={(v) => set("allow_write", v)} />
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)} disabled={saving}>
              取消
            </Button>
            <Button onClick={save} disabled={saving}>
              {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              {editing ? "保存" : "创建"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={!!deleteTarget}
        onOpenChange={(v) => { if (!v) setDeleteTarget(null); }}
        title="删除目标"
        description={deleteTarget ? `删除目标「${deleteTarget.name}」?agent 将无法再调用它。` : undefined}
        targetLabel={deleteTarget?.name}
        onConfirm={handleConfirmDelete}
        busy={deleteBusy}
      />
    </div>
  );
}
