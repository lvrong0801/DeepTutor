"use client";

import * as React from "react";
import { Loader2, Pencil, Plus, Trash2, Settings2, Check, X } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/features/testlab/legacy/components/ui/select";
import {
  createLlmEnvProfile,
  deleteLlmEnvProfile,
  listLlmEnvProfiles,
  updateLlmEnvProfile,
  type LlmEnvProfile,
  type LlmEnvProfilePayload,
} from "@/features/testlab/legacy/lib/api/llm-env-profiles";
import { toast } from "sonner";

interface Props {
  projectId: string;
  value: string; // "" = 不引用档案(自定义三件套)
  onChange: (profileId: string) => void;
  /** 父表单打开(open)时刷新列表 */
  active: boolean;
}

const EMPTY_DRAFT: LlmEnvProfilePayload = {
  name: "",
  base_url: "",
  model: "",
  api_key: "",
  description: "",
};

export function EnvProfileField({ projectId, value, onChange, active }: Props) {
  const [profiles, setProfiles] = React.useState<LlmEnvProfile[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [managerOpen, setManagerOpen] = React.useState(false);
  const [draft, setDraft] = React.useState<LlmEnvProfilePayload>(EMPTY_DRAFT);
  const [editingId, setEditingId] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const res = await listLlmEnvProfiles(projectId);
      setProfiles(res.items);
    } catch {
      setProfiles([]);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  React.useEffect(() => {
    if (active) load();
  }, [active, load]);

  const startEdit = (p: LlmEnvProfile) => {
    setEditingId(p.id);
    setDraft({ name: p.name, base_url: p.base_url, model: p.model, api_key: p.api_key, description: p.description ?? "" });
  };
  const resetDraft = () => {
    setEditingId(null);
    setDraft(EMPTY_DRAFT);
  };

  const save = async () => {
    if (!draft.name.trim() || !draft.base_url.trim() || !draft.model.trim() || !draft.api_key.trim()) {
      toast.error("名称 / Base URL / 模型 / API Key 均必填");
      return;
    }
    setBusy(true);
    try {
      if (editingId) {
        await updateLlmEnvProfile(projectId, editingId, draft);
        toast.success("档案已更新");
      } else {
        const created = await createLlmEnvProfile(projectId, draft);
        toast.success(`档案 ${created.identifier} 已创建`);
        onChange(created.id);
      }
      resetDraft();
      await load();
    } catch (e) {
      toast.error("保存失败: " + (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async (p: LlmEnvProfile) => {
    setBusy(true);
    try {
      await deleteLlmEnvProfile(projectId, p.id);
      toast.success(`档案 ${p.identifier} 已删除`);
      if (value === p.id) onChange("");
      await load();
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-1.5">
      <Label>环境档案</Label>
      <div className="flex gap-1.5">
        <Select value={value || "__none__"} onValueChange={(v) => onChange(v === "__none__" ? "" : v)}>
          <SelectTrigger>
            <SelectValue placeholder={loading ? "加载中…" : "不引用档案(自定义)"} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="__none__">不引用档案(自定义 base_url/model/key)</SelectItem>
            {profiles.map((p) => (
              <SelectItem key={p.id} value={p.id}>
                {p.identifier} · {p.name}({p.base_url} · {p.model})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button type="button" variant="outline" onClick={() => { resetDraft(); setManagerOpen(true); }}>
          <Settings2 className="mr-1 h-3.5 w-3.5" />
          管理
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        引用档案后 base_url/model/API Key 以档案为准,避免各场景各自留存导致错环境凭证
      </p>

      <Dialog open={managerOpen} onOpenChange={setManagerOpen}>
        <DialogContent className="max-w-2xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>LLM 环境凭证档案</DialogTitle>
            <DialogDescription>
              base_url + model + API Key 绑成一套凭证;场景仅引用,不在场景里留钥匙
            </DialogDescription>
          </DialogHeader>

          {/* 新建/编辑行 */}
          <div className="space-y-2 rounded-md border p-3">
            <div className="text-xs font-medium text-muted-foreground">
              {editingId ? "编辑档案(API Key 显示为遮蔽值,不改动保持原样)" : "新建档案"}
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Input placeholder="名称,如 B300-50021" value={draft.name}
                     onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
              <Input placeholder="模型,如 kimi-k3" value={draft.model}
                     onChange={(e) => setDraft({ ...draft, model: e.target.value })} />
              <Input placeholder="Base URL,如 http://host:port/v1" value={draft.base_url}
                     onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
              <Input placeholder="API Key" value={draft.api_key}
                     type={editingId ? "text" : "password"} autoComplete="new-password"
                     onChange={(e) => setDraft({ ...draft, api_key: e.target.value })} />
            </div>
            <div className="flex justify-end gap-1.5">
              {editingId && (
                <Button size="sm" variant="ghost" onClick={resetDraft}>
                  <X className="mr-1 h-3.5 w-3.5" />取消
                </Button>
              )}
              <Button size="sm" onClick={save} disabled={busy}>
                {busy ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                       : editingId ? <Check className="mr-1 h-3.5 w-3.5" />
                                   : <Plus className="mr-1 h-3.5 w-3.5" />}
                {editingId ? "保存" : "创建"}
              </Button>
            </div>
          </div>

          {/* 档案列表 */}
          <div className="space-y-1.5">
            {profiles.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">暂无档案,先在上方新建</p>
            ) : (
              profiles.map((p) => (
                <div key={p.id} className="flex items-center gap-2 rounded-md border px-3 py-2">
                  <span className="font-mono text-xs text-muted-foreground">{p.identifier}</span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium">{p.name}</div>
                    <div className="truncate font-mono text-xs text-muted-foreground">
                      {p.base_url} · {p.model} · {p.api_key}
                    </div>
                  </div>
                  {value === p.id && (
                    <span className="text-xs text-green-600">当前场景引用中</span>
                  )}
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => startEdit(p)}>
                    <Pencil className="h-3.5 w-3.5" />
                  </Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => remove(p)}>
                    <Trash2 className="h-3.5 w-3.5 text-rose-500" />
                  </Button>
                </div>
              ))
            )}
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setManagerOpen(false)}>关闭</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
