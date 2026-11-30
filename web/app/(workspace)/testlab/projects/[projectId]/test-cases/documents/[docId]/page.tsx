"use client";

/**
 * 测试文档编辑器页(参考 co-writer/[id])
 */

import * as React from "react";
import { useParams, useRouter } from "next/navigation";
import { toast } from "sonner";
import { ArrowLeft, Download, Loader2, Save } from "lucide-react";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { useShellTitle } from "@/features/testlab/legacy/components/layout";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { Skeleton } from "@/features/testlab/legacy/components/ui/skeleton";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { testcaseGenApi, type CaseDocument } from "@/features/testlab/legacy/lib/api/testcase-gen";

export default function DocumentEditorPage() {
  const params = useParams();
  const router = useRouter();
  const projectId = params.projectId as string;
  const docId = params.docId as string;

  const [doc, setDoc] = React.useState<CaseDocument | null>(null);
  const [title, setTitle] = React.useState("");
  const [content, setContent] = React.useState("");
  const [loading, setLoading] = React.useState(true);
  const [saving, setSaving] = React.useState(false);
  const [exporting, setExporting] = React.useState(false);
  const dirtyRef = React.useRef(false);

  useShellTitle(doc?.title || "测试文档");

  React.useEffect(() => {
    (async () => {
      setLoading(true);
      try {
        const d = await testcaseGenApi.getDocument(projectId, docId);
        setDoc(d);
        setTitle(d.title ?? "");
        setContent(d.content || "");
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "加载文档失败");
      } finally {
        setLoading(false);
      }
    })();
  }, [projectId, docId]);

  const save = async () => {
    setSaving(true);
    try {
      const d = await testcaseGenApi.updateDocument(projectId, docId, {
        title: title.trim() || "未命名文档",
        content,
      });
      setDoc(d);
      dirtyRef.current = false;
      toast.success("已保存");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const exportDocx = async () => {
    setExporting(true);
    try {
      if (dirtyRef.current) {
        const d = await testcaseGenApi.updateDocument(projectId, docId, {
          title: title.trim() || "未命名文档",
          content,
        });
        setDoc(d);
        dirtyRef.current = false;
      }
      const res = await fetch(`/api/v2/projects/${projectId}/testcase/documents/export/docx`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ document_id: docId }),
      });
      if (!res.ok) {
        const json = await res.json().catch(() => null);
        throw new Error(json?.message || "导出失败");
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${title.trim() || "document"}.docx`;
      a.click();
      URL.revokeObjectURL(url);
      toast.success("已导出 Word 文档");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "导出失败");
    } finally {
      setExporting(false);
    }
  };

  return (
    <>
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => router.push(`/testlab/projects/${projectId}/test-cases/documents`)}
          >
            <ArrowLeft className="mr-1 h-4 w-4" />
            返回
          </Button>
          {doc && (
            <span className="text-sm text-muted-foreground">
              更新于 {new Date(doc.updated_at ?? doc.created_at ?? "").toLocaleString("zh-CN")}
            </span>
          )}
          {dirtyRef.current && <Badge variant="secondary">未保存</Badge>}
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={exportDocx} disabled={exporting || loading}>
            {exporting ? (
              <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
            ) : (
              <Download className="mr-1.5 h-4 w-4" />
            )}
            导出 Word
          </Button>
          <Button size="sm" onClick={save} disabled={saving || loading}>
            {saving ? (
              <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
            ) : (
              <Save className="mr-1.5 h-4 w-4" />
            )}
            保存
          </Button>
        </div>
      </div>

      {loading ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-10" />
          <Skeleton className="h-[520px]" />
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <Input
            value={title}
            onChange={(e) => {
              setTitle(e.target.value);
              dirtyRef.current = true;
            }}
            placeholder="文档标题"
            className="text-base font-medium"
          />
          <Textarea
            value={content}
            onChange={(e) => {
              setContent(e.target.value);
              dirtyRef.current = true;
            }}
            placeholder="使用 Markdown 编写测试文档,# 表示标题。"
            className="min-h-[560px] font-mono text-sm"
          />
        </div>
      )}
    </>
  );
}
