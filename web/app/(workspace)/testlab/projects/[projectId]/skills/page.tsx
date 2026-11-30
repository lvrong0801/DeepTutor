"use client";

import * as React from "react";
import {
  Puzzle,
  RefreshCw,
  Github,
  Upload,
  Eye,
  Trash2,
  Loader2,
  Link2,
  Inbox,
  Plus,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { Switch } from "@/features/testlab/legacy/components/ui/switch";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";
import {
  listSkills,
  listSkillAgents,
  installSkillFromGit,
  installSkillFromZip,
  getSkillContent,
  scanGitRepo,
  installGitSkillToAgents,
  toggleSkill,
  uninstallSkill,
  type SkillItem,
  type SkillAgentTarget,
  type SkillCandidate,
} from "@/features/testlab/legacy/lib/api/skill-store";
import { toast } from "sonner";

const SOURCE_BADGE: Record<string, { label: string; className: string }> = {
  builtin: { label: "内置", className: "bg-slate-100 text-slate-700 border-transparent" },
  user: { label: "自建", className: "bg-blue-100 text-blue-700 border-transparent" },
  admin: { label: "管理员", className: "bg-amber-100 text-amber-700 border-transparent" },
  "store-git": { label: "Git", className: "bg-blue-100 text-blue-700 border-transparent" },
  "store-upload": { label: "上传", className: "bg-purple-100 text-purple-700 border-transparent" },
  testlab: { label: "方法论", className: "bg-emerald-100 text-emerald-700 border-transparent" },
  "testlab-git": { label: "方法论·Git", className: "bg-emerald-50 text-emerald-700 border-emerald-300" },
};

export default function SkillsPage() {
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);

  const [skills, setSkills] = React.useState<SkillItem[]>([]);
  const [agents, setAgents] = React.useState<SkillAgentTarget[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [search, setSearch] = React.useState("");

  const [gitOpen, setGitOpen] = React.useState(false);
  const [gitUrl, setGitUrl] = React.useState("");
  const [gitSubdir, setGitSubdir] = React.useState("");
  const [installing, setInstalling] = React.useState(false);

  // 新增技能(到 agent 组目录)的两步流程状态
  const [newSkillOpen, setNewSkillOpen] = React.useState(false);
  const [nsUrl, setNsUrl] = React.useState("");
  const [nsSubdir, setNsSubdir] = React.useState("");
  const [nsCandidates, setNsCandidates] = React.useState<SkillCandidate[] | null>(null);
  const [nsScanning, setNsScanning] = React.useState(false);
  const [nsSelected, setNsSelected] = React.useState<string>("");
  const [nsAgents, setNsAgents] = React.useState<Set<string>>(new Set());
  const [nsName, setNsName] = React.useState("");
  const [nsInstalling, setNsInstalling] = React.useState(false);

  const [contentSkill, setContentSkill] = React.useState<SkillItem | null>(null);
  const [contentText, setContentText] = React.useState("");
  const [contentLoading, setContentLoading] = React.useState(false);

  const [bindSkill, setBindSkill] = React.useState<SkillItem | null>(null);
  const [bindSelected, setBindSelected] = React.useState<Set<string>>(new Set());
  const [binding, setBinding] = React.useState(false);

  const [removeSkill, setRemoveSkill] = React.useState<SkillItem | null>(null);
  const [removing, setRemoving] = React.useState(false);
  const [toggling, setToggling] = React.useState<Record<string, boolean>>({});

  const load = React.useCallback(async () => {
    try {
      const [skillsRes, agentsRes] = await Promise.all([listSkills(), listSkillAgents()]);
      setSkills(skillsRes.items);
      setAgents(agentsRes.items);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "加载技能库失败");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void load();
  }, [load]);

  const filtered = React.useMemo(() => {
    const kw = search.trim().toLowerCase();
    if (!kw) return skills;
    return skills.filter(
      (s) =>
        s.slug.toLowerCase().includes(kw) ||
        s.name.toLowerCase().includes(kw) ||
        (s.description || "").toLowerCase().includes(kw)
    );
  }, [skills, search]);

  const baseSkills = React.useMemo(
    () => filtered.filter((s) => s.source_type !== "testlab" && s.source_type !== "testlab-git"),
    [filtered]
  );

  const testlabGroups = React.useMemo(() => {
    // 按 agent 分组;含 skills=() 的 agent 也保留一行占位(显示"无方法论技能")
    const map = new Map<string, SkillItem[]>();
    for (const a of agents) map.set(a.name, []);
    for (const s of filtered) {
      if ((s.source_type !== "testlab" && s.source_type !== "testlab-git") || !s.group_agent) continue;
      const arr = map.get(s.group_agent) ?? [];
      arr.push(s);
      map.set(s.group_agent, arr);
    }
    return map;
  }, [filtered, agents]);

  const agentLabel = (name: string) => agents.find((a) => a.name === name)?.label ?? name;

  const handleGitInstall = async () => {
    if (!gitUrl.trim()) {
      toast.error("请输入 git 仓库地址");
      return;
    }
    setInstalling(true);
    try {
      const res = await installSkillFromGit(gitUrl.trim(), gitSubdir.trim() || undefined);
      toast.success(`已从 Git 安装 ${res.count} 个技能`);
      if (res.warnings?.length) toast.warning(res.warnings.slice(0, 3).join(";"));
      setGitOpen(false);
      setGitUrl("");
      setGitSubdir("");
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Git 安装失败");
    } finally {
      setInstalling(false);
    }
  };

  const handleZipInstall = async (file: File) => {
    setInstalling(true);
    try {
      const res = await installSkillFromZip(file);
      toast.success(`已从压缩包安装 ${res.count} 个技能`);
      if (res.warnings?.length) toast.warning(res.warnings.slice(0, 3).join(";"));
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "压缩包安装失败");
    } finally {
      setInstalling(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const openContent = async (skill: SkillItem) => {
    setContentSkill(skill);
    setContentText("");
    setContentLoading(true);
    try {
      const res = await getSkillContent(skill.slug);
      setContentText(res.content);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "读取技能内容失败");
    } finally {
      setContentLoading(false);
    }
  };

  const handleToggle = async (skill: SkillItem, enabled: boolean) => {
    if (!skill.group_agent) return;
    const key = skill.slug;
    setToggling((m) => ({ ...m, [key]: true }));
    try {
      await toggleSkill(skill.slug, skill.group_agent, enabled);
      setSkills((prev) => prev.map((s) => (s.slug === key ? { ...s, enabled } : s)));
      toast.success(enabled ? `${skill.name} 已启用` : `${skill.name} 已禁用`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "切换失败");
    } finally {
      setToggling((m) => ({ ...m, [key]: false }));
    }
  };

  const handleRemove = async () => {
    if (!removeSkill) return;
    setRemoving(true);
    try {
      await uninstallSkill(removeSkill.slug);
      toast.success(`已卸载 ${removeSkill.name}`);
      setRemoveSkill(null);
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "卸载失败");
    } finally {
      setRemoving(false);
    }
  };

  // ---- 新增技能(到 agent 组目录)----
  const resetNewSkill = () => {
    setNsUrl("");
    setNsSubdir("");
    setNsCandidates(null);
    setNsSelected("");
    setNsAgents(new Set());
    setNsName("");
  };

  const handleScanRepo = async () => {
    if (!nsUrl.trim()) {
      toast.error("请输入 Git 仓库地址");
      return;
    }
    setNsScanning(true);
    try {
      const res = await scanGitRepo(nsUrl.trim(), nsSubdir.trim() || undefined);
      setNsCandidates(res.candidates);
      if (res.candidates.length > 0) {
        const first = res.candidates[0];
        setNsSelected(first.in_repo_path);
        setNsName((prev) => prev || first.dir_name);
        toast.success(`扫描到 ${res.candidates.length} 个 SKILL.md`);
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "扫描失败");
    } finally {
      setNsScanning(false);
    }
  };

  const handleInstallToAgents = async () => {
    if (!nsSelected) {
      toast.error("请选定一个技能");
      return;
    }
    if (nsAgents.size === 0) {
      toast.error("请至少勾选一个 agent");
      return;
    }
    setNsInstalling(true);
    try {
      const res = await installGitSkillToAgents({
        url: nsUrl.trim(),
        subdir: nsSubdir.trim() || undefined,
        in_repo_path: nsSelected,
        skill_name: nsName.trim() || undefined,
        agents: Array.from(nsAgents),
      });
      const okCount = res.agents.filter((a) => a.status === "installed").length;
      toast.success(`已安装 ${res.skill} 到 ${okCount} 个 agent`);
      if (res.warnings.length) toast.warning(res.warnings.slice(0, 3).join(";"));
      setNewSkillOpen(false);
      resetNewSkill();
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "安装失败");
    } finally {
      setNsInstalling(false);
    }
  };

  const toggleNsAgent = (name: string, checked: boolean) => {
    setNsAgents((prev) => {
      const next = new Set(prev);
      if (checked) next.add(name);
      else next.delete(name);
      return next;
    });
  };

  return (
    <div className="flex h-full flex-col gap-4 p-6">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Puzzle className="h-5 w-5 text-muted-foreground" />
          <div>
            <h1 className="text-lg font-semibold">技能库</h1>
            <p className="text-xs text-muted-foreground">
              <strong>基座技能</strong>与 /space/skills 同一份数据(走 /api/skills);
              <strong>测试平台技能</strong>是按 agent 归属的方法论 SKILL.md,可在此查看/启停。
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Input
            placeholder="搜索技能..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="h-8 w-48"
          />
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              resetNewSkill();
              setNewSkillOpen(true);
            }}
          >
            <Plus className="mr-1.5 h-3.5 w-3.5" />
            新增技能
          </Button>
          <Button variant="outline" size="sm" onClick={() => setGitOpen(true)}>
            <Github className="mr-1.5 h-3.5 w-3.5" />
            从 Git 安装
          </Button>
          <Button size="sm" onClick={() => fileInputRef.current?.click()} disabled={installing}>
            {installing ? (
              <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
            ) : (
              <Upload className="mr-1.5 h-3.5 w-3.5" />
            )}
            上传 Zip
          </Button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".zip"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleZipInstall(f);
            }}
          />
        </div>
      </div>

      <ScrollArea className="min-h-0 flex-1 rounded-md border">
        {loading ? (
          <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
          </div>
        ) : (
          <div>
            {/* ==================== 测试平台技能区 ==================== */}
            <div className="border-b bg-muted/40 px-4 py-2">
              <h2 className="text-sm font-medium">测试平台技能(按 Agent 归属)</h2>
              <p className="text-xs text-muted-foreground">
                各 agent 运行时通过 <code>read_file('/skills/&lt;group&gt;/&lt;name&gt;/SKILL.md')</code> 按需加载
              </p>
            </div>
            {agents.length === 0 ? (
              <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
                <Inbox className="mr-2 h-4 w-4" /> 未能加载 agent 列表
              </div>
            ) : (
              Array.from(testlabGroups.entries()).map(([agentName, items]) => (
                <div key={agentName} className="border-b last:border-b-0">
                  <div className="flex items-center justify-between bg-muted/20 px-4 py-2">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium">{agentLabel(agentName)}</span>
                      <span className="font-mono text-xs text-muted-foreground">{agentName}</span>
                      <Badge variant="outline" className="text-xs">
                        {items.length} 个技能
                      </Badge>
                    </div>
                  </div>
                  {items.length === 0 ? (
                    <div className="px-4 py-3 text-xs text-muted-foreground">
                      该 agent 未声明方法论技能(走 MCP / 工具代理完成任务)
                    </div>
                  ) : (
                    <div className="divide-y">
                      {items.map((skill) => {
                        const src = SOURCE_BADGE[skill.source_type] ?? SOURCE_BADGE.testlab;
                        const slugKey = skill.slug;
                        return (
                          <div key={skill.slug} className="flex items-start gap-3 px-4 py-3">
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-medium">{skill.name}</span>
                                <Badge variant="outline" className={`text-xs ${src.className}`}>
                                  {src.label}
                                </Badge>
                                {skill.present === false && (
                                  <Badge
                                    variant="outline"
                                    className="text-xs bg-amber-50 text-amber-700 border-amber-300"
                                  >
                                    缺文件
                                  </Badge>
                                )}
                                <span className="font-mono text-xs text-muted-foreground">
                                  {skill.slug}
                                </span>
                              </div>
                              {skill.description ? (
                                <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                                  {skill.description}
                                </p>
                              ) : skill.present === false ? (
                                <p className="mt-1 text-xs text-muted-foreground/80">
                                  尚无 SKILL.md;预期路径:
                                  <code className="font-mono text-[11px]">{skill.path}</code>
                                </p>
                              ) : null}
                            </div>
                            <div className="flex shrink-0 items-center gap-2">
                              <div className="flex items-center gap-1.5">
                                <Switch
                                  checked={skill.enabled !== false}
                                  disabled={!skill.present || toggling[slugKey]}
                                  onCheckedChange={(checked) => void handleToggle(skill, checked)}
                                />
                                <span className="text-xs text-muted-foreground w-10">
                                  {skill.enabled !== false ? "启用" : "禁用"}
                                </span>
                              </div>
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => void openContent(skill)}
                                disabled={!skill.present}
                              >
                                <Eye className="mr-1 h-3.5 w-3.5" /> 内容
                              </Button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              ))
            )}

            {/* ==================== 基座技能区 ==================== */}
            <div className="border-b bg-muted/40 px-4 py-2">
              <h2 className="text-sm font-medium">基座技能</h2>
              <p className="text-xs text-muted-foreground">
                与 /space/skills 同一份数据(走 /api/skills),按用户/工作区全局生效
              </p>
            </div>
            {baseSkills.length === 0 ? (
              <div className="flex h-20 items-center justify-center text-sm text-muted-foreground">
                <Inbox className="mr-2 h-4 w-4" /> 暂无基座技能
              </div>
            ) : (
              <div className="divide-y">
                {baseSkills.map((skill) => {
                  const src = SOURCE_BADGE[skill.source_type] ?? SOURCE_BADGE.builtin;
                  return (
                    <div key={skill.slug} className="flex items-start gap-3 px-4 py-3">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">{skill.name}</span>
                          <Badge variant="outline" className={`text-xs ${src.className}`}>
                            {src.label}
                          </Badge>
                          <span className="font-mono text-xs text-muted-foreground">
                            {skill.slug}
                          </span>
                          {skill.license && (
                            <span className="text-xs text-muted-foreground">{skill.license}</span>
                          )}
                        </div>
                        {skill.description && (
                          <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                            {skill.description}
                          </p>
                        )}
                        {skill.source_url && (
                          <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground/80">
                            来源: {skill.source_url}
                          </p>
                        )}
                        <div className="mt-1.5 flex flex-wrap items-center gap-1">
                          {skill.tags && skill.tags.length > 0 ? (
                            skill.tags.map((tag) => (
                              <Badge key={tag} variant="secondary" className="text-xs">
                                {tag}
                              </Badge>
                            ))
                          ) : (
                            <span className="text-xs text-muted-foreground">
                              基座技能库 · 新会话自动加载
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <Button variant="ghost" size="sm" onClick={() => void openContent(skill)}>
                          <Eye className="mr-1 h-3.5 w-3.5" /> 内容
                        </Button>
                        {skill.removable && (
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-destructive hover:text-destructive"
                            onClick={() => setRemoveSkill(skill)}
                          >
                            <Trash2 className="mr-1 h-3.5 w-3.5" /> 卸载
                          </Button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </ScrollArea>

      {/* 新增技能对话框:扫描 → 选技能 → 选 agent → 安装 */}
      <Dialog open={newSkillOpen} onOpenChange={(o) => !o && setNewSkillOpen(false)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>新增技能(到 agent 组目录)</DialogTitle>
            <DialogDescription>
              从 Git 仓库扫描 SKILL.md,选定技能并勾选要使用的 agent;
              会同时拷进每个 agent 的组目录(与 Claude Code 同模型,新会话即生效)。
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-3 py-2">
            <div className="grid grid-cols-[1fr_auto] gap-2">
              <Input
                placeholder="https://github.com/owner/repo (或 .../tree/<branch>/<subdir>)"
                value={nsUrl}
                onChange={(e) => setNsUrl(e.target.value)}
              />
              <Button variant="outline" onClick={() => void handleScanRepo()} disabled={nsScanning}>
                {nsScanning ? (
                  <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Github className="mr-1 h-3.5 w-3.5" />
                )}
                扫描
              </Button>
            </div>
            <Input
              placeholder="子目录(可选,如 skills/foo)"
              value={nsSubdir}
              onChange={(e) => setNsSubdir(e.target.value)}
            />

            {nsCandidates && (
              <>
                <div className="rounded-md border">
                  <div className="bg-muted/40 px-3 py-2 text-xs font-medium">
                    仓库内的技能({nsCandidates.length} 个)
                  </div>
                  <ScrollArea className="max-h-40">
                    <div className="divide-y">
                      {nsCandidates.map((c) => (
                        <label
                          key={c.in_repo_path}
                          className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm hover:bg-muted/40"
                        >
                          <input
                            type="radio"
                            name="ns-candidate"
                            checked={nsSelected === c.in_repo_path}
                            onChange={() => {
                              setNsSelected(c.in_repo_path);
                              setNsName(c.dir_name);
                            }}
                          />
                          <span className="font-medium">{c.dir_name}</span>
                          <span className="font-mono text-xs text-muted-foreground">
                            {c.in_repo_path}
                          </span>
                        </label>
                      ))}
                    </div>
                  </ScrollArea>
                </div>

                <div className="grid gap-2">
                  <Label htmlFor="ns-name">技能目录名(`/skills/&lt;group&gt;/&lt;name&gt;`)</Label>
                  <Input
                    id="ns-name"
                    placeholder="仅小写字母数字连字符"
                    value={nsName}
                    onChange={(e) => setNsName(e.target.value)}
                  />
                </div>

                <div className="rounded-md border">
                  <div className="bg-muted/40 px-3 py-2 text-xs font-medium">
                    要使用它的 agent(同时拷进各组目录)
                  </div>
                  <div className="grid grid-cols-2 gap-2 px-3 py-2">
                    {agents.map((a) => (
                      <label key={a.name} className="flex items-center gap-2 text-sm">
                        <Checkbox
                          checked={nsAgents.has(a.name)}
                          onCheckedChange={(c) => toggleNsAgent(a.name, c === true)}
                        />
                        <span>{a.label}</span>
                        <span className="font-mono text-xs text-muted-foreground">{a.name}</span>
                      </label>
                    ))}
                  </div>
                </div>
              </>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setNewSkillOpen(false)} disabled={nsInstalling}>
              取消
            </Button>
            <Button
              onClick={() => void handleInstallToAgents()}
              disabled={!nsCandidates || !nsSelected || nsAgents.size === 0 || nsInstalling}
            >
              {nsInstalling && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
              安装
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={gitOpen} onOpenChange={setGitOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>从 Git 安装技能</DialogTitle>
            <DialogDescription>
              支持仓库根目录或 GitHub 子目录链接(如
              https://github.com/owner/repo/tree/main/skills/my-skill),自动扫描含 SKILL.md
              的目录。
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-3 py-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="git-url">仓库地址</Label>
              <Input
                id="git-url"
                placeholder="https://github.com/owner/repo (或 .../tree/<branch>/<subdir>)"
                value={gitUrl}
                onChange={(e) => setGitUrl(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="git-subdir">子目录(可选)</Label>
              <Input
                id="git-subdir"
                placeholder="如 skills/my-skill"
                value={gitSubdir}
                onChange={(e) => setGitSubdir(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setGitOpen(false)} disabled={installing}>
              取消
            </Button>
            <Button onClick={() => void handleGitInstall()} disabled={installing}>
              {installing && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
              安装
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!contentSkill} onOpenChange={(open) => !open && setContentSkill(null)}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>{contentSkill?.name} — SKILL.md</DialogTitle>
            <DialogDescription className="font-mono text-xs">{contentSkill?.slug}</DialogDescription>
          </DialogHeader>
          <ScrollArea className="max-h-[60vh] rounded-md border bg-muted/40 p-3">
            {contentLoading ? (
              <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
                <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 读取中...
              </div>
            ) : (
              <pre className="whitespace-pre-wrap break-words font-mono text-xs">{contentText}</pre>
            )}
          </ScrollArea>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={!!removeSkill}
        onOpenChange={(open) => !open && setRemoveSkill(null)}
        title={removeSkill ? `卸载技能 ${removeSkill.name}?` : undefined}
        description="将删除技能库存储与各 Agent 下由本功能同步的副本,已产生的会话不受影响。"
        targetLabel={removeSkill?.name}
        confirmLabel="确认卸载"
        cancelLabel="取消"
        onConfirm={handleRemove}
        busy={removing}
      />
    </div>
  );
}
