"use client";

import * as React from "react";
import {
  Search,
  FileCode,
  Globe,
  Zap,
  Play,
  Clock,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import { Button } from "@/features/testlab/legacy/components/ui/button";
import { Input } from "@/features/testlab/legacy/components/ui/input";
import { Badge } from "@/features/testlab/legacy/components/ui/badge";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";
import type { APIEndpoint } from "@/features/testlab/legacy/lib/api/api-endpoints";

interface APIEndpointListProps {
  endpoints: APIEndpoint[];
  loading: boolean;
  selectedEndpointId?: string | null;
  actualTestCasesCounts?: Record<string, number>;
  onSelectEndpoint: (endpointId: string) => void;
  onSearch: (query: string) => void;
  folderName?: string;
}

// HTTP 方法颜色映射
const methodColors: Record<string, string> = {
  GET: "bg-blue-100 text-blue-700 dark:bg-blue-900 dark:text-blue-300",
  POST: "bg-green-100 text-green-700 dark:bg-green-900 dark:text-green-300",
  PUT: "bg-orange-100 text-orange-700 dark:bg-orange-900 dark:text-orange-300",
  PATCH: "bg-yellow-100 text-yellow-700 dark:bg-yellow-900 dark:text-yellow-300",
  DELETE: "bg-red-100 text-red-700 dark:bg-red-900 dark:text-red-300",
};

// 变更状态徽标样式
const changeStatusConfig: Record<string, { labelKey: string; className: string }> = {
  new: {
    labelKey: "apiTests.changeStatusNew",
    className: "border-green-500 bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-300",
  },
  changed: {
    labelKey: "apiTests.changeStatusChanged",
    className: "border-orange-500 bg-orange-50 text-orange-700 dark:bg-orange-950 dark:text-orange-300",
  },
  removed: {
    labelKey: "apiTests.changeStatusRemoved",
    className: "border-gray-400 bg-gray-100 text-gray-500 dark:bg-gray-800 dark:text-gray-400",
  },
  unchanged: {
    labelKey: "apiTests.changeStatusUnchanged",
    className: "border-gray-300 text-gray-500",
  },
};

export function APIEndpointList({
  endpoints,
  loading,
  selectedEndpointId,
  actualTestCasesCounts = {},
  onSelectEndpoint,
  onSearch,
  folderName,
}: APIEndpointListProps) {
  const { t } = useLanguage();
  const [searchQuery, setSearchQuery] = React.useState("");
  const [statusFilter, setStatusFilter] = React.useState<string | null>(null);

  const handleSearchChange = (value: string) => {
    setSearchQuery(value);
    onSearch(value);
  };

  // 变更状态统计
  const statusCounts = React.useMemo(() => {
    const counts: Record<string, number> = { new: 0, changed: 0, unchanged: 0, removed: 0 };
    for (const ep of endpoints) {
      const s = ep.change_status || "unchanged";
      counts[s] = (counts[s] || 0) + 1;
    }
    return counts;
  }, [endpoints]);

  const visibleEndpoints = React.useMemo(
    () => (statusFilter ? endpoints.filter((ep) => (ep.change_status || "unchanged") === statusFilter) : endpoints),
    [endpoints, statusFilter]
  );

  const showStatusFilter = statusCounts.new + statusCounts.changed + statusCounts.removed > 0;

  if (loading) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary mx-auto mb-4"></div>
          <p className="text-sm text-muted-foreground">{t("common.loading")}</p>
        </div>
      </div>
    );
  }

  if (endpoints.length === 0) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-center">
          <FileCode className="h-16 w-16 text-muted-foreground mx-auto mb-4" />
          <p className="text-lg font-medium mb-2">{t("apiTests.noEndpointData")}</p>
          <p className="text-sm text-muted-foreground mb-4">
            {t("apiTests.noEndpointsInFolder")}
          </p>
          <p className="text-xs text-muted-foreground">
            {t("apiTests.clickToImportAPI")}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col">
      {/* 变更状态筛选 */}
      {showStatusFilter && (
        <div className="flex flex-wrap items-center gap-2 px-4 pt-4">
          <button
            onClick={() => setStatusFilter(null)}
            className={cn(
              "rounded-full border px-3 py-1 text-xs transition-colors",
              statusFilter === null
                ? "border-primary bg-primary/10 text-primary"
                : "text-muted-foreground hover:bg-accent"
            )}
          >
            {t("apiTests.changeFilterAll")} {endpoints.length}
          </button>
          {(["new", "changed", "unchanged", "removed"] as const).map((s) =>
            statusCounts[s] > 0 ? (
              <button
                key={s}
                onClick={() => setStatusFilter(statusFilter === s ? null : s)}
                className={cn(
                  "rounded-full border px-3 py-1 text-xs transition-colors",
                  statusFilter === s
                    ? "border-primary bg-primary/10 text-primary"
                    : "text-muted-foreground hover:bg-accent"
                )}
              >
                {t(changeStatusConfig[s].labelKey)} {statusCounts[s]}
              </button>
            ) : null
          )}
        </div>
      )}

      {/* 接口列表 */}
      <div className="p-4">
        <div className="space-y-2">
          {visibleEndpoints.map((endpoint) => (
            <div
              key={endpoint.id}
              className={cn(
                "group rounded-lg border p-4 hover:bg-accent/50 cursor-pointer transition-all",
                selectedEndpointId === endpoint.id && "bg-accent border-primary",
                endpoint.change_status === "removed" && "opacity-60 border-dashed"
              )}
              onClick={() => onSelectEndpoint(endpoint.id)}
            >
              <div className="flex items-start justify-between mb-3">
                <div className="flex items-center gap-3 flex-1 min-w-0">
                  {/* HTTP 方法标签 */}
                  <Badge
                    className={cn(
                      "shrink-0 font-mono text-xs",
                      methodColors[endpoint.method] || "bg-gray-100 text-gray-700"
                    )}
                  >
                    {endpoint.method}
                  </Badge>

                  {/* 变更状态徽标（unchanged 不展示） */}
                  {endpoint.change_status && endpoint.change_status !== "unchanged" && changeStatusConfig[endpoint.change_status] && (
                    <Badge
                      variant="outline"
                      className={cn("shrink-0 text-xs", changeStatusConfig[endpoint.change_status].className)}
                    >
                      {t(changeStatusConfig[endpoint.change_status].labelKey)}
                    </Badge>
                  )}

                  {/* 接口名称 */}
                  <div className="flex-1 min-w-0">
                    <h3 className="font-medium text-sm truncate">
                      {endpoint.display_name}
                    </h3>
                    <p className="text-xs text-muted-foreground truncate font-mono mt-1">
                      {endpoint.path}
                    </p>
                  </div>
                </div>

                {/* 状态指示器 */}
                {endpoint.last_run_status && (
                  <Badge
                    variant="outline"
                    className={cn(
                      "shrink-0",
                      endpoint.last_run_status === "passed" && "border-green-500 text-green-700",
                      endpoint.last_run_status === "failed" && "border-red-500 text-red-700",
                      endpoint.last_run_status === "running" && "border-blue-500 text-blue-700"
                    )}
                  >
                    {endpoint.last_run_status === "passed" && "✓ " + t("status.passed")}
                    {endpoint.last_run_status === "failed" && "✗ " + t("status.failed")}
                    {endpoint.last_run_status === "running" && "⟳ " + t("status.running")}
                  </Badge>
                )}
              </div>

              {/* 描述 */}
              {endpoint.summary && (
                <p className="text-xs text-muted-foreground line-clamp-2 mb-3">
                  {endpoint.summary}
                </p>
              )}

              {/* 统计信息 */}
              <div className="flex items-center gap-4 text-xs text-muted-foreground">
                <div className="flex items-center gap-1">
                  <FileCode className="h-3.5 w-3.5" />
                  <span>
                    {actualTestCasesCounts[endpoint.id] || endpoint.total_test_cases} {t("apiTests.testCasesCount")}
                  </span>
                </div>
                <div className="flex items-center gap-1">
                  <Play className="h-3.5 w-3.5" />
                  <span>{endpoint.total_test_runs} {t("testRuns.title")}</span>
                </div>
                {endpoint.tag_group && (
                  <div className="flex items-center gap-1">
                    <Globe className="h-3.5 w-3.5" />
                    <span>{endpoint.tag_group}</span>
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
