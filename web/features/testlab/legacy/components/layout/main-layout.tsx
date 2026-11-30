"use client";

import * as React from "react";
import { useRouter, usePathname } from "next/navigation";
import { Header } from "./header";
import { Breadcrumb } from "./breadcrumb";
import { getProjects } from "@/features/testlab/legacy/lib/api/projects";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";
import { PageLoading } from "@/features/testlab/legacy/components/ui/page-loading";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";


let projectsCache: ProjectInfo[] | null = null;
let projectsCacheAt = 0;
let projectsInFlight: Promise<ProjectInfo[]> | null = null;
const PROJECTS_CACHE_TTL = 5 * 60 * 1000;

async function getCachedProjects(): Promise<ProjectInfo[]> {
  const now = Date.now();
  if (projectsCache && now - projectsCacheAt < PROJECTS_CACHE_TTL) {
    return projectsCache;
  }
  if (!projectsInFlight) {
    projectsInFlight = getProjects({ page_size: 100 })
      .then((response) => {
        const items = response.success && response.data ? response.data : [];
        projectsCache = items;
        projectsCacheAt = Date.now();
        return items;
      })
      .finally(() => {
        projectsInFlight = null;
      });
  }
  return projectsInFlight;
}

const ShellTitleContext = React.createContext<(title: string | null) => void>(() => {});

/** 详情页等动态标题场景：在壳层布局中临时覆盖页头/面包屑标题，卸载时还原。 */
export function useShellTitle(title?: string | null) {
  const setTitle = React.useContext(ShellTitleContext);
  React.useEffect(() => {
    if (title) setTitle(title);
    return () => setTitle(null);
  }, [title, setTitle]);
}

function deriveSectionTitle(
  pathname: string,
  t: (key: string) => string
): string | undefined {
  const m = pathname.match(/^(?:\/testlab)?\/projects\/[^/]+\/([^/]+)(?:\/([^/]+))?/);
  if (!m) return undefined;
  const section = m[1];
  const sub = m[2];
  if (section === "test-cases") {
    switch (sub) {
      case undefined: return "工作台";
      case "design": return "用例设计";
      case "review": return "测试点评审";
      case "library": return "用例库";
      case "documents": return "测试文档";
      default: return undefined;
    }
  }
  if (section === "api-tests") {
    switch (sub) {
      case "datasets": return "数据集";
      case "scenarios": return "场景设计";
      case "reports": return "测试报告";
      default: return t("apiTests.title");
    }
  }
  if (section === "web-tests") {
    if (sub === "datasets") return "数据集";
    if (sub === "scenarios") return "场景设计";
    return sub === "reports" ? "测试报告" : t("webTests.title");
  }
  if (section === "android-tests") {
    return sub === "reports" ? "测试报告" : "Android 测试";
  }
  if (section === "perf-tests") {
    switch (sub) {
      case "datasets": return "数据集";
      case "scenarios": return "场景设计";
      case "reports": return "测试报告";
      default: return t("nav.perfTests");
    }
  }
  switch (section) {
    case "pentest": return t("pentest.title");
    case "scenario-tests": return t("scenarioTests.title");
    case "test-runs":
      return sub === "schedules" ? "定时任务" : sub ? "测试运行详情" : "测试运行";
    case "fullstack-analysis": return t("nav.fullstackAnalysis");
    case "skills": return t("nav.skills");
    case "mcp-servers": return t("nav.mcpServers");
    default: return undefined;
  }
}


interface MainLayoutProps {
  children: React.ReactNode;
  title?: string;
  headerContent?: React.ReactNode;
  hideProjectInBreadcrumb?: boolean;
}

export function MainLayout({ children, title, headerContent, hideProjectInBreadcrumb }: MainLayoutProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { t } = useLanguage();
  const [projects, setProjects] = React.useState<ProjectInfo[]>([]);
  const [currentProject, setCurrentProject] = React.useState<ProjectInfo | null>(
    null
  );
  const [loading, setLoading] = React.useState(true);
  const [overrideTitle, setOverrideTitle] = React.useState<string | null>(null);
  const [reloadTick, setReloadTick] = React.useState(0);

  // 项目 CRUD 后强制刷新列表(侧栏 + 顶栏选择器同源)
  const handleProjectsChanged = React.useCallback(() => {
    projectsCache = null;
    projectsInFlight = null;
    setReloadTick((n) => n + 1);
  }, []);

  // 项目管理页等外部改动通过全局事件通知，这里统一消费
  React.useEffect(() => {
    const onChanged = () => handleProjectsChanged();
    window.addEventListener("testlab:projects-changed", onChanged);
    return () => window.removeEventListener("testlab:projects-changed", onChanged);
  }, [handleProjectsChanged]);

  React.useEffect(() => setOverrideTitle(null), [pathname]);

  const resolvedTitle = title ?? overrideTitle ?? deriveSectionTitle(pathname, t);
  const hideProject = hideProjectInBreadcrumb ?? pathname.includes("/android-tests");

  // 从 URL 中提取项目 ID
  const projectIdFromUrl = React.useMemo(() => {
    const match = pathname.match(/\/projects\/([^/]+)/);
    return match ? match[1] : null;
  }, [pathname]);

  // 加载项目列表（带内存缓存，避免模块切换时重复请求）
  React.useEffect(() => {
    let cancelled = false;
    const applyProjects = (items: ProjectInfo[]) => {
      if (cancelled) return;
      setProjects(items);
      if (projectIdFromUrl) {
        setCurrentProject(
          items.find((p) => p.identifier === projectIdFromUrl) || null
        );
      }
    };

    if (projectsCache) {
      applyProjects(projectsCache);
      setLoading(false);
    }

    getCachedProjects()
      .then(applyProjects)
      .catch((error) => console.error("Failed to load projects:", error))
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [projectIdFromUrl, reloadTick]);

  // 处理项目切换
  const handleProjectChange = (project: ProjectInfo) => {
    setCurrentProject(project);
    router.push(`/testlab/projects/${project.identifier}/test-cases`);
  };

  return (
    <ShellTitleContext.Provider value={setOverrideTitle}>
      <div data-testlab-shell className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden">
        <Header title={resolvedTitle}>{headerContent}</Header>
        <Breadcrumb currentProject={currentProject} title={resolvedTitle} hideProject={hideProject} />
          {/* min-h-0 必须带:column flex 里 flex-1 子项默认 min-height:auto,
              会被长页面(如监控大屏 2000px+)撑开而不是收缩滚动,
              超出部分被外层 overflow-hidden 裁掉——表现就是"页面显示不全
              且右侧没有滚动条"(笔记本小屏最先暴露)。 */}
          {/* 2026-11-08 笔记本紧凑响应式: 笔记本主战场是 lg-xl(1366-1536 减去 220 侧栏),
              这层 16px;2xl(≥1536px 视口宽, 主要外接显示器)起回到 24px 宽松。 */}
        <main className="testlab-main min-h-0 flex-1 overflow-auto bg-background p-4 2xl:p-6">
            {loading && projects.length === 0 ? (
              <PageLoading text="项目加载中..." />
            ) : (
              children
            )}
        </main>
      </div>
    </ShellTitleContext.Provider>
  );
}
