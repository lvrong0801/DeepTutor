"use client";

import * as React from "react";
import { Loader2, Search, Inbox, Gauge } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/features/testlab/legacy/components/ui/dialog";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Checkbox } from "@/features/testlab/legacy/components/ui/checkbox";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import {
  listAPIEndpoints,
  type APIEndpoint,
} from "@/features/testlab/legacy/lib/api/api-endpoints";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { toast } from "sonner";

const methodColors: Record<string, string> = {
  GET: "bg-blue-100 text-blue-700 dark:bg-blue-900 dark:text-blue-300",
  POST: "bg-green-100 text-green-700 dark:bg-green-900 dark:text-green-300",
  PUT: "bg-orange-100 text-orange-700 dark:bg-orange-900 dark:text-orange-300",
  PATCH: "bg-yellow-100 text-yellow-700 dark:bg-yellow-900 dark:text-yellow-300",
  DELETE: "bg-red-100 text-red-700 dark:bg-red-900 dark:text-red-300",
};

const changeStatusBadge: Record<string, { label: string; className: string }> = {
  new: { label: "新增", className: "border-green-500 bg-green-50 text-green-700" },
  changed: { label: "已变更", className: "border-orange-500 bg-orange-50 text-orange-700" },
  removed: { label: "已移除", className: "border-gray-400 bg-gray-100 text-gray-500" },
};

export function EndpointPickerDialog({
  projectId,
  open,
  onOpenChange,
  onPick,
  onBatchCreate,
}: {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 单选:预填表单建场景(保留原交互) */
  onPick: (endpoint: APIEndpoint) => void;
  /** 多选:勾选 N 个接口批量建场景;host 非空时拼到 path 前 */
  onBatchCreate: (endpoints: APIEndpoint[], host: string) => Promise<void>;
}) {
  const [endpoints, setEndpoints] = React.useState<APIEndpoint[] | null>(null);
  const [search, setSearch] = React.useState("");
  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [host, setHost] = React.useState("");
  const [creating, setCreating] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    setEndpoints(null);
    setSearch("");
    setSelected(new Set());
    setCreating(false);
    listAPIEndpoints(projectId)
      .then(setEndpoints)
      .catch((e) => {
        toast.error("加载接口列表失败: " + (e as Error).message);
        setEndpoints([]);
      });
  }, [open, projectId]);

  const visible = React.useMemo(() => {
    const list = endpoints ?? [];
    const kw = search.trim().toLowerCase();
    if (!kw) return list;
    return list.filter(
      (e) =>
        e.path.toLowerCase().includes(kw) ||
        (e.display_name ?? "").toLowerCase().includes(kw) ||
        (e.summary ?? "").toLowerCase().includes(kw) ||
        e.method.toLowerCase().includes(kw)
    );
  }, [endpoints, search]);

  const toggle = (id: string) => {
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const visibleIds = visible.map((e) => e.id);
  const allVisibleSelected =
    visibleIds.length > 0 && visibleIds.every((id) => selected.has(id));
  const toggleAllVisible = () => {
    setSelected((s) => {
      const next = new Set(s);
      if (allVisibleSelected) visibleIds.forEach((id) => next.delete(id));
      else visibleIds.forEach((id) => next.add(id));
      return next;
    });
  };

  const runBatch = async () => {
    const picked = (endpoints ?? []).filter((e) => selected.has(e.id));
    if (picked.length === 0) return;
    setCreating(true);
    try {
      await onBatchCreate(picked, host.trim());
      setSelected(new Set());
    } finally {
      setCreating(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-hidden flex flex-col">
        <DialogHeader>
          <DialogTitle>从 API 接口库选择压测目标</DialogTitle>
          <DialogDescription>
            「建场景」预填表单逐个创建;勾选多个后点底部「批量建场景」一次建多个(business 类别)
          </DialogDescription>
        </DialogHeader>

        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索路径 / 名称 / 方法"
              className="pl-8"
            />
          </div>
          {visibleIds.length > 0 && (
            <label className="flex shrink-0 items-center gap-1.5 text-sm text-muted-foreground cursor-pointer select-none">
              <Checkbox
                checked={allVisibleSelected}
                onCheckedChange={toggleAllVisible}
              />
              全选
            </label>
          )}
        </div>

        <div className="flex-1 overflow-y-auto pr-1">
          {endpoints === null ? (
            <div className="flex items-center justify-center py-16">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            </div>
          ) : visible.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-muted-foreground">
              <Inbox className="mb-3 h-10 w-10" />
              <p className="text-sm">
                {(endpoints?.length ?? 0) === 0
                  ? "接口库为空,请先在「API 测试」模块导入 OpenAPI 文档"
                  : "没有匹配的接口"}
              </p>
            </div>
          ) : (
            <div className="space-y-2 pb-1">
              {visible.map((ep) => {
                const change = ep.change_status ? changeStatusBadge[ep.change_status] : undefined;
                const checked = selected.has(ep.id);
                return (
                  <div
                    key={ep.id}
                    className={cn(
                      "flex items-center gap-3 rounded-lg border p-3 hover:bg-accent/50 transition-all cursor-pointer",
                      ep.change_status === "removed" && "opacity-60 border-dashed",
                      checked && "border-primary bg-accent/60"
                    )}
                    onClick={() => toggle(ep.id)}
                  >
                    <Checkbox
                      checked={checked}
                      onCheckedChange={() => toggle(ep.id)}
                      onClick={(e) => e.stopPropagation()}
                    />
                    <Badge
                      className={cn(
                        "shrink-0 font-mono text-xs",
                        methodColors[ep.method] || "bg-gray-100 text-gray-700"
                      )}
                    >
                      {ep.method}
                    </Badge>
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-sm font-medium">
                          {ep.display_name || ep.summary || ep.path}
                        </span>
                        {change && (
                          <Badge variant="outline" className={cn("shrink-0 text-xs", change.className)}>
                            {change.label}
                          </Badge>
                        )}
                      </div>
                      <p className="mt-0.5 truncate font-mono text-xs text-muted-foreground">
                        {ep.path}
                      </p>
                    </div>
                    {ep.tag_group && (
                      <span className="hidden shrink-0 text-xs text-muted-foreground sm:block">
                        {ep.tag_group}
                      </span>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={(e) => {
                        e.stopPropagation();
                        onPick(ep);
                      }}
                    >
                      <Gauge className="mr-1 h-3.5 w-3.5" />
                      建场景
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {selected.size > 0 && (
          <div className="flex items-center gap-2 border-t pt-3">
            <span className="shrink-0 text-sm text-muted-foreground">
              已选 <span className="font-medium text-foreground">{selected.size}</span> 个
            </span>
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              placeholder="目标主机(可选,如 http://127.0.0.1:8002;留空则只带路径)"
              className="flex-1"
              disabled={creating}
            />
            <Button onClick={runBatch} disabled={creating}>
              {creating ? (
                <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
              ) : (
                <Gauge className="mr-1.5 h-4 w-4" />
              )}
              批量建场景
            </Button>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
