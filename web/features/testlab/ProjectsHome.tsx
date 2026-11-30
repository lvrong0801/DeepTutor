"use client";

/**
 * 项目管理首页（/testlab/projects）。
 *
 * 设计参考开源项目管理后台（shadcn-admin / GitLab 项目总览）：
 * 顶部统计条 + 搜索/排序工具栏 + 项目卡片网格，卡片上直接做收藏、
 * 进入、编辑、删除；AI 助手已按需求整体移除，本页只做项目管理。
 */

import * as React from "react";
import Link from "next/link";
import {
  ArrowUpDown,
  ExternalLink,
  FolderKanban,
  FolderTree,
  ListChecks,
  Loader2,
  Pencil,
  Plus,
  Search,
  Star,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Card, CardContent } from "@/features/testlab/legacy/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Skeleton } from "@/features/testlab/legacy/components/ui/skeleton";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  createProject,
  deleteProject,
  getProjects,
  updateProject,
} from "@/features/testlab/legacy/lib/api/projects";
import type {
  ProjectCreate,
  ProjectInfo,
} from "@/features/testlab/legacy/lib/api/types";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";

/* ------------------------------------------------------------------ */
/* 常量与工具                                                          */
/* ------------------------------------------------------------------ */

/** 与原平台侧栏收藏共用同一个 localStorage 键。 */
const STARRED_STORAGE_KEY = "starredProjects";
const PROJECTS_CHANGED_EVENT = "testlab:projects-changed";

function notifyProjectsChanged() {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(PROJECTS_CHANGED_EVENT));
}

function readStarred(): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(STARRED_STORAGE_KEY) || "[]";
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed)
      ? new Set(parsed.filter((item): item is string => typeof item === "string"))
      : new Set();
  } catch {
    return new Set();
  }
}

const AVATAR_COLORS = [
  "bg-blue-500/15 text-blue-600",
  "bg-emerald-500/15 text-emerald-600",
  "bg-amber-500/15 text-amber-600",
  "bg-violet-500/15 text-violet-600",
  "bg-rose-500/15 text-rose-600",
  "bg-cyan-500/15 text-cyan-600",
];

function avatarClass(identifier: string) {
  let hash = 0;
  for (const ch of identifier) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return AVATAR_COLORS[hash % AVATAR_COLORS.length];
}

function formatDate(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

function lastTouched(project: ProjectInfo) {
  return project.updated_at || project.created_at || "";
}

type SortKey = "updated" | "created" | "name" | "cases";

const SORT_OPTIONS: { key: SortKey; label: string }[] = [
  { key: "updated", label: "最近更新" },
  { key: "created", label: "创建时间" },
  { key: "name", label: "项目名称" },
  { key: "cases", label: "用例数量" },
];

/* ------------------------------------------------------------------ */
/* 主组件                                                              */
/* ------------------------------------------------------------------ */

export function ProjectsHome() {
  const [projects, setProjects] = React.useState<ProjectInfo[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState("");
  const [starred, setStarred] = React.useState<Set<string>>(new Set());
  const [createOpen, setCreateOpen] = React.useState(false);

  const [query, setQuery] = React.useState("");
  const [sortKey, setSortKey] = React.useState<SortKey>("updated");

  const load = React.useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await getProjects({ page_size: 100 });
      setProjects(response.success && response.data ? response.data : []);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void load();
    setStarred(readStarred());
    const onChanged = () => void load();
    window.addEventListener(PROJECTS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(PROJECTS_CHANGED_EVENT, onChanged);
  }, [load]);

  const toggleStar = React.useCallback((identifier: string) => {
    setStarred((prev) => {
      const next = new Set(prev);
      if (next.has(identifier)) next.delete(identifier);
      else next.add(identifier);
      try {
        window.localStorage.setItem(
          STARRED_STORAGE_KEY,
          JSON.stringify(Array.from(next))
        );
      } catch {
        /* 隐私模式写不进去不影响本次会话 */
      }
      return next;
    });
  }, []);

  const filtered = React.useMemo(() => {
    const keyword = query.trim().toLowerCase();
    const matched = keyword
      ? projects.filter((project) =>
          [project.name, project.identifier, project.description || ""]
            .join(" ")
            .toLowerCase()
            .includes(keyword)
        )
      : projects;
    const sorted = [...matched].sort((a, b) => {
      const sa = starred.has(a.identifier) ? 0 : 1;
      const sb = starred.has(b.identifier) ? 0 : 1;
      if (sa !== sb) return sa - sb;
      switch (sortKey) {
        case "created":
          return (b.created_at || "").localeCompare(a.created_at || "");
        case "name":
          return a.name.localeCompare(b.name, "zh-CN");
        case "cases":
          return b.test_cases_count - a.test_cases_count;
        case "updated":
        default:
          return lastTouched(b).localeCompare(lastTouched(a));
      }
    });
    return sorted;
  }, [projects, query, sortKey, starred]);

  const totals = React.useMemo(
    () => ({
      projects: projects.length,
      cases: projects.reduce((sum, item) => sum + (item.test_cases_count || 0), 0),
      folders: projects.reduce((sum, item) => sum + (item.folders_count || 0), 0),
      starred: projects.filter((item) => starred.has(item.identifier)).length,
    }),
    [projects, starred]
  );

  return (
    <div className="mx-auto flex w-full max-w-[1200px] flex-col gap-5">
      {/* 页头 */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">项目管理</h1>
          <p className="mt-1 text-[13px] text-muted-foreground">
            所有测试资产都挂在项目下：用例、数据集、场景、运行与报告。
          </p>
        </div>
        <Button onClick={() => setCreateOpen(true)} size="sm" className="gap-1.5">
          <Plus className="h-4 w-4" />
          新建项目
        </Button>
      </div>

      <ProjectFormDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onSaved={notifyProjectsChanged}
      />

      {/* 统计条 */}
      <div className="testlab-stats-grid">
        <StatCard icon={FolderKanban} label="项目总数" value={totals.projects} />
        <StatCard icon={ListChecks} label="测试用例" value={totals.cases} />
        <StatCard icon={FolderTree} label="用例目录" value={totals.folders} />
        <StatCard icon={Star} label="收藏项目" value={totals.starred} />
      </div>

      {/* 工具栏 */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative min-w-[220px] flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索项目名称、标识或描述"
            className="pl-8"
          />
        </div>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm" className="gap-1.5">
              <ArrowUpDown className="h-3.5 w-3.5" />
              {SORT_OPTIONS.find((option) => option.key === sortKey)?.label}
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-36">
            <DropdownMenuLabel className="text-xs text-muted-foreground">
              排序方式
            </DropdownMenuLabel>
            {SORT_OPTIONS.map((option) => (
              <DropdownMenuItem
                key={option.key}
                onClick={() => setSortKey(option.key)}
                className={cn(option.key === sortKey && "bg-accent font-medium")}
              >
                {option.label}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* 内容区 */}
      {loading ? (
        <div className="testlab-card-grid">
          {Array.from({ length: 6 }).map((_, index) => (
            <Card key={index} className="rounded-2xl">
              <CardContent className="flex flex-col gap-3 p-5">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-10 w-10 rounded-xl" />
                  <div className="flex-1 space-y-1.5">
                    <Skeleton className="h-4 w-2/3" />
                    <Skeleton className="h-3 w-1/3" />
                  </div>
                </div>
                <Skeleton className="h-3 w-full" />
                <Skeleton className="h-3 w-4/5" />
                <Skeleton className="h-3 w-1/2" />
              </CardContent>
            </Card>
          ))}
        </div>
      ) : error ? (
        <Card className="rounded-2xl">
          <CardContent className="flex flex-col items-center gap-3 py-10 text-center">
            <p className="text-sm text-destructive">项目加载失败：{error}</p>
            <Button variant="outline" size="sm" onClick={() => void load()}>
              重试
            </Button>
          </CardContent>
        </Card>
      ) : filtered.length === 0 ? (
        <Card className="rounded-2xl">
          <CardContent className="flex flex-col items-center gap-3 py-12 text-center">
            <div className="rounded-2xl bg-muted p-3">
              <FolderKanban className="h-7 w-7 text-muted-foreground" />
            </div>
            <p className="text-sm font-medium">
              {query ? "没有匹配的项目" : "还没有项目"}
            </p>
            <p className="max-w-sm text-[13px] text-muted-foreground">
              {query
                ? "换个关键词，或清空搜索看看全部项目。"
                : "创建第一个项目后，左侧菜单里的每个测试域都能直接使用。"}
            </p>
            {query ? (
              <Button variant="outline" size="sm" onClick={() => setQuery("")}>
                清空搜索
              </Button>
            ) : null}
          </CardContent>
        </Card>
      ) : (
        <div className="testlab-card-grid">
          {filtered.map((project) => (
            <ProjectCard
              key={project.identifier}
              project={project}
              starred={starred.has(project.identifier)}
              onToggleStar={() => toggleStar(project.identifier)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 子组件                                                              */
/* ------------------------------------------------------------------ */

function StatCard({
  icon: Icon,
  label,
  value,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  value: number;
}) {
  return (
    <Card className="rounded-2xl">
      <CardContent className="flex items-center gap-3 p-4">
        <div className="rounded-xl bg-muted p-2">
          <Icon className="h-4 w-4 text-muted-foreground" />
        </div>
        <div className="min-w-0">
          <p className="text-lg font-semibold leading-tight">{value}</p>
          <p className="truncate text-xs text-muted-foreground">{label}</p>
        </div>
      </CardContent>
    </Card>
  );
}

function ProjectCard({
  project,
  starred,
  onToggleStar,
}: {
  project: ProjectInfo;
  starred: boolean;
  onToggleStar: () => void;
}) {
  return (
    <Card className="group rounded-2xl transition-shadow hover:shadow-md">
      <CardContent className="flex h-full flex-col gap-3 p-5">
        {/* 头部：头像 + 名称 + 操作 */}
        <div className="flex items-start gap-3">
          <div
            className={cn(
              "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-base font-semibold",
              avatarClass(project.identifier)
            )}
          >
            {project.name.slice(0, 1).toUpperCase()}
          </div>
          <div className="min-w-0 flex-1">
            <Link
              href={`/testlab/projects/${project.identifier}/test-cases`}
              className="block truncate text-[15px] font-semibold leading-snug hover:underline"
              title={project.name}
            >
              {project.name}
            </Link>
            <p className="font-mono text-[11px] text-muted-foreground">
              {project.identifier}
            </p>
          </div>
          <button
            type="button"
            onClick={onToggleStar}
            aria-label={starred ? "取消收藏" : "收藏项目"}
            className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <Star
              className={cn(
                "h-4 w-4",
                starred && "fill-yellow-400 text-yellow-400"
              )}
            />
          </button>
          <ProjectActionsDropdown project={project} />
        </div>

        {/* 描述 */}
        <p className="line-clamp-2 min-h-[2.2em] text-[13px] leading-relaxed text-muted-foreground">
          {project.description || "暂无描述"}
        </p>

        {/* 统计 + 时间 */}
        <div className="mt-auto flex items-center gap-3 border-t pt-3 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1">
            <ListChecks className="h-3.5 w-3.5" />
            用例 {project.test_cases_count}
          </span>
          <span className="inline-flex items-center gap-1">
            <FolderTree className="h-3.5 w-3.5" />
            目录 {project.folders_count}
          </span>
          <span className="ml-auto truncate" title={`创建于 ${formatDate(project.created_at)}`}>
            {formatDate(lastTouched(project))}
          </span>
        </div>
      </CardContent>
    </Card>
  );
}

function ProjectActionsDropdown({ project }: { project: ProjectInfo }) {
  const [dialog, setDialog] = React.useState<"edit" | "delete" | null>(null);

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 shrink-0"
            aria-label="项目操作"
          >
            <MoreIcon />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-40">
          <DropdownMenuItem asChild>
            <Link href={`/testlab/projects/${project.identifier}/test-cases`}>
              <ExternalLink className="mr-2 h-4 w-4" />
              进入项目
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link
              href={`/testlab/projects/${project.identifier}/test-cases/library`}
            >
              <ListChecks className="mr-2 h-4 w-4" />
              用例库
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setDialog("edit")}>
            <Pencil className="mr-2 h-4 w-4" />
            编辑
          </DropdownMenuItem>
          <DropdownMenuItem
            className="text-destructive focus:text-destructive"
            onSelect={() => setDialog("delete")}
          >
            <Trash2 className="mr-2 h-4 w-4" />
            删除
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      {/* 对话框挂在菜单外：菜单关闭卸载时不会带走对话框 */}
      <ProjectFormDialog
        open={dialog === "edit"}
        onOpenChange={(open) => !open && setDialog(null)}
        editing={project}
        onSaved={notifyProjectsChanged}
      />
      <DeleteProjectDialog
        open={dialog === "delete"}
        onOpenChange={(open) => !open && setDialog(null)}
        project={project}
        onSaved={notifyProjectsChanged}
      />
    </>
  );
}

function MoreIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="1" />
      <circle cx="19" cy="12" r="1" />
      <circle cx="5" cy="12" r="1" />
    </svg>
  );
}

/* ------------------------------------------------------------------ */
/* 新建 / 编辑对话框（受控）                                            */
/* ------------------------------------------------------------------ */

function ProjectFormDialog({
  open,
  onOpenChange,
  editing,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  editing?: ProjectInfo | null;
  onSaved?: () => void;
}) {
  const [form, setForm] = React.useState<ProjectCreate>({
    name: editing?.name || "",
    description: editing?.description || "",
  });
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setForm({
        name: editing?.name || "",
        description: editing?.description || "",
      });
    }
  }, [open, editing]);

  const handleSubmit = async () => {
    const name = form.name.trim();
    if (!name) {
      toast.error("请先填写项目名称");
      return;
    }
    try {
      setSubmitting(true);
      const response = editing
        ? await updateProject(editing.identifier, {
            name,
            description: form.description,
          })
        : await createProject({ name, description: form.description });
      if (response.success) {
        toast.success(editing ? "项目已更新" : "项目已创建");
        onOpenChange(false);
        onSaved?.();
      }
    } catch (exc) {
      toast.error(
        exc instanceof Error ? exc.message : editing ? "更新失败" : "创建失败"
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editing ? "编辑项目" : "新建项目"}</DialogTitle>
          <DialogDescription>
            {editing ? "修改项目名称与描述。" : "创建后即可在左侧菜单进入各测试域。"}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4 py-2">
          <div className="space-y-2">
            <Label htmlFor="projects-home-name">项目名称</Label>
            <Input
              id="projects-home-name"
              value={form.name}
              onChange={(event) =>
                setForm((prev) => ({ ...prev, name: event.target.value }))
              }
              placeholder="如：订单服务二期"
              autoFocus
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="projects-home-desc">项目描述</Label>
            <Textarea
              id="projects-home-desc"
              value={form.description || ""}
              onChange={(event) =>
                setForm((prev) => ({ ...prev, description: event.target.value }))
              }
              placeholder="一句话说明这个项目测什么（可选）"
              rows={3}
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={submitting}>
            {submitting ? (
              <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
            ) : null}
            {editing ? "保存" : "创建"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ */
/* 删除确认对话框（受控）                                               */
/* ------------------------------------------------------------------ */

function DeleteProjectDialog({
  open,
  onOpenChange,
  project,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project: ProjectInfo;
  onSaved?: () => void;
}) {
  const [deleting, setDeleting] = React.useState(false);

  const handleDelete = async () => {
    try {
      setDeleting(true);
      const response = await deleteProject(project.identifier);
      if (response.success) {
        toast.success("项目已删除");
        onOpenChange(false);
        onSaved?.();
      }
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : "删除失败");
    } finally {
      setDeleting(false);
    }
  };

  return (
    <ConfirmDeleteDialog
      open={open}
      onOpenChange={onOpenChange}
      title="删除项目"
      description={`确定要删除「${project.name}」（${project.identifier}）吗？项目下的用例、数据集、场景与报告都会一并移除，该操作不可恢复。`}
      targetLabel={project.name}
      requireTextMatch={project.name}
      confirmLabel="删除"
      cancelLabel="取消"
      busy={deleting}
      onConfirm={handleDelete}
    />
  );
}

export default ProjectsHome;
