"use client";

/**
 * 测试文档列表页(参考 co-writer)
 */

import * as React from "react";
import { useParams, useRouter } from "next/navigation";
import { toast } from "sonner";
import {
  FileText,
  FilePlus2,
  FileUp,
  LayoutTemplate,
  Loader2,
  Trash2,
} from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/features/testlab/legacy/components/ui/card";
import { Skeleton } from "@/features/testlab/legacy/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/features/testlab/legacy/components/ui/alert-dialog";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { testcaseGenApi, type CaseDocument, type DocTemplate } from "@/features/testlab/legacy/lib/api/testcase-gen";

const SOURCE_LABELS: Record<string, string> = {
  manual: "草稿",
  template: "模板",
  import: "导入",
};

export default function CaseDocumentsPage() {
  const params = useParams();
  const router = useRouter();
  const projectId = params.projectId as string;

  const [docs, setDocs] = React.useState<CaseDocument[]>([]);
  const [loading, setLoading] = React.useState(true);

  const [importOpen, setImportOpen] = React.useState(false);
  const [importFile, setImportFile] = React.useState<File | null>(null);
  const [importTitle, setImportTitle] = React.useState("");
  const [importing, setImporting] = React.useState(false);

  const [tplOpen, setTplOpen] = React.useState(false);
  const [templates, setTemplates] = React.useState<DocTemplate[]>([]);
  const [tplKey, setTplKey] = React.useState("");
  const [tplTitle, setTplTitle] = React.useState("");
  const [tplCreating, setTplCreating] = React.useState(false);

  const [deleteTarget, setDeleteTarget] = React.useState<CaseDocument | null>(null);
  const [deleting, setDeleting] = React.useState(false);

  const loadDocs = React.useCallback(async () => {
    setLoading(true);
    try {
      const res = await testcaseGenApi.listDocuments(projectId);
      setDocs(res.documents);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "加载文档失败");
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  React.useEffect(() => {
    loadDocs();
  }, [loadDocs]);

  const createDraft = async () => {
    try {
      const doc = await testcaseGenApi.createDocument(projectId, {
        title: "未命名文档",
        content: "# 未命名文档\n\n",
        source: "manual",
      });
      router.push(`/testlab/projects/${projectId}/test-cases/documents/${doc.id}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "创建失败");
    }
  };

  const doImport = async () => {
    if (!importFile) {
      toast.error("请选择 .docx 文件");
      return;
    }
    setImporting(true);
    try {
      const fd = new FormData();
      fd.append("file", importFile);
      if (importTitle.trim()) fd.append("title", importTitle.trim());
      const res = await fetch(
        `/api/v2/projects/${projectId}/testcase/documents/import/docx`,
        { method: "POST", credentials: "include", body: fd }
      );
      const json = await res.json();
      if (!res.ok || json.code !== 201) throw new Error(json.message || "导入失败");
      toast.success("导入成功");
      setImportOpen(false);
      setImportFile(null);
      setImportTitle("");
      router.push(`/testlab/projects/${projectId}/test-cases/documents/${json.data.id}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "导入失败");
    } finally {
      setImporting(false);
    }
  };

  const openTemplates = async () => {
    setTplOpen(true);
    try {
      const res = await testcaseGenApi.getDocTemplates(projectId);
      const list = res.templates;
      setTemplates(list);
      if (list[0]) {
        setTplKey(list[0].key);
        setTplTitle(list[0].name);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "加载模板失败");
    }
  };

  const createFromTemplate = async () => {
    if (!tplKey) return;
    setTplCreating(true);
    try {
      const doc = await testcaseGenApi.createDocument(projectId, {
        title: tplTitle.trim() || "从模板创建",
        source: "template",
        template_key: tplKey,
      });
      setTplOpen(false);
      router.push(`/testlab/projects/${projectId}/test-cases/documents/${doc.id}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "创建失败");
    } finally {
      setTplCreating(false);
    }
  };

  const doDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await testcaseGenApi.deleteDocument(projectId, deleteTarget.id);
      toast.success("已删除");
      setDeleteTarget(null);
      loadDocs();
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">测试文档</h2>
          <p className="text-sm text-muted-foreground">管理你的 Markdown 草稿与项目</p>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={() => setImportOpen(true)}>
            <FileUp className="mr-1.5 h-4 w-4" />
            导入 Word
          </Button>
          <Button variant="outline" size="sm" onClick={openTemplates}>
            <LayoutTemplate className="mr-1.5 h-4 w-4" />
            从模板创建
          </Button>
          <Button size="sm" onClick={createDraft}>
            <FilePlus2 className="mr-1.5 h-4 w-4" />
            新建草稿
          </Button>
        </div>
      </div>

      {loading ? (
        <div className="testlab-card-grid">
          {[1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-28" />
          ))}
        </div>
      ) : docs.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center gap-3 py-16 text-muted-foreground">
            <FileText className="h-10 w-10" />
            <p>新建一个 Markdown 草稿开始写作。</p>
            <Button onClick={createDraft}>新建草稿</Button>
          </CardContent>
        </Card>
      ) : (
        <div className="testlab-card-grid">
          {docs.map((d) => (
            <Card
              key={d.id}
              className="cursor-pointer transition-colors hover:border-primary/50"
              onClick={() =>
                router.push(`/testlab/projects/${projectId}/test-cases/documents/${d.id}`)
              }
            >
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center justify-between text-base">
                  <span className="truncate">{d.title}</span>
                  <Badge variant="outline">{SOURCE_LABELS[d.source] || d.source}</Badge>
                </CardTitle>
                <CardDescription>
                  更新于 {new Date(d.updated_at ?? d.created_at ?? "").toLocaleString("zh-CN")}
                </CardDescription>
              </CardHeader>
              <CardContent className="flex justify-end">
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-destructive"
                  onClick={(e) => {
                    e.stopPropagation();
                    setDeleteTarget(d);
                  }}
                >
                  <Trash2 className="mr-1 h-4 w-4" />
                  删除
                </Button>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <Dialog open={importOpen} onOpenChange={setImportOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>导入 Word 文档</DialogTitle>
          </DialogHeader>
          <div className="flex flex-col gap-3">
            <Input
              placeholder="文档标题(留空则使用文件名)"
              value={importTitle}
              onChange={(e) => setImportTitle(e.target.value)}
            />
            <Input
              type="file"
              accept=".docx"
              onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
            />
            <p className="text-xs text-muted-foreground">
              Word 中的标题会转换为 Markdown 标题(#),其余内容转换为段落。
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setImportOpen(false)}>
              取消
            </Button>
            <Button onClick={doImport} disabled={importing}>
              {importing && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              导入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={tplOpen} onOpenChange={setTplOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>从模板创建</DialogTitle>
          </DialogHeader>
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              {templates.map((t) => (
                <button
                  key={t.key}
                  type="button"
                  onClick={() => {
                    setTplKey(t.key);
                    setTplTitle(t.name);
                  }}
                  className={`rounded-md border px-3 py-2 text-left text-sm ${
                    tplKey === t.key ? "border-primary bg-primary/5" : ""
                  }`}
                >
                  {t.name}
                </button>
              ))}
            </div>
            <Input
              placeholder="文档标题"
              value={tplTitle}
              onChange={(e) => setTplTitle(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setTplOpen(false)}>
              取消
            </Button>
            <Button onClick={createFromTemplate} disabled={tplCreating || !tplKey}>
              {tplCreating && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              创建
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <AlertDialog open={!!deleteTarget} onOpenChange={(o) => !o && setDeleteTarget(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除文档</AlertDialogTitle>
            <AlertDialogDescription>
              确定删除「{deleteTarget?.title}」吗?此操作不可恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction
              onClick={doDelete}
              disabled={deleting}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {deleting ? "删除中..." : "删除"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
