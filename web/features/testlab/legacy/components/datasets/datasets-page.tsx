"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import {
  Plus,
  Upload,
  Search,
  Pencil,
  Trash2,
  Loader2,
  Inbox,
  FileUp,
  Download,
  FileSpreadsheet,
  FileText,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/features/testlab/legacy/components/ui/table";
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
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import {
  listDatasets,
  createDataset,
  uploadDataset,
  updateDataset,
  deleteDataset,
  getDataset,
  exportDataset,
  type DatasetItem,
  type DatasetModule,
  type DatasetExportFormat,
} from "@/features/testlab/legacy/lib/api/datasets";
import { toast } from "sonner";
import { ConfirmDeleteDialog } from "@/features/testlab/legacy/components/ui/confirm-delete-dialog";

const KIND_BADGE: Record<string, string> = {
  json: "bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200",
  text: "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-200",
  table: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
};

interface DatasetsPageProps {
  module: DatasetModule;
}

export function DatasetsPage({ module }: DatasetsPageProps) {
  const params = useParams();
  const projectId = params.projectId as string;

  const [items, setItems] = React.useState<DatasetItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [search, setSearch] = React.useState("");

  const [createOpen, setCreateOpen] = React.useState(false);
  const [uploadOpen, setUploadOpen] = React.useState(false);
  const [editTarget, setEditTarget] = React.useState<DatasetItem | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<DatasetItem | null>(null);
  const [deleting, setDeleting] = React.useState(false);
  const [exportingId, setExportingId] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    try {
      setLoading(true);
      const data = await listDatasets(projectId, module, search || undefined);
      setItems(data.items);
    } catch (e) {
      toast.error(`加载数据集失败: ${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [projectId, module, search]);

  React.useEffect(() => {
    const timer = window.setTimeout(load, 200);
    return () => window.clearTimeout(timer);
  }, [load]);

  const handleDelete = async () => {
    if (!deleteTarget) return;
    try {
      setDeleting(true);
      await deleteDataset(projectId, deleteTarget.id);
      toast.success(`数据集「${deleteTarget.name}」已删除`);
      setDeleteTarget(null);
      load();
    } catch (e) {
      toast.error(`删除失败: ${(e as Error).message}`);
    } finally {
      setDeleting(false);
    }
  };

  const handleExport = async (d: DatasetItem, format: DatasetExportFormat) => {
    try {
      setExportingId(d.id);
      await exportDataset(projectId, d, format);
      toast.success(`数据集「${d.name}」已开始下载`);
    } catch (e) {
      toast.error(`导出失败: ${(e as Error).message}`);
    } finally {
      setExportingId(null);
    }
  };

  return (
    <div className="flex h-full flex-col gap-4 p-6">
      <div className="flex items-center justify-between gap-3">
        <div className="relative w-72">
          <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
          <Input
            placeholder="按名称搜索数据集..."
            className="pl-8"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" onClick={() => setUploadOpen(true)}>
            <Upload className="mr-2 h-4 w-4" />
            上传数据集
          </Button>
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="mr-2 h-4 w-4" />
            新建数据集
          </Button>
        </div>
      </div>

      <div className="flex-1 overflow-auto rounded-md border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-[220px]">名称</TableHead>
              <TableHead className="w-[90px]">类型</TableHead>
              <TableHead className="w-[80px]">行数</TableHead>
              <TableHead className="w-[160px]">来源文件</TableHead>
              <TableHead>描述</TableHead>
              <TableHead className="w-[160px]">更新时间</TableHead>
              <TableHead className="w-[140px] text-right">操作</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading ? (
              <TableRow>
                <TableCell colSpan={7} className="h-40 text-center">
                  <Loader2 className="mx-auto h-5 w-5 animate-spin text-muted-foreground" />
                </TableCell>
              </TableRow>
            ) : items.length === 0 ? (
              <TableRow>
                <TableCell colSpan={7} className="h-40 text-center">
                  <div className="flex flex-col items-center gap-2 text-muted-foreground">
                    <Inbox className="h-8 w-8" />
                    <span>{search ? "没有匹配的数据集" : "暂无数据集,点击右上角新建或上传"}</span>
                  </div>
                </TableCell>
              </TableRow>
            ) : (
              items.map((d) => (
                <TableRow key={d.id}>
                  <TableCell className="font-medium">{d.name}</TableCell>
                  <TableCell>
                    <Badge variant="secondary" className={KIND_BADGE[d.kind]}>
                      {d.kind_label}
                    </Badge>
                  </TableCell>
                  <TableCell>{d.kind === "table" ? (d.row_count ?? 0) : "—"}</TableCell>
                  <TableCell className="text-muted-foreground">
                    {d.source_filename || "—"}
                  </TableCell>
                  <TableCell className="max-w-0 truncate text-muted-foreground">
                    {d.description || "—"}
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {new Date(d.updated_at).toLocaleString("zh-CN", { hour12: false })}
                  </TableCell>
                  <TableCell className="text-right">
                    {d.kind === "table" ? (
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button
                            variant="ghost"
                            size="icon"
                            title="导出"
                            disabled={exportingId === d.id}
                          >
                            {exportingId === d.id ? (
                              <Loader2 className="h-4 w-4 animate-spin" />
                            ) : (
                              <Download className="h-4 w-4" />
                            )}
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem onClick={() => handleExport(d, "xlsx")}>
                            <FileSpreadsheet className="mr-2 h-4 w-4" />
                            导出 Excel (.xlsx)
                          </DropdownMenuItem>
                          <DropdownMenuItem onClick={() => handleExport(d, "csv")}>
                            <FileText className="mr-2 h-4 w-4" />
                            导出 CSV (.csv)
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    ) : (
                      <Button
                        variant="ghost"
                        size="icon"
                        title={d.kind === "json" ? "导出 JSON" : "导出文本"}
                        disabled={exportingId === d.id}
                        onClick={() => handleExport(d, "raw")}
                      >
                        {exportingId === d.id ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Download className="h-4 w-4" />
                        )}
                      </Button>
                    )}
                    <Button
                      variant="ghost"
                      size="icon"
                      title="查看 / 编辑"
                      onClick={() => setEditTarget(d)}
                    >
                      <Pencil className="h-4 w-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon"
                      title="删除"
                      onClick={() => setDeleteTarget(d)}
                    >
                      <Trash2 className="h-4 w-4 text-destructive" />
                    </Button>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>

      <CreateDatasetDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        projectId={projectId}
        module={module}
        onCreated={load}
      />
      <UploadDatasetDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        projectId={projectId}
        module={module}
        onUploaded={load}
      />
      <EditDatasetDialog
        target={editTarget}
        onClose={() => setEditTarget(null)}
        projectId={projectId}
        onSaved={load}
      />

      <ConfirmDeleteDialog
        open={!!deleteTarget}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title="删除数据集"
        description={deleteTarget ? `确认删除数据集「${deleteTarget.name}」吗?此操作不可恢复。` : undefined}
        targetLabel={deleteTarget?.name}
        confirmLabel="删除"
        cancelLabel="取消"
        busy={deleting}
        busyLabel="正在删除…"
        onConfirm={handleDelete}
      />
    </div>
  );
}

function validateContent(kind: string, content: string): string | null {
  if (!content.trim()) return "内容不能为空";
  if (kind === "json") {
    try {
      JSON.parse(content);
    } catch (e) {
      return `内容不是合法 JSON: ${(e as Error).message}`;
    }
  }
  if (kind === "table") {
    try {
      const rows = JSON.parse(content);
      if (!Array.isArray(rows) || rows.some((r) => typeof r !== "object" || r === null || Array.isArray(r))) {
        return "表格数据集内容必须是 JSON 行数组(如 [{\"列1\": \"值1\"}])";
      }
    } catch (e) {
      return `内容不是合法 JSON: ${(e as Error).message}`;
    }
  }
  return null;
}

function CreateDatasetDialog({
  open,
  onOpenChange,
  projectId,
  module,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  module: DatasetModule;
  onCreated: () => void;
}) {
  const [name, setName] = React.useState("");
  const [kind, setKind] = React.useState<"json" | "text">("json");
  const [description, setDescription] = React.useState("");
  const [content, setContent] = React.useState("");
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setName("");
      setKind("json");
      setDescription("");
      setContent("");
    }
  }, [open]);

  const handleSubmit = async () => {
    if (!name.trim()) {
      toast.error("请输入数据集名称");
      return;
    }
    const err = validateContent(kind, content);
    if (err) {
      toast.error(err);
      return;
    }
    try {
      setSaving(true);
      await createDataset(projectId, {
        module,
        name: name.trim(),
        kind,
        content,
        description: description.trim() || undefined,
      });
      toast.success(`数据集「${name.trim()}」已创建`);
      onOpenChange(false);
      onCreated();
    } catch (e) {
      toast.error(`创建失败: ${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>新建数据集</DialogTitle>
          <DialogDescription>手工录入 JSON 或文本格式的数据;Excel/CSV 请使用「上传数据集」。</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-2">
          <div className="grid grid-cols-2 gap-4">
            <div className="grid gap-2">
              <Label htmlFor="ds-name">名称 *</Label>
              <Input
                id="ds-name"
                placeholder="如: 用户信息集"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div className="grid gap-2">
              <Label>格式 *</Label>
              <Select value={kind} onValueChange={(v) => setKind(v as "json" | "text")}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="json">JSON</SelectItem>
                  <SelectItem value="text">文本</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-2">
            <Label htmlFor="ds-desc">描述</Label>
            <Input
              id="ds-desc"
              placeholder="用途说明(可选)"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor="ds-content">内容 *</Label>
            <Textarea
              id="ds-content"
              className="h-56 font-mono text-xs"
              placeholder={kind === "json" ? '{\n  "users": [{"id": 1, "name": "张三"}]\n}' : "每行一条数据..."}
              value={content}
              onChange={(e) => setContent(e.target.value)}
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>取消</Button>
          <Button onClick={handleSubmit} disabled={saving}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
            创建
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function UploadDatasetDialog({
  open,
  onOpenChange,
  projectId,
  module,
  onUploaded,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  module: DatasetModule;
  onUploaded: () => void;
}) {
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [file, setFile] = React.useState<File | null>(null);
  const [saving, setSaving] = React.useState(false);
  const fileInputRef = React.useRef<HTMLInputElement>(null);

  React.useEffect(() => {
    if (open) {
      setName("");
      setDescription("");
      setFile(null);
    }
  }, [open]);

  const handleFile = (f: File | null) => {
    if (!f) return;
    const lower = f.name.toLowerCase();
    if (!lower.endsWith(".xlsx") && !lower.endsWith(".csv")) {
      toast.error("仅支持 .xlsx / .csv 文件");
      return;
    }
    setFile(f);
    if (!name.trim()) {
      setName(f.name.replace(/\.(xlsx|csv)$/i, ""));
    }
  };

  const handleSubmit = async () => {
    if (!name.trim()) {
      toast.error("请输入数据集名称");
      return;
    }
    if (!file) {
      toast.error("请选择要上传的文件");
      return;
    }
    try {
      setSaving(true);
      const created = await uploadDataset(projectId, {
        module,
        name: name.trim(),
        description: description.trim() || undefined,
        file,
      });
      toast.success(`数据集「${created.name}」已上传,解析出 ${created.row_count ?? 0} 行`);
      onOpenChange(false);
      onUploaded();
    } catch (e) {
      toast.error(`上传失败: ${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>上传数据集</DialogTitle>
          <DialogDescription>支持 Excel(.xlsx)或 CSV(.csv),首行作为表头解析为表格数据集。</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-2">
          <div className="grid gap-2">
            <Label htmlFor="up-name">名称 *</Label>
            <Input
              id="up-name"
              placeholder="如: 用户参数表"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor="up-desc">描述</Label>
            <Input
              id="up-desc"
              placeholder="用途说明(可选)"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label>文件 *</Label>
            <input
              ref={fileInputRef}
              type="file"
              accept=".xlsx,.csv"
              className="hidden"
              onChange={(e) => handleFile(e.target.files?.[0] ?? null)}
            />
            <Button
              variant="outline"
              className="justify-start"
              onClick={() => fileInputRef.current?.click()}
            >
              <FileUp className="mr-2 h-4 w-4" />
              {file ? file.name : "选择 .xlsx / .csv 文件"}
            </Button>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>取消</Button>
          <Button onClick={handleSubmit} disabled={saving}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
            上传
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function EditDatasetDialog({
  target,
  onClose,
  projectId,
  onSaved,
}: {
  target: DatasetItem | null;
  onClose: () => void;
  projectId: string;
  onSaved: () => void;
}) {
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [content, setContent] = React.useState("");
  const [loadingDetail, setLoadingDetail] = React.useState(false);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (!target) return;
    setName(target.name);
    setDescription(target.description || "");
    setContent("");
    setLoadingDetail(true);
    getDataset(projectId, target.id)
      .then((d) => {
        setName(d.name);
        setDescription(d.description || "");
        setContent(d.content);
      })
      .catch((e) => toast.error(`加载数据集内容失败: ${(e as Error).message}`))
      .finally(() => setLoadingDetail(false));
  }, [target, projectId]);

  const handleSubmit = async () => {
    if (!target) return;
    if (!name.trim()) {
      toast.error("请输入数据集名称");
      return;
    }
    const err = validateContent(target.kind, content);
    if (err) {
      toast.error(err);
      return;
    }
    try {
      setSaving(true);
      await updateDataset(projectId, target.id, {
        name: name.trim(),
        content,
        description: description.trim() || undefined,
      });
      toast.success(`数据集「${name.trim()}」已保存`);
      onClose();
      onSaved();
    } catch (e) {
      toast.error(`保存失败: ${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={!!target} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>
            编辑数据集{target ? ` · ${target.kind_label}` : ""}
          </DialogTitle>
          <DialogDescription>
            {target?.kind === "table"
              ? `来源: ${target.source_filename || "手工录入"};内容需保持 JSON 行数组格式。`
              : "修改名称、描述或内容后保存。"}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-2">
          <div className="grid grid-cols-2 gap-4">
            <div className="grid gap-2">
              <Label htmlFor="edit-name">名称 *</Label>
              <Input id="edit-name" value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="edit-desc">描述</Label>
              <Input
                id="edit-desc"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>
          </div>
          <div className="grid gap-2">
            <Label htmlFor="edit-content">内容 *</Label>
            {loadingDetail ? (
              <div className="flex h-56 items-center justify-center rounded-md border">
                <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
              </div>
            ) : (
              <Textarea
                id="edit-content"
                className="h-56 font-mono text-xs"
                value={content}
                onChange={(e) => setContent(e.target.value)}
              />
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>取消</Button>
          <Button onClick={handleSubmit} disabled={saving || loadingDetail}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
            保存
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
