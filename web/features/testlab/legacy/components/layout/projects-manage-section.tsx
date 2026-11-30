"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  FolderKanban,
  MoreHorizontal,
  Pencil,
  Plus,
  Star,
  Trash2,
  LogIn,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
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
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  createProject,
  updateProject,
  deleteProject,
} from "@/features/testlab/legacy/lib/api/projects";
import type { ProjectInfo, ProjectCreate } from "@/features/testlab/legacy/lib/api/types";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";

const STARRED_STORAGE_KEY = "starredProjects";

function readStarred(): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    return new Set(JSON.parse(window.localStorage.getItem(STARRED_STORAGE_KEY) || "[]"));
  } catch {
    return new Set();
  }
}

interface ProjectsManageSectionProps {
  projects: ProjectInfo[];
  onChanged?: () => void;
  onNavigate?: () => void;
}

/** /projects 页左侧栏的项目管理区:项目列表 + 新建/编辑/删除/收藏/进入 */
export function ProjectsManageSection({
  projects,
  onChanged,
  onNavigate,
}: ProjectsManageSectionProps) {
  const router = useRouter();
  const { t } = useLanguage();

  const [starred, setStarred] = React.useState<Set<string>>(new Set());
  React.useEffect(() => setStarred(readStarred()), []);

  const sortedProjects = React.useMemo(() => {
    return [...projects].sort((a, b) => {
      const sa = starred.has(a.identifier) ? 0 : 1;
      const sb = starred.has(b.identifier) ? 0 : 1;
      return sa - sb;
    });
  }, [projects, starred]);

  const [formOpen, setFormOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<ProjectInfo | null>(null);
  const [deleting, setDeleting] = React.useState<ProjectInfo | null>(null);
  const [formData, setFormData] = React.useState<ProjectCreate>({ name: "", description: "" });
  const [submitting, setSubmitting] = React.useState(false);

  const toggleStar = (identifier: string) => {
    setStarred((prev) => {
      const next = new Set(prev);
      if (next.has(identifier)) next.delete(identifier);
      else next.add(identifier);
      window.localStorage.setItem(STARRED_STORAGE_KEY, JSON.stringify(Array.from(next)));
      return next;
    });
  };

  const openCreate = () => {
    setEditing(null);
    setFormData({ name: "", description: "" });
    setFormOpen(true);
  };

  const openEdit = (project: ProjectInfo) => {
    setEditing(project);
    setFormData({ name: project.name, description: project.description || "" });
    setFormOpen(true);
  };

  const enterProject = (project: ProjectInfo) => {
    onNavigate?.();
    router.push(`/testlab/projects/${project.identifier}/test-cases`);
  };

  const handleSubmit = async () => {
    if (!formData.name.trim()) {
      toast.error(t("projects.enterProjectName"));
      return;
    }
    try {
      setSubmitting(true);
      if (editing) {
        const response = await updateProject(editing.identifier, formData);
        if (response.success) {
          toast.success(t("projects.projectUpdated"));
          setFormOpen(false);
          onChanged?.();
        }
      } else {
        const response = await createProject(formData);
        if (response.success) {
          toast.success(t("projects.projectCreated"));
          setFormOpen(false);
          onChanged?.();
        }
      }
    } catch (error) {
      console.error("Failed to submit project:", error);
      toast.error(editing ? t("projects.updateFailed") : t("projects.createFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async () => {
    if (!deleting) return;
    try {
      setSubmitting(true);
      const response = await deleteProject(deleting.identifier);
      if (response.success) {
        toast.success(t("projects.projectDeleted"));
        setDeleting(null);
        onChanged?.();
      }
    } catch (error) {
      console.error("Failed to delete project:", error);
      toast.error(t("projects.deleteFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mt-1 flex min-h-0 flex-col">
      <div className="flex items-center justify-between px-2.5 pb-1 pt-3">
        <span className="text-xs font-medium text-muted-foreground">
          {t("projects.myProjects")}
        </span>
        <button
          type="button"
          onClick={openCreate}
          className="rounded-sm p-0.5 text-muted-foreground transition-colors hover:bg-background/60 hover:text-foreground"
          title={t("projects.newProject")}
          aria-label={t("projects.newProject")}
        >
          <Plus className="h-3.5 w-3.5" />
        </button>
      </div>

      {sortedProjects.length === 0 ? (
        <p className="px-2.5 py-2 text-xs text-muted-foreground">
          {t("projects.noProjects")}
        </p>
      ) : (
        <div className="flex flex-col gap-px">
          {sortedProjects.map((project) => (
            <div key={project.identifier} className="group relative">
              <button
                type="button"
                onClick={() => enterProject(project)}
                className="flex min-h-8 w-full items-center gap-2 rounded-md px-2.5 py-1.5 pr-8 text-[13px] text-foreground/85 transition-colors hover:bg-background/60 hover:text-foreground"
              >
                <FolderKanban className="h-4 w-4 shrink-0" />
                <span className="flex-1 truncate text-left">{project.name}</span>
                {starred.has(project.identifier) && (
                  <Star className="h-3 w-3 shrink-0 fill-yellow-400 text-yellow-400" />
                )}
              </button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button
                    type="button"
                    aria-label="项目操作"
                    className={cn(
                      "absolute right-1.5 top-1/2 -translate-y-1/2 rounded-sm p-1 opacity-0 transition-opacity",
                      "text-muted-foreground hover:bg-accent hover:text-foreground",
                      "group-hover:opacity-100 data-[state=open]:opacity-100"
                    )}
                  >
                    <MoreHorizontal className="h-3.5 w-3.5" />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-40">
                  <DropdownMenuItem onClick={() => enterProject(project)}>
                    <LogIn className="mr-2 h-4 w-4" />
                    进入项目
                  </DropdownMenuItem>
                  <DropdownMenuItem onClick={() => toggleStar(project.identifier)}>
                    <Star className={cn("mr-2 h-4 w-4", starred.has(project.identifier) && "fill-yellow-400 text-yellow-400")} />
                    {starred.has(project.identifier) ? "取消收藏" : "收藏"}
                  </DropdownMenuItem>
                  <DropdownMenuItem onClick={() => openEdit(project)}>
                    <Pencil className="mr-2 h-4 w-4" />
                    {t("common.edit")}
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    className="text-destructive"
                    onClick={() => setDeleting(project)}
                  >
                    <Trash2 className="mr-2 h-4 w-4" />
                    {t("common.delete")}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          ))}
        </div>
      )}

      {/* 新建/编辑项目对话框 */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editing ? t("projects.editProject") : t("projects.newProject")}</DialogTitle>
            <DialogDescription>
              {editing ? t("projects.editProjectInfo") : t("projects.createNewProject")}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="sidebar-project-name">{t("projects.projectName")}</Label>
              <Input
                id="sidebar-project-name"
                value={formData.name}
                onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                placeholder={t("projects.enterProjectName")}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="sidebar-project-desc">{t("projects.projectDescription")}</Label>
              <Textarea
                id="sidebar-project-desc"
                value={formData.description}
                onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                placeholder={t("projects.enterProjectDescription")}
                rows={3}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button onClick={handleSubmit} disabled={submitting}>
              {submitting
                ? editing
                  ? t("common.saving")
                  : t("common.creating")
                : editing
                  ? t("common.save")
                  : t("common.create")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除确认对话框 */}
      <ConfirmDeleteDialog
        open={Boolean(deleting)}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={t("projects.deleteProject")}
        description={t("projects.deleteConfirm", { name: deleting?.name || "" })}
        targetLabel={deleting?.name}
        requireTextMatch={deleting?.name}
        confirmLabel={t("common.delete")}
        cancelLabel={t("common.cancel")}
        busy={submitting}
        busyLabel={t("common.deleting")}
        onConfirm={handleDelete}
      />
    </div>
  );
}
