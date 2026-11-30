/**
 * API 用例 AI 智能生成对话框
 *
 * 浓缩原「用例设计」页左侧选择与配置区:
 * 接口多选(分组/搜索)+ 生成方式 + 补充要求 → 拼 prompt 交 AI 助手驱动四阶段管线,
 * 过程与交互在 AI 助手对话中呈现
 */
"use client";

import * as React from "react";
import { Sparkles, Loader2, Search } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Label } from "@/features/testlab/legacy/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/features/testlab/legacy/components/ui/radio-group";
import { Textarea } from "@/features/testlab/legacy/components/ui/textarea";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { listAPIEndpoints, type APIEndpoint } from "@/features/testlab/legacy/lib/api/api-endpoints";

type GenModeOption = "single" | "combined" | "incremental";

const MODE_LABELS: Record<GenModeOption, string> = {
  single: "单接口生成",
  combined: "组合场景生成",
  incremental: "增量生成",
};

const METHOD_COLORS: Record<string, string> = {
  GET: "bg-green-100 text-green-700",
  POST: "bg-blue-100 text-blue-700",
  PUT: "bg-yellow-100 text-yellow-700",
  PATCH: "bg-orange-100 text-orange-700",
  DELETE: "bg-red-100 text-red-700",
};

interface APICaseGenDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  /** 拼好 prompt 后交给上层 openChat */
  onGenerate: (prompt: string) => void;
}

export function APICaseGenDialog({
  open,
  onOpenChange,
  projectId,
  onGenerate,
}: APICaseGenDialogProps) {
  const [endpoints, setEndpoints] = React.useState<APIEndpoint[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [epSearch, setEpSearch] = React.useState("");
  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [mode, setMode] = React.useState<GenModeOption>("single");
  const [notes, setNotes] = React.useState("");

  // 打开对话框时加载接口
  React.useEffect(() => {
    if (!open) return;
    setLoading(true);
    listAPIEndpoints(projectId)
      .then((list) => {
        setEndpoints(list);
        // 增量模式默认勾选新增/变更接口
        setSelected(
          mode === "incremental"
            ? new Set(list.filter((ep) => ep.change_status === "new" || ep.change_status === "changed").map((ep) => ep.id))
            : new Set()
        );
      })
      .catch((e) => toast.error("加载接口列表失败: " + (e as Error).message))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, projectId]);

  const affected = React.useMemo(
    () => endpoints.filter((ep) => ep.change_status === "new" || ep.change_status === "changed"),
    [endpoints]
  );

  const kw = epSearch.trim().toLowerCase();
  const visibleEndpoints = React.useMemo(() => {
    const base = mode === "incremental" ? affected : endpoints;
    if (!kw) return base;
    return base.filter((ep) =>
      (ep.method || "").toLowerCase().includes(kw) ||
      (ep.path || "").toLowerCase().includes(kw) ||
      (ep.summary || "").toLowerCase().includes(kw) ||
      (ep.display_name || "").toLowerCase().includes(kw) ||
      (ep.tag_group || "").toLowerCase().includes(kw)
    );
  }, [mode, affected, endpoints, kw]);

  const grouped = React.useMemo(() => {
    const map = new Map<string, APIEndpoint[]>();
    for (const ep of visibleEndpoints) {
      const key = ep.tag_group || "未分组";
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(ep);
    }
    return Array.from(map.entries());
  }, [visibleEndpoints]);

  const toggleEndpoint = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleGroup = (list: APIEndpoint[]) => {
    setSelected((prev) => {
      const next = new Set(prev);
      const allIn = list.every((ep) => next.has(ep.id));
      if (allIn) list.forEach((ep) => next.delete(ep.id));
      else list.forEach((ep) => next.add(ep.id));
      return next;
    });
  };

  const handleModeChange = (v: string) => {
    const m = v as GenModeOption;
    setMode(m);
    if (m === "incremental") {
      setSelected(new Set(affected.map((ep) => ep.id)));
    }
  };

  const resetForm = () => {
    setEpSearch("");
    setSelected(new Set());
    setMode("single");
    setNotes("");
  };

  const handleOpenChange = (next: boolean) => {
    if (!next) resetForm();
    onOpenChange(next);
  };

  const handleGenerate = () => {
    if (selected.size === 0) {
      toast.error(
        mode === "incremental"
          ? "暂无新增或变更的接口;请先在「接口管理」导入/刷新 OpenAPI"
          : "请先选择至少一个接口"
      );
      return;
    }

    const ids = Array.from(selected);
    const picked = endpoints.filter((ep) => selected.has(ep.id));
    const endpointLines = picked
      .map((ep) => `  - ${ep.id} | ${ep.method} ${ep.path} | ${ep.summary || ep.display_name || ""}`)
      .join("\n");
    const notesText = notes.trim();

    const prompt = `请使用 start_case_gen_task 工具为以下接口批量生成 API 测试用例(四阶段管线)。

- 生成方式 mode: "${mode}"(${MODE_LABELS[mode]})
- 接口 endpoint_ids(${ids.length} 个):
${endpointLines}
${notesText ? `- 补充要求 notes: ${notesText}` : ""}

启动任务后立即用 get_case_gen_progress 轮询进度并逐阶段播报;完成后汇总生成的场景与用例编号。`;

    onGenerate(prompt);
    resetForm();
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-[720px] max-h-[88vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="h-5 w-5 text-blue-500" />
            AI 智能生成 API 测试用例
          </DialogTitle>
          <DialogDescription>
            选择接口与生成方式,AI 助手将按「接口调研 → 提取测试点 → 生成用例 → 生成脚本」四阶段管线执行,过程在对话中实时呈现
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-2">
          {/* 接口选择 */}
          <div className="rounded-lg border bg-card">
            <div className="flex items-center justify-between border-b p-3">
              <span className="text-sm font-medium">
                {mode === "incremental" ? (
                  <>
                    变更扫描({selected.size}/{affected.length})
                    <span className="ml-2 text-xs font-normal text-muted-foreground">
                      共 {endpoints.length} 个接口
                    </span>
                  </>
                ) : (
                  <>
                    选择接口({selected.size}/{endpoints.length})
                  </>
                )}
              </span>
              {selected.size > 0 && (
                <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setSelected(new Set())}>
                  清空
                </Button>
              )}
            </div>
            {!loading && endpoints.length > 0 && (
              <div className="border-b p-2">
                <div className="relative">
                  <Search className="absolute left-2.5 top-2 h-3.5 w-3.5 text-muted-foreground" />
                  <Input
                    value={epSearch}
                    onChange={(e) => setEpSearch(e.target.value)}
                    placeholder="搜索路径 / 名称 / 方法 / 分组"
                    className="h-7 pl-8 text-xs"
                  />
                </div>
              </div>
            )}
            <ScrollArea className="h-[260px]">
              {loading ? (
                <div className="flex items-center justify-center py-12">
                  <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                </div>
              ) : endpoints.length === 0 ? (
                <div className="py-12 text-center text-sm text-muted-foreground">
                  暂无接口,请先在「接口管理」导入 OpenAPI
                </div>
              ) : visibleEndpoints.length === 0 ? (
                <div className="py-12 text-center text-sm text-muted-foreground">
                  {kw ? "无匹配接口,换个关键字试试" : `全部 ${endpoints.length} 个接口均无新增或变更`}
                </div>
              ) : (
                <div className="p-2">
                  {grouped.map(([group, list]) => (
                    <div key={group} className="mb-2">
                      <div
                        className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-xs font-medium text-muted-foreground hover:bg-muted"
                        onClick={() => toggleGroup(list)}
                      >
                        <Checkbox checked={list.length > 0 && list.every((ep) => selected.has(ep.id))} className="pointer-events-none" />
                        <span>{group}({list.length})</span>
                      </div>
                      {list.map((ep) => (
                        <div
                          key={ep.id}
                          className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 pl-7 hover:bg-muted"
                          onClick={() => toggleEndpoint(ep.id)}
                        >
                          <Checkbox checked={selected.has(ep.id)} className="pointer-events-none" />
                          <span
                            className={`inline-flex w-14 justify-center rounded px-1 text-[10px] font-semibold ${METHOD_COLORS[ep.method] ?? "bg-gray-100 text-gray-700"}`}
                          >
                            {ep.method}
                          </span>
                          <span className="flex-1 truncate text-xs" title={ep.path}>
                            {ep.summary || ep.display_name || ep.path}
                          </span>
                          {mode === "incremental" && ep.change_status === "new" && (
                            <Badge variant="outline" className="border-green-500 text-[10px] text-green-700">新增</Badge>
                          )}
                          {mode === "incremental" && ep.change_status === "changed" && (
                            <Badge variant="outline" className="border-orange-500 text-[10px] text-orange-700">变更</Badge>
                          )}
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </ScrollArea>
          </div>

          {/* 生成方式 */}
          <div>
            <div className="mb-2 text-sm font-medium">生成方式</div>
            <RadioGroup value={mode} onValueChange={handleModeChange} className="space-y-2">
              <div className="flex items-start gap-2">
                <RadioGroupItem value="single" id="gen-mode-single" className="mt-0.5" />
                <Label htmlFor="gen-mode-single" className="cursor-pointer text-sm font-normal">
                  <div>单接口生成</div>
                  <div className="text-xs text-muted-foreground">逐接口提取测试点并生成独立用例</div>
                </Label>
              </div>
              <div className="flex items-start gap-2">
                <RadioGroupItem value="combined" id="gen-mode-combined" className="mt-0.5" disabled={selected.size < 2} />
                <Label
                  htmlFor="gen-mode-combined"
                  className={`text-sm font-normal ${selected.size < 2 ? "opacity-50" : "cursor-pointer"}`}
                >
                  <div>组合场景生成</div>
                  <div className="text-xs text-muted-foreground">
                    单接口点之外,额外生成跨接口业务流程场景用例{selected.size < 2 ? "(需选 2 个以上接口)" : ""}
                  </div>
                </Label>
              </div>
              <div className="flex items-start gap-2">
                <RadioGroupItem value="incremental" id="gen-mode-incremental" className="mt-0.5" />
                <Label htmlFor="gen-mode-incremental" className="cursor-pointer text-sm font-normal">
                  <div>增量生成</div>
                  <div className="text-xs text-muted-foreground">
                    扫描全部接口,只为新增/规格变更的接口生成或更新用例,未变更的不动
                  </div>
                </Label>
              </div>
            </RadioGroup>
          </div>

          {/* 补充要求 */}
          <div>
            <div className="mb-1.5 text-sm font-medium">补充要求(可选)</div>
            <Textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="如:重点关注鉴权与分页边界;数据使用测试环境已有账号"
              rows={3}
            />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            onClick={handleGenerate}
            disabled={selected.size === 0}
            className="bg-gradient-to-r from-blue-500 to-cyan-500 hover:from-blue-600 hover:to-cyan-600 text-white border-0"
          >
            <Sparkles className="mr-2 h-4 w-4" />
            {mode === "incremental" ? `增量生成(${selected.size} 个接口)` : "开始生成"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
