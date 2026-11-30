"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronRight, Home } from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";

interface BreadcrumbItem {
  label: string;
  href?: string;
}

const ROUTE_LABELS: Record<string, string> = {
  projects: "项目列表",
  "test-cases": "测试用例",
  "api-tests": "API 测试",
  "web-tests": "Web 测试",
  "perf-tests": "性能测试",
  llm: "大模型性能",
  business: "常规业务性能",
  scenarios: "场景设计",
  datasets: "数据集",
  "android-tests": "Android 测试",
  pentest: "渗透测试",
  "scenario-tests": "场景测试",
  "test-runs": "测试运行",
  schedules: "定时任务",
  reports: "报告",
  monitor: "性能监控",
  "fullstack-analysis": "全栈分析",
  users: "用户管理",
};

function getBreadcrumbs(
  pathname: string,
  currentProject: ProjectInfo | null,
  title?: string,
  hideProject?: boolean,
): BreadcrumbItem[] {
  const items: BreadcrumbItem[] = [{ label: "首页", href: "/projects" }];
  const segments = pathname.split("/").filter(Boolean);

  if (segments[0] === "users") {
    items.push({ label: "用户管理" });
  } else if (segments[0] === "projects" && segments.length >= 2) {
    const projectId = segments[1];

    if (!hideProject) {
      const projectName = currentProject?.name || projectId;
      items.push({
        label: projectName,
        href: `/testlab/projects/${projectId}/test-cases`,
      });
    }

    if (segments.length >= 3) {
      const subRoute = segments[2];
      const label = ROUTE_LABELS[subRoute] || subRoute;

      if (subRoute === "test-runs" && segments.length >= 4) {
        items.push({ label: "测试运行", href: `/testlab/projects/${projectId}/test-runs` });
        const runSub = segments[3];
        if (runSub === "schedules") {
          items.push({ label: "定时调度" });
        } else {
          items.push({ label: "运行详情" });
        }
      } else {
        items.push({ label });
      }
    }
  } else if (segments[0] === "projects") {
    items.push({ label: "项目列表" });
  }

  if (title && items.length > 0) {
    const last = items[items.length - 1];
    if (last.label !== title) {
      last.label = title;
    }
  }

  return items;
}

interface BreadcrumbProps {
  currentProject?: ProjectInfo | null;
  title?: string;
  hideProject?: boolean;
}

export function Breadcrumb({ currentProject, title, hideProject }: BreadcrumbProps) {
  const pathname = usePathname();
  const items = getBreadcrumbs(pathname, currentProject ?? null, title, hideProject);

  if (items.length <= 1) return null;

  return (
    <nav aria-label="测试平台面包屑" className="testlab-breadcrumb flex min-w-0 shrink-0 items-center gap-1.5 overflow-hidden px-4 py-2 text-xs text-muted-foreground border-b bg-background/50 2xl:px-6 2xl:py-2.5 2xl:text-sm">
      {items.map((item, i) => (
        <React.Fragment key={i}>
          {i > 0 && <ChevronRight className="h-3.5 w-3.5 shrink-0" />}
          {item.href && i < items.length - 1 ? (
            <Link
              href={item.href}
              className="hover:text-foreground transition-colors truncate max-w-[200px]"
            >
              {i === 0 ? <Home className="h-3.5 w-3.5" /> : item.label}
            </Link>
          ) : (
            <span
              className={cn(
                "truncate max-w-[300px]",
                i === items.length - 1 ? "text-foreground font-medium" : ""
              )}
            >
              {item.label}
            </span>
          )}
        </React.Fragment>
      ))}
    </nav>
  );
}
