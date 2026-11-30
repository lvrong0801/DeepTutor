"use client";

import * as React from "react";
import {
  CheckCircle2, Loader2, LogIn, Plus, Settings2, Trash2, AlertCircle, RefreshCw,
} from "lucide-react";
import {
  getGrafanaStatus,
  postGrafanaLogin,
  getGrafanaConfig,
  deleteGrafanaConfig,
  type GrafanaStatus,
  type GrafanaConfigItem,
} from "@/features/testlab/legacy/lib/api/grafana";
import { GRAFANA_BASE } from "@/lib/grafana-dashboards";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { toast } from "sonner";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 登录/切换/删除后回调,让外层 iframe 刷新 */
  onAuthChange?: (ok: boolean) => void;
}

/**
 * 右上角"Grafana 配置"对话框:
 * - 列出已保存配置(点哪条 = 切换并登录,关掉对话框直出大屏)
 * - 新建配置(base/user/pass, 保存即登录)
 * - 删除配置
 */
export function GrafanaConfigDialog({ open, onOpenChange, onAuthChange }: Props) {
  const [status, setStatus] = React.useState<GrafanaStatus | null>(null);
  const [cfgItems, setCfgItems] = React.useState<GrafanaConfigItem[]>([]);
  const [activeBase, setActiveBase] = React.useState<string>("");
  const [loadingStatus, setLoadingStatus] = React.useState(true);
  const [busy, setBusy] = React.useState<"login" | "save" | "delete" | null>(null);
  const [deletingBase, setDeletingBase] = React.useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<GrafanaConfigItem | null>(null);
  const [showNewForm, setShowNewForm] = React.useState(false);
  // 已保存配置中正在被重输密码登录的那一条
  const [loginPassFor, setLoginPassFor] = React.useState<string | null>(null);
  const [loginPass, setLoginPass] = React.useState("");

  // 新建配置表单
  const [formBase, setFormBase] = React.useState("");
  const [formUser, setFormUser] = React.useState("");
  const [formPass, setFormPass] = React.useState("");

  const refreshAll = React.useCallback(async () => {
    setLoadingStatus(true);
    try {
      const [st, cfg] = await Promise.all([getGrafanaStatus(), getGrafanaConfig()]);
      setStatus(st);
      setCfgItems(cfg.items);
      setActiveBase(cfg.active_base || "");
      if (cfg.active_base) setFormBase((prev) => prev || cfg.active_base);
    } catch (e) {
      setStatus({
        ok: false, base: GRAFANA_BASE, online: false,
        authenticated: false, message: (e as Error).message,
      });
    } finally {
      setLoadingStatus(false);
    }
  }, []);

  React.useEffect(() => {
    if (open) refreshAll();
  }, [open, refreshAll]);

  // ============ 已保存配置 → 切换并登录 ============

  const handleUseSaved = async (it: GrafanaConfigItem, password: string) => {
    if (!password) {
      toast.error("请输密码");
      return;
    }
    setBusy("login");
    try {
      const r = await postGrafanaLogin({
        base_url: it.base, username: it.user, password,
      });
      toast.success(`已切换到 ${it.base} (${r.username})`);
      setLoginPassFor(null);
      setLoginPass("");
      await refreshAll();
      onAuthChange?.(true);
      // 用户预期: 切换后关掉弹窗,直接看大屏
      onOpenChange(false);
    } catch (e) {
      toast.error("登录失败: " + (e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setBusy("delete");
    setDeletingBase(deleteTarget.base);
    try {
      await deleteGrafanaConfig(deleteTarget.base);
      toast.success(`已删除 ${deleteTarget.base}`);
      await refreshAll();
      if (deleteTarget.base === activeBase) onAuthChange?.(false);
      setDeleteTarget(null);
    } catch (e) {
      toast.error("删除失败: " + (e as Error).message);
    } finally {
      setBusy(null);
      setDeletingBase(null);
    }
  };

  // ============ 新建配置 → 保存即登录 ============

  const handleNewSave = async () => {
    const base = formBase.trim().replace(/\/+$/, "");
    if (!base || !formUser || !formPass) {
      toast.error("请完整填写地址 / 用户名 / 密码");
      return;
    }
    setBusy("save");
    try {
      const r = await postGrafanaLogin({
        base_url: base, username: formUser, password: formPass,
      });
      toast.success(`已保存并登录 (${r.username})`);
      setFormPass("");
      setShowNewForm(false);
      await refreshAll();
      onAuthChange?.(true);
      onOpenChange(false);
    } catch (e) {
      toast.error("保存并登录失败: " + (e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const authed = !!status?.authenticated;
  const online = !!status?.online;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Settings2 className="h-4 w-4" />
            Grafana 配置
            {authed ? (
              <Badge variant="default" className="bg-emerald-600 text-xs gap-1 ml-2">
                <CheckCircle2 className="h-3 w-3" />
                已登录 {status?.username && `(${status.username})`}
              </Badge>
            ) : (
              <Badge variant="outline" className="border-amber-500 text-amber-600 text-xs ml-2">
                <AlertCircle className="h-3 w-3 mr-1" />
                未登录
              </Badge>
            )}
          </DialogTitle>
          <DialogDescription>
            凭据仅保存在服务器内存,平台重启后清空,届时重新登录即可。
          </DialogDescription>
        </DialogHeader>

        {loadingStatus ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground py-6">
            <Loader2 className="h-4 w-4 animate-spin" /> 检测 Grafana 状态…
          </div>
        ) : (
          <div className="space-y-4 pt-2">
            {/* 已保存配置 */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <div className="text-sm font-medium">已保存配置 ({cfgItems.length})</div>
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 text-xs"
                  onClick={() => setShowNewForm((v) => !v)}
                >
                  <Plus className="h-3 w-3 mr-1" />
                  {showNewForm ? "收起" : "新建配置"}
                </Button>
              </div>

              {cfgItems.length === 0 ? (
                <div className="text-xs text-muted-foreground py-2 border rounded px-3">
                  还没有配置。点右上角「新建配置」填一份即可。
                </div>
              ) : (
                <ul className="space-y-2">
                  {cfgItems.map((it) => (
                    <li
                      key={it.base}
                      className={`rounded border px-3 py-2 text-xs space-y-2 ${
                        it.is_active ? "border-emerald-500/60 bg-emerald-500/5" : "border-border"
                      }`}
                    >
                      <div className="flex items-center gap-2">
                        <div className="flex-1 min-w-0">
                          <div className="font-mono truncate">{it.base}</div>
                          <div className="text-[11px] text-muted-foreground">
                            {it.user ? `用户: ${it.user}` : "未填用户"}
                            {it.is_active && " · 当前使用"}
                          </div>
                        </div>
                        <Button
                          size="sm"
                          variant={it.is_active && authed ? "outline" : "default"}
                          className="h-7 text-xs"
                          onClick={() => setLoginPassFor(loginPassFor === it.base ? null : it.base)}
                          disabled={busy !== null}
                        >
                          <LogIn className="h-3 w-3 mr-1" />
                          {it.is_active && authed ? "重登" : "登录并切换"}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-7 text-xs text-destructive"
                          onClick={() => setDeleteTarget(it)}
                          disabled={busy !== null}
                        >
                          {deletingBase === it.base && busy === "delete" ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <Trash2 className="h-3 w-3" />
                          )}
                        </Button>
                      </div>

                      {/* 内联密码输入(仅当被点开) */}
                      {loginPassFor === it.base && (
                        <div className="flex items-center gap-2 pt-1 border-t">
                          <Input
                            type="password"
                            value={loginPass}
                            onChange={(e) => setLoginPass(e.target.value)}
                            placeholder={`重新输 ${it.user} 密码`}
                            autoFocus
                            className="h-8 text-xs"
                            onKeyDown={(e) => {
                              if (e.key === "Enter") handleUseSaved(it, loginPass);
                              if (e.key === "Escape") { setLoginPassFor(null); setLoginPass(""); }
                            }}
                          />
                          <Button
                            size="sm"
                            className="h-8 text-xs shrink-0"
                            disabled={busy === "login"}
                            onClick={() => handleUseSaved(it, loginPass)}
                          >
                            {busy === "login" ? (
                              <Loader2 className="h-3 w-3 mr-1 animate-spin" />
                            ) : (
                              <LogIn className="h-3 w-3 mr-1" />
                            )}
                            确认
                          </Button>
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* 新建配置(可折叠) */}
            {showNewForm && (
              <div className="space-y-3 border-t pt-3">
                <div className="text-sm font-medium flex items-center gap-1">
                  <Plus className="h-3.5 w-3.5" /> 新建配置
                </div>
                <div className="grid gap-3">
                  <div className="space-y-1">
                    <Label className="text-xs">Grafana 地址</Label>
                    <Input
                      value={formBase}
                      onChange={(e) => setFormBase(e.target.value)}
                      placeholder={GRAFANA_BASE}
                      className="font-mono text-xs"
                      autoComplete="off"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1">
                      <Label className="text-xs">用户名</Label>
                      <Input
                        value={formUser}
                        onChange={(e) => setFormUser(e.target.value)}
                        placeholder="grafana 用户名"
                        autoComplete="username"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-xs">密码</Label>
                      <Input
                        type="password"
                        value={formPass}
                        onChange={(e) => setFormPass(e.target.value)}
                        placeholder="grafana 密码"
                        autoComplete="new-password"
                        onKeyDown={(e) => { if (e.key === "Enter") handleNewSave(); }}
                      />
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    size="sm"
                    onClick={handleNewSave}
                    disabled={busy !== null || !online}
                  >
                    {busy === "save" ? (
                      <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" />
                    ) : (
                      <Plus className="h-3.5 w-3.5 mr-1" />
                    )}
                    保存并登录
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setShowNewForm(false)}
                    disabled={busy !== null}
                  >
                    取消
                  </Button>
                  <span className="text-xs text-muted-foreground ml-auto">
                    凭据不写明文落盘
                  </span>
                </div>
              </div>
            )}

            {/* 状态报告 */}
            {status?.message && !status.ok && (
              <div className="text-xs text-destructive flex items-center gap-1 border-t pt-3">
                <AlertCircle className="h-3 w-3" />
                {status.message}
              </div>
            )}

            <div className="flex items-center justify-end gap-2 border-t pt-3">
              <Button
                size="sm"
                variant="ghost"
                onClick={refreshAll}
                disabled={loadingStatus || busy !== null}
                className="text-xs h-7"
              >
                <RefreshCw className={`h-3 w-3 mr-1 ${loadingStatus ? "animate-spin" : ""}`} />
                刷新状态
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
      <ConfirmDeleteDialog
        open={!!deleteTarget}
        onOpenChange={(v) => { if (!v) setDeleteTarget(null); }}
        title="删除 Grafana 配置"
        description={deleteTarget ? `即将删除配置 "${deleteTarget.base}",该操作不可撤销。` : undefined}
        targetLabel={deleteTarget?.base}
        onConfirm={handleConfirmDelete}
        busy={busy === "delete"}
      />
    </Dialog>
  );
}

export default GrafanaConfigDialog;
