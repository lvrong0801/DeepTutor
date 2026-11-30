"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { toast } from "sonner";
import {
  Users,
  UserPlus,
  Loader2,
  Trash2,
  Crown,
  ShieldCheck,
  RefreshCw,
  Search,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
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
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";
import {
  listUsers,
  listProjectMembers,
  addProjectMember,
  removeProjectMember,
  updateProjectMemberRole,
  createUser as createTestlabUser,
  type AdminUser,
  type ProjectMember,
  type ProjectRole,
} from "@/features/testlab/legacy/lib/api/rbac";
import {
  createUser as createBaseUser,
  deleteUser as deleteBaseUser,
} from "@/lib/admin-api";

const ROLE_META: Record<ProjectRole, { label: string; cls: string; Icon: React.ElementType }> = {
  owner: {
    label: "负责人",
    cls: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
    Icon: Crown,
  },
  member: {
    label: "成员",
    cls: "border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-400",
    Icon: ShieldCheck,
  },
};

export default function ProjectMembersPage() {
  const params = useParams();
  const projectIdentifier = params.projectId as string;
  const { user: currentUser } = useAuth();

  const [members, setMembers] = React.useState<ProjectMember[]>([]);
  const [allUsers, setAllUsers] = React.useState<AdminUser[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [errorBanner, setErrorBanner] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");

  const [addOpen, setAddOpen] = React.useState(false);
  const [removeTarget, setRemoveTarget] = React.useState<ProjectMember | null>(null);
  const [roleBusy, setRoleBusy] = React.useState<string | null>(null);

  const isPlatformAdmin = !!currentUser?.is_admin || currentUser?.role === "admin";
  // owner 视为 can_manage:查我在 members 里的角色
  const myProjectRole = React.useMemo(
    () => members.find((m) => m.user_id === currentUser?.id)?.role,
    [members, currentUser?.id],
  );
  const canManage = isPlatformAdmin || myProjectRole === "owner";

  // ============================================================ load

  const load = React.useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true);
      setErrorBanner(null);
      try {
        const ms = await listProjectMembers(projectIdentifier);
        setMembers(ms);
        // 仅 admin 拉全用户列表(添加对话框用);非 admin 调 admin/users 会 403
        if (isPlatformAdmin) {
          const us = await listUsers(1, 300);
          setAllUsers(us.data ?? []);
        }
      } catch (e) {
        const msg = (e as Error).message;
        setErrorBanner(msg);
        toast.error("加载成员列表失败: " + msg);
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [projectIdentifier, isPlatformAdmin],
  );

  React.useEffect(() => {
    if (!currentUser) return; // AuthProvider 还在装载 /auth/me
    void load();
  }, [load, currentUser]);

  // ============================================================ actions

  const handleRoleChange = async (m: ProjectMember, newRole: ProjectRole) => {
    if (newRole === m.role) return;
    try {
      setRoleBusy(m.user_id);
      await updateProjectMemberRole(projectIdentifier, m.user_id, newRole);
      toast.success(
        `已将 ${m.username ?? m.user_email ?? m.user_id} 调整为「${ROLE_META[newRole].label}」`,
      );
      await load(true);
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setRoleBusy(null);
    }
  };

  const handleRemove = async () => {
    if (!removeTarget) return;
    try {
      await removeProjectMember(projectIdentifier, removeTarget.user_id);
      toast.success(
        `已将 ${removeTarget.username ?? removeTarget.user_email ?? removeTarget.user_id} 移出项目`,
      );
      setRemoveTarget(null);
      await load(true);
    } catch (e) {
      toast.error((e as Error).message);
    }
  };

  // ============================================================ render

  const shown = React.useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return members;
    return members.filter((m) => {
      const hay = [m.username ?? "", m.user_email ?? "", m.user_id, m.role].join(" ").toLowerCase();
      return hay.includes(q);
    });
  }, [members, query]);

  // owner 行排最前,剩余按 created_at 升序
  const sorted = React.useMemo(() => {
    return [...shown].sort((a, b) => {
      if (a.role === "owner" && b.role !== "owner") return -1;
      if (b.role === "owner" && a.role !== "owner") return 1;
      return (a.created_at ?? "").localeCompare(b.created_at ?? "");
    });
  }, [shown]);

  return (
    <div className="space-y-4">
      {/* 头部 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Users className="h-6 w-6 text-indigo-500" />
          <div>
            <h1 className="text-xl font-semibold">项目成员</h1>
            <p className="text-xs text-muted-foreground">
              {projectIdentifier} · 共 {members.length} 人 ·{" "}
              {canManage ? "你可以管理成员" : "只读访问"}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索邮箱 / 用户名"
              className="w-56 pl-8"
            />
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => load()}
            title="刷新列表"
          >
            <RefreshCw className="mr-2 h-4 w-4" />
            刷新
          </Button>
          <Button
            onClick={() => setAddOpen(true)}
            disabled={!canManage}
            title={canManage ? "添加成员" : "仅负责人或平台 admin 可添加"}
          >
            <UserPlus className="mr-2 h-4 w-4" />
            添加成员
          </Button>
        </div>
      </div>

      {errorBanner && (
        <div className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400">
          {errorBanner}
        </div>
      )}

      {/* 列表 */}
      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      ) : sorted.length === 0 ? (
        <div className="rounded-lg border-2 border-dashed py-16 text-center">
          <Users className="mx-auto mb-3 h-12 w-12 text-muted-foreground/40" />
          <p className="font-medium">
            {members.length === 0 ? "还没有成员" : "没有匹配的成员"}
          </p>
          {members.length === 0 && (
            <p className="mt-1 text-sm text-muted-foreground">
              点击右上角「添加成员」把平台的其他用户拉进项目
            </p>
          )}
        </div>
      ) : (
        <div className="divide-y rounded-lg border bg-card">
          {sorted.map((m) => {
            const meta = ROLE_META[m.role] ?? ROLE_META.member;
            const Icon = meta.Icon;
            const isMe = m.user_id === currentUser?.id;
            const roleSwitching = roleBusy === m.user_id;
            return (
              <div
                key={m.id}
                className="flex items-center gap-4 px-4 py-3 hover:bg-muted/30"
              >
                <Icon className={cn("h-5 w-5 shrink-0", m.role === "owner" ? "text-amber-500" : "text-blue-500")} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium">
                      {m.username || m.user_email || m.user_id}
                    </span>
                    {isMe && (
                      <Badge variant="outline" className="text-xs">
                        我
                      </Badge>
                    )}
                    <Badge variant="outline" className={cn("text-xs", meta.cls)}>
                      {meta.label}
                    </Badge>
                  </div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
                    {m.user_email && m.username && <span>{m.user_email}</span>}
                    <span className="font-mono">{m.user_id.slice(0, 8)}…</span>
                    <span>加入于 {m.created_at ? new Date(m.created_at).toLocaleDateString() : "-"}</span>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {canManage && m.role !== "owner" ? (
                    <Select
                      value={m.role}
                      disabled={roleSwitching}
                      onValueChange={(v) => handleRoleChange(m, v as ProjectRole)}
                    >
                      <SelectTrigger className="h-8 w-28">
                        {roleSwitching ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <SelectValue />
                        )}
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="member">成员</SelectItem>
                        {/* owner 角色只能由后端一次一人持有,不开放前端改成 owner;
                            后端 service 层会拒绝双 owner。 */}
                        {/* <SelectItem value="owner">负责人</SelectItem> */}
                      </SelectContent>
                    </Select>
                  ) : null}
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0 text-red-600 hover:text-red-700"
                    title={
                      !canManage
                        ? "仅负责人或平台 admin 可移除"
                        : m.role === "owner"
                          ? "负责人不可移除"
                          : "移除出项目"
                    }
                    disabled={!canManage || m.role === "owner"}
                    onClick={() => setRemoveTarget(m)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* 添加成员对话框 */}
      <AddMemberDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        projectIdentifier={projectIdentifier}
        existingUserIds={new Set(members.map((m) => m.user_id))}
        allUsers={allUsers}
        isPlatformAdmin={isPlatformAdmin}
        onAdded={async () => {
          setAddOpen(false);
          await load(true);
        }}
      />

      {/* 移除确认 */}
      <ConfirmDeleteDialog
        open={!!removeTarget}
        onOpenChange={(o) => !o && setRemoveTarget(null)}
        title="移除项目成员"
        description={
          removeTarget
            ? `将移除「${removeTarget.username ?? removeTarget.user_email ?? removeTarget.user_id}」的项目访问权,该用户在项目内的资源(如测试记录)不会被删除。`
            : undefined
        }
        targetLabel={removeTarget?.username ?? removeTarget?.user_email ?? undefined}
        confirmLabel="确认移除"
        cancelLabel="取消"
        onConfirm={handleRemove}
      />
    </div>
  );
}

// ============================================================ 添加成员对话框

interface AddMemberDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectIdentifier: string;
  existingUserIds: Set<string>;
  allUsers: AdminUser[];
  isPlatformAdmin: boolean;
  onAdded: () => Promise<void>;
}

function AddMemberDialog({
  open,
  onOpenChange,
  projectIdentifier,
  existingUserIds,
  allUsers,
  isPlatformAdmin,
  onAdded,
}: AddMemberDialogProps) {
  // ── 邀请已有用户
  const [userId, setUserId] = React.useState("");
  const [role, setRole] = React.useState<ProjectRole>("member");
  const [candidateQuery, setCandidateQuery] = React.useState("");
  // ── 创建新账号(仅平台 admin 可操作;写同一个账号到基座+testlab,并把 testlab 侧加入当前项目)
  const [mode, setMode] = React.useState<"invite" | "create">("invite");
  const [newUsername, setNewUsername] = React.useState("");
  const [newEmail, setNewEmail] = React.useState("");
  const [newPassword, setNewPassword] = React.useState("");
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (!open) {
      setUserId("");
      setRole("member");
      setCandidateQuery("");
      setMode("invite");
      setNewUsername("");
      setNewEmail("");
      setNewPassword("");
    }
  }, [open]);

  const candidates = React.useMemo(() => {
    const q = candidateQuery.trim().toLowerCase();
    return allUsers
      .filter((u) => !existingUserIds.has(u.id))
      .filter((u) => u.is_active)
      .filter((u) => {
        if (!q) return true;
        const hay = [u.username, u.email, u.id].join(" ").toLowerCase();
        return hay.includes(q);
      })
      .slice(0, 50);
  }, [allUsers, existingUserIds, candidateQuery]);

  const submit = async () => {
    if (mode === "invite") {
      if (!userId) {
        toast.error("请选择一个用户");
        return;
      }
      try {
        setSubmitting(true);
        await addProjectMember(projectIdentifier, userId, role);
        toast.success("成员已加入项目");
        await onAdded();
      } catch (e) {
        toast.error((e as Error).message);
      } finally {
        setSubmitting(false);
      }
      return;
    }

    // mode === "create":新建一份账号,让该用户在 DeepTutor 学习端和 testlab 业务端都能登录,
    // 同时把 testlab 侧写入当前项目的 project_members(用 identifier,不用 UUID)。
    // 只要任何一步失败就回滚基座账号,避免半脏状态。
    const username = newUsername.trim();
    const email = newEmail.trim();
    if (!username) {
      toast.error("请输入用户名");
      return;
    }
    if (!email) {
      toast.error("请输入邮箱");
      return;
    }
    if (newPassword.length < 8) {
      toast.error("密码至少 8 位");
      return;
    }
    try {
      setSubmitting(true);
      try {
        await createBaseUser(username, newPassword, "standard");
      } catch (baseError) {
        throw new Error(
          `基座账号创建失败:${baseError instanceof Error ? baseError.message : String(baseError)}`,
        );
      }
      try {
        await createTestlabUser({
          email,
          username,
          initial_password: newPassword,
          role: "user",
          is_active: true,
          project_identifiers: [projectIdentifier],
        });
      } catch (testlabError) {
        // testlab 失败:尝试回滚基座账号;不成功也如实告诉 admin 需要手工清理
        try {
          await deleteBaseUser(username);
          throw new Error(
            `testlab 账号创建失败,已回滚基座账号:${testlabError instanceof Error ? testlabError.message : String(testlabError)}`,
          );
        } catch {
          throw new Error(
            `testlab 账号创建失败,且基座账号回滚失败(请联系管理员手工删除 ${username}):${testlabError instanceof Error ? testlabError.message : String(testlabError)}`,
          );
        }
      }
      toast.success(`已为 ${username} 创建账号并加入当前项目`);
      await onAdded();
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>添加项目成员</DialogTitle>
          <DialogDescription>
            从平台已有用户中选择加入 {projectIdentifier}。{!isPlatformAdmin && (
              <span className="block mt-1 text-amber-600 dark:text-amber-500">
                只有平台 admin 看到完整用户清单;owner 只能凭用户 ID 邀请。
              </span>
            )}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 py-2">
          {/* admin 视角:两种模式可选。owner 视角保持 UUID 输入一种。 */}
          {isPlatformAdmin && (
            <div className="grid grid-cols-2 gap-1 rounded-md bg-muted/50 p-1">
              <button
                type="button"
                onClick={() => setMode("invite")}
                disabled={submitting}
                className={cn(
                  "rounded px-2 py-1.5 text-xs font-medium transition-colors disabled:opacity-45",
                  mode === "invite"
                    ? "bg-card text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                邀请已有用户
              </button>
              <button
                type="button"
                onClick={() => setMode("create")}
                disabled={submitting}
                className={cn(
                  "rounded px-2 py-1.5 text-xs font-medium transition-colors disabled:opacity-45",
                  mode === "create"
                    ? "bg-card text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                创建新账号
              </button>
            </div>
          )}

          {mode === "invite" ? (
            isPlatformAdmin ? (
              <div className="space-y-2">
                <Label>选择用户(已隐藏已在项目中的成员)</Label>
                <Input
                  value={candidateQuery}
                  onChange={(e) => setCandidateQuery(e.target.value)}
                  placeholder="搜索用户名或邮箱…"
                />
                <div className="max-h-64 overflow-y-auto rounded-md border">
                  {candidates.length === 0 ? (
                    <div className="py-6 text-center text-sm text-muted-foreground">
                      没有可添加的用户
                    </div>
                  ) : (
                    <div className="divide-y">
                      {candidates.map((u) => (
                        <label
                          key={u.id}
                          className={cn(
                            "flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-muted/50",
                            userId === u.id && "bg-muted",
                          )}
                        >
                          <input
                            type="radio"
                            name="candidate"
                            checked={userId === u.id}
                            onChange={() => setUserId(u.id)}
                            className="h-3.5 w-3.5"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="truncate font-medium">{u.username}</div>
                            <div className="truncate text-xs text-muted-foreground">
                              {u.email} · {u.role}
                            </div>
                          </div>
                        </label>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="space-y-2">
                <Label>目标用户 ID(UUID)</Label>
                <Input
                  value={userId}
                  onChange={(e) => setUserId(e.target.value)}
                  placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
                />
                <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                  owner 只能邀请已存在的 testlab 账号;如需新建账号请联系平台 admin。
                </p>
              </div>
            )
          ) : (
            <div className="space-y-2">
              <div className="space-y-1">
                <Label>用户名</Label>
                <Input
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  disabled={submitting}
                  autoComplete="off"
                  placeholder="例如 zhangsan"
                />
              </div>
              <div className="space-y-1">
                <Label>邮箱</Label>
                <Input
                  type="email"
                  value={newEmail}
                  onChange={(e) => setNewEmail(e.target.value)}
                  disabled={submitting}
                  autoComplete="off"
                  placeholder="user@example.com"
                />
              </div>
              <div className="space-y-1">
                <Label>初始密码(至少 8 位)</Label>
                <Input
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  disabled={submitting}
                  autoComplete="new-password"
                />
              </div>
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                将以「成员」身份同时创建 DeepTutor 账号 + 加入当前项目,可以正常登录学习端和 testlab 业务端。
              </p>
            </div>
          )}

          {mode === "invite" && (
            <div className="space-y-2">
              <Label>项目角色</Label>
              <Select value={role} onValueChange={(v) => setRole(v as ProjectRole)}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="member">成员 · 可读写项目资源</SelectItem>
                  {/* owner 由项目创建者独占,不在此开放添加 */}
                </SelectContent>
              </Select>
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={submitting}>
            取消
          </Button>
          <Button
            onClick={submit}
            disabled={
              submitting ||
              (mode === "invite" && !userId) ||
              (mode === "create" && (!newUsername.trim() || !newEmail.trim() || newPassword.length < 8))
            }
          >
            {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <UserPlus className="mr-2 h-4 w-4" />}
            {mode === "invite" ? "添加" : "创建并加入"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
