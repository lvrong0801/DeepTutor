"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  FolderKanban,
  FileText,
  ChevronDown,
  ChevronRight,
  Settings,
  Home,
  Database,
  Globe,
  Smartphone,
  Layers,
  Shield,
  Gauge,
  Puzzle,
  Plug,
  Wrench,
  PanelLeftClose,
  PanelLeftOpen,
  Users,
} from "lucide-react";
import { cn } from "@/features/testlab/legacy/lib/utils";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/features/testlab/legacy/components/ui/dropdown-menu";
import { ScrollArea } from "@/features/testlab/legacy/components/ui/scroll-area";
import { ProjectsManageSection } from "./projects-manage-section";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";
import { useLanguage } from "@/features/testlab/legacy/providers/LanguageProvider";

interface SidebarProps {
  projects: ProjectInfo[];
  currentProject?: ProjectInfo | null;
  onProjectChange?: (project: ProjectInfo) => void;
  onProjectsChanged?: () => void;
  onNavigate?: () => void;

}

const SIDEBAR_COLLAPSED_KEY = "ui.sidebar.collapsed";

export function Sidebar({
  projects,
  currentProject,
  onProjectChange,
  onProjectsChanged,
  onNavigate,

}: SidebarProps) {
  const router = useRouter();

  const pathname = usePathname();
  const { t } = useLanguage();

  // 侧栏折叠:图标态(w-14)↔完整态(w-64),localStorage 持久化;挂载后再读避免水合不一致
  const [collapsed, setCollapsed] = React.useState(false);
  React.useEffect(() => {
    setCollapsed(window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "1");
  }, []);
  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, next ? "1" : "0");
      return next;
    });
  };

  const navItems = [
    {
      title: t("nav.testCases"),
      href: "/test-cases",
      icon: FileText,
    },
    {
      title: t("nav.apiTests"),
      href: "/api-tests",
      icon: Database,
    },
    {
      title: t("nav.webTests"),
      href: "/web-tests",
      icon: Globe,
    },
    {
      title: t("nav.perfTests"),
      href: "/perf-tests",
      icon: Gauge,
    },
    {
      title: t("nav.pentest"),
      href: "/pentest",
      icon: Shield,
    },
    {
      title: t("nav.fullstackAnalysis"),
      href: "/fullstack-analysis",
      icon: Layers,
    },
    {
      title: t("nav.skills"),
      href: "/skills",
      icon: Puzzle,
    },
    // W1a 融合(2026-11-07): MCP 服务配置统一在基座 /space/mcp 管理,
    // testlab 项目侧栏不再单独暴露入口(避免双份 UI),旧的
    // /testlab/projects/:pid/mcp-servers URL 已做重定向到 /space/mcp.
    {
      title: t("nav.infraTools"),
      href: "/infra-tools",
      icon: Wrench,
    },
    // RBAC Phase-C:项目成员管理入口;路由 /settings/members,i18n key 走 nav.projectMembers
    {
      title: t("nav.projectMembers", { defaultValue: "项目成员" }),
      href: "/settings/members",
      icon: Users,
    },
  ];

  const getNavHref = (baseHref: string) => {
    if (!currentProject) return "#";
    return `/testlab/projects/${currentProject.identifier}${baseHref}`;
  };

  const isActive = (href: string) => {
    if (!currentProject) return false;
    const fullHref = getNavHref(href);
    return pathname.startsWith(fullHref);
  };

  const [appTestsOpen, setAppTestsOpen] = React.useState(false);
  const [webTestsOpen, setWebTestsOpen] = React.useState(false);
  const [testCasesOpen, setTestCasesOpen] = React.useState(false);
  const [apiTestsOpen, setApiTestsOpen] = React.useState(false);
  const [perfTestsOpen, setPerfTestsOpen] = React.useState(false);

  React.useEffect(() => {
    if (isActive("/android-tests")) {
      setAppTestsOpen(true);
    }
  }, [pathname, currentProject?.identifier]);

  const testCaseSubItems = [
    { title: "用例设计", href: "/test-cases/design", exact: false },
    { title: "测试点评审", href: "/test-cases/review", exact: false },
    { title: "用例库", href: "/test-cases/library", exact: false },
    { title: "用例文档", href: "/test-cases/documents", exact: false },
  ];

  const apiTestSubItems = [
    // 原 API 测试主页即完整接口调试台，恢复为独立子入口并放在数据集上方。
    // exact 避免数据集/场景/报告路由同时高亮接口调试。
    { title: "接口调试", href: "/api-tests", exact: true },
    { title: "数据集", href: "/api-tests/datasets", exact: false },
    { title: "场景设计", href: "/api-tests/scenarios", exact: false },
    { title: "测试报告", href: "/api-tests/reports", exact: false },
  ];

  const webTestSubItems = [
    { title: "数据集", href: "/web-tests/datasets", exact: false },
    { title: "场景设计", href: "/web-tests/scenarios", exact: false },
    { title: "测试报告", href: "/web-tests/reports", exact: false },
  ];

  const perfTestSubItems = [
    { title: "大模型性能", href: "/perf-tests/llm/scenarios", exact: false },
    ...["datasets", "reports", "monitor"].map(leaf => ({
      title: leaf === "datasets" ? "数据集" : leaf === "reports" ? "测试报告" : "性能监控",
      href: `/perf-tests/llm/${leaf}`, exact: false,
    })),
    { title: "常规业务性能", href: "/perf-tests/business/scenarios", exact: false },
    ...["datasets", "reports", "monitor"].map(leaf => ({
      title: leaf === "datasets" ? "数据集" : leaf === "reports" ? "测试报告" : "性能监控",
      href: `/perf-tests/business/${leaf}`, exact: false,
    })),
  ];

  const isExactActive = (href: string) => {
    if (!currentProject) return false;
    return pathname === getNavHref(href);
  };

  React.useEffect(() => {
    if (!currentProject) return;
    const base = `/testlab/projects/${currentProject.identifier}`;
    const routes = [
      "/test-cases",
      "/test-cases/design",
      "/test-cases/review",
      "/test-cases/library",
      "/test-cases/documents",
      "/api-tests",
      "/api-tests/datasets",
      "/api-tests/scenarios",
      "/api-tests/reports",
      "/web-tests",
      "/web-tests/datasets",
      "/web-tests/scenarios",
      "/web-tests/reports",
      "/perf-tests",
      "/perf-tests/datasets",
      "/perf-tests/scenarios",
      "/perf-tests/reports",
      "/perf-tests/monitor",
      "/android-tests",
      "/android-tests/reports",
      "/pentest",
      "/test-runs",
      "/test-runs/schedules",
      "/fullstack-analysis",
      "/skills",
      "/infra-tools",
      "/settings/members",
    ];
    const timer = window.setTimeout(() => {
      routes.forEach((route) => router.prefetch(`${base}${route}`));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [currentProject?.identifier, router]);


  const navItemClass = (active: boolean) =>
    cn(
      "flex min-h-8 w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] transition-colors",
      active
        ? "bg-accent font-medium text-foreground"
        : "text-foreground/85 hover:bg-background/60 hover:text-foreground"
    );

  return (
    <div
      className={cn(
        "flex h-full flex-col bg-secondary transition-[width] duration-200 ease-in-out",
        collapsed ? "w-14" : "w-64"
      )}
    >
      {/* Logo + 折叠开关 */}
      <div
        className={cn(
          "shrink-0",
          collapsed
            ? "flex flex-col items-center gap-1.5 px-1 py-3"
            : "flex h-[52px] items-center justify-between px-4"
        )}
      >
        <Link
          href="/projects"
          className="group flex items-center gap-1.5"
          onClick={onNavigate}
          title={collapsed ? t("meta.title") : undefined}
        >
          <img
            src="/logo.svg"
            alt="logo"
            className="h-[22px] w-[22px] transition-transform duration-200 group-hover:scale-105"
          />
          {!collapsed && (
            <span className="text-[15px] font-semibold tracking-tight text-foreground transition-transform duration-200 group-hover:scale-105">
              {t("meta.title")}
            </span>
          )}
        </Link>
        <button
          type="button"
          onClick={toggleCollapsed}
          title={collapsed ? "展开导航" : "收起导航"}
          aria-label={collapsed ? "展开导航" : "收起导航"}
          className="rounded-sm p-1 text-foreground/60 transition-colors hover:bg-background/60 hover:text-foreground"
        >
          {collapsed ? (
            <PanelLeftOpen className="h-4 w-4" />
          ) : (
            <PanelLeftClose className="h-4 w-4" />
          )}
        </button>
      </div>

      {/* Project Selector */}
      <div className={cn("shrink-0 pb-1 pt-1", collapsed ? "flex justify-center px-1" : "px-2")}>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              title={currentProject?.name || t("nav.selectProject")}
              className={cn(
                "flex min-h-8 items-center gap-2 rounded-md text-[13px] text-foreground/85 transition-colors hover:bg-background/60 hover:text-foreground disabled:opacity-50",
                collapsed ? "w-9 justify-center px-1 py-1.5" : "w-full px-2.5 py-1.5"
              )}
              disabled={projects.length === 0}
            >
              <FolderKanban className="h-4 w-4 shrink-0" />
              {!collapsed && (
                <>
                  <span className="flex-1 truncate text-left">
                    {currentProject?.name || t("nav.selectProject")}
                  </span>
                  <ChevronDown className="h-4 w-4 shrink-0 opacity-50" />
                </>
              )}
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent className="w-56">
            {projects.map((project) => (
              <DropdownMenuItem
                key={project.identifier}
                onClick={() => onProjectChange?.(project)}
                className={cn(
                  currentProject?.identifier === project.identifier &&
                    "bg-accent"
                )}
              >
                <span className="truncate">{project.name}</span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* Navigation */}
      <ScrollArea className="min-h-0 flex-1 px-2 pb-2">
        <nav className="flex flex-col gap-px pt-1">
          {collapsed ? (
            <>
              {/* 折叠态:仅图标,悬停出 title 提示,子菜单先不进(点击落地到模块主页) */}
              <Link
                href="/projects"
                onClick={onNavigate}
                title={t("nav.allProjects")}
                className={cn(navItemClass(pathname === "/projects"), "justify-center px-0")}
              >
                <Home className="h-4 w-4" />
              </Link>
              {currentProject && (
                <>
                  <div className="mx-2 my-2 border-t border-border/50" />
                  {navItems.map((item) => (
                    <Link
                      key={item.href}
                      href={getNavHref(item.href)}
                      onClick={onNavigate}
                      title={item.title}
                      className={cn(navItemClass(isActive(item.href)), "justify-center px-0")}
                    >
                      <item.icon className="h-4 w-4" />
                    </Link>
                  ))}
                  <Link
                    href={getNavHref("/android-tests")}
                    onClick={onNavigate}
                    title={t("nav.appTests")}
                    className={cn(navItemClass(isActive("/android-tests")), "justify-center px-0")}
                  >
                    <Smartphone className="h-4 w-4" />
                  </Link>
                </>
              )}
            </>
          ) : (
          <>
          <Link
            href="/projects"
            onClick={onNavigate}
            className={navItemClass(pathname === "/projects")}
          >
            <Home className="h-4 w-4" />
            <span className="truncate">{t("nav.allProjects")}</span>
          </Link>

          {pathname === "/projects" && (
            <ProjectsManageSection
              projects={projects}
              onChanged={onProjectsChanged}
              onNavigate={onNavigate}
            />
          )}

          {currentProject && (
            <>
              <div className="px-2.5 pb-1 pt-3 text-xs font-medium text-muted-foreground">
                {t("nav.projectNavigation")}
              </div>
              {navItems.map((item) => (
                <React.Fragment key={item.href}>
                  {item.href === "/test-cases" ? (
                    <div className="flex flex-col gap-px">
                      <div className="relative">
                        <Link
                          href={getNavHref("/test-cases")}
                          onClick={onNavigate}
                          className={cn(navItemClass(isActive("/test-cases")), "pr-8")}
                        >
                          <item.icon className="h-4 w-4" />
                          <span className="flex-1 truncate text-left">{item.title}</span>
                        </Link>
                        <button
                          type="button"
                          aria-label="展开测试用例子菜单"
                          className="absolute right-2 top-1/2 -translate-y-1/2 rounded-sm p-0.5 opacity-60 transition-opacity hover:opacity-100"
                          onClick={() => setTestCasesOpen((open) => !open)}
                        >
                          {testCasesOpen ? (
                            <ChevronDown className="h-4 w-4" />
                          ) : (
                            <ChevronRight className="h-4 w-4" />
                          )}
                        </button>
                      </div>
                      {testCasesOpen &&
                        testCaseSubItems.map((sub) => (
                          <Link
                            key={sub.href}
                            href={getNavHref(sub.href)}
                            onClick={onNavigate}
                            className={cn(
                              navItemClass(
                                sub.exact ? isExactActive(sub.href) : isActive(sub.href)
                              ),
                              "pl-[30px]"
                            )}
                          >
                            <span className="truncate">{sub.title}</span>
                          </Link>
                        ))}
                    </div>
                  ) : item.href === "/api-tests" ? (
                    <div className="flex flex-col gap-px">
                      <div className="relative">
                        <Link
                          href={getNavHref("/api-tests")}
                          onClick={onNavigate}
                          className={cn(navItemClass(isActive("/api-tests")), "pr-8")}
                        >
                          <item.icon className="h-4 w-4" />
                          <span className="flex-1 truncate text-left">{item.title}</span>
                        </Link>
                        <button
                          type="button"
                          aria-label="展开 API 测试子菜单"
                          className="absolute right-2 top-1/2 -translate-y-1/2 rounded-sm p-0.5 opacity-60 transition-opacity hover:opacity-100"
                          onClick={() => setApiTestsOpen((open) => !open)}
                        >
                          {apiTestsOpen ? (
                            <ChevronDown className="h-4 w-4" />
                          ) : (
                            <ChevronRight className="h-4 w-4" />
                          )}
                        </button>
                      </div>
                      {apiTestsOpen &&
                        apiTestSubItems.map((sub) => (
                          <Link
                            key={sub.href}
                            href={getNavHref(sub.href)}
                            onClick={onNavigate}
                            className={cn(navItemClass(isActive(sub.href)), "pl-[30px]")}
                          >
                            <span className="truncate">{sub.title}</span>
                          </Link>
                        ))}
                    </div>
                  ) : item.href === "/web-tests" ? (
                    <div className="flex flex-col gap-px">
                      <div className="relative">
                        <Link
                          href={getNavHref("/web-tests")}
                          onClick={onNavigate}
                          className={cn(navItemClass(isActive("/web-tests")), "pr-8")}
                        >
                          <item.icon className="h-4 w-4" />
                          <span className="flex-1 truncate text-left">{item.title}</span>
                        </Link>
                        <button
                          type="button"
                          aria-label="展开 Web 测试子菜单"
                          className="absolute right-2 top-1/2 -translate-y-1/2 rounded-sm p-0.5 opacity-60 transition-opacity hover:opacity-100"
                          onClick={() => setWebTestsOpen((open) => !open)}
                        >
                          {webTestsOpen ? (
                            <ChevronDown className="h-4 w-4" />
                          ) : (
                            <ChevronRight className="h-4 w-4" />
                          )}
                        </button>
                      </div>
                      {webTestsOpen &&
                        webTestSubItems.map((sub) => (
                          <Link
                            key={sub.href}
                            href={getNavHref(sub.href)}
                            onClick={onNavigate}
                            className={cn(navItemClass(isActive(sub.href)), "pl-[30px]")}
                          >
                            <span className="truncate">{sub.title}</span>
                          </Link>
                        ))}
                    </div>
                  ) : item.href === "/perf-tests" ? (
                    <div className="flex flex-col gap-px">
                      <div className="relative">
                        <Link
                          href={getNavHref("/perf-tests")}
                          onClick={onNavigate}
                          className={cn(navItemClass(isActive("/perf-tests")), "pr-8")}
                        >
                          <item.icon className="h-4 w-4" />
                          <span className="flex-1 truncate text-left">{item.title}</span>
                        </Link>
                        <button
                          type="button"
                          aria-label="展开性能测试子菜单"
                          className="absolute right-2 top-1/2 -translate-y-1/2 rounded-sm p-0.5 opacity-60 transition-opacity hover:opacity-100"
                          onClick={() => setPerfTestsOpen((open) => !open)}
                        >
                          {perfTestsOpen ? (
                            <ChevronDown className="h-4 w-4" />
                          ) : (
                            <ChevronRight className="h-4 w-4" />
                          )}
                        </button>
                      </div>
                      {perfTestsOpen &&
                        perfTestSubItems.map((sub) => (
                          <Link
                            key={sub.href}
                            href={getNavHref(sub.href)}
                            onClick={onNavigate}
                            className={cn(navItemClass(isActive(sub.href)), "pl-[30px]")}
                          >
                            <span className="truncate">{sub.title}</span>
                          </Link>
                        ))}
                    </div>
                  ) : (
                    <Link
                      href={getNavHref(item.href)}
                      onClick={onNavigate}
                      className={navItemClass(isActive(item.href))}
                    >
                      <item.icon className="h-4 w-4" />
                      <span className="truncate">{item.title}</span>
                    </Link>
                  )}
                  {item.href === "/web-tests" && (
                    <div className="flex flex-col gap-px">
                      <button
                        type="button"
                        className={navItemClass(isActive("/android-tests"))}
                        onClick={() => setAppTestsOpen((open) => !open)}
                      >
                        <Smartphone className="h-4 w-4" />
                        <span className="flex-1 truncate text-left">{t("nav.appTests")}</span>
                        {appTestsOpen ? (
                          <ChevronDown className="h-4 w-4 opacity-60" />
                        ) : (
                          <ChevronRight className="h-4 w-4 opacity-60" />
                        )}
                      </button>
                      {appTestsOpen && (
                        <>
                          <Link
                            href={getNavHref("/android-tests")}
                            onClick={onNavigate}
                            className={cn(
                              navItemClass(pathname === getNavHref("/android-tests")),
                              "pl-[30px]"
                            )}
                          >
                            <span className="truncate">{t("nav.androidTests")}</span>
                          </Link>
                          <Link
                            href={getNavHref("/android-tests/reports")}
                            onClick={onNavigate}
                            className={cn(
                              navItemClass(isActive("/android-tests/reports")),
                              "pl-[30px]"
                            )}
                          >
                            <span className="truncate">测试报告</span>
                          </Link>
                        </>
                      )}
                    </div>
                  )}
                </React.Fragment>
              ))}
            </>
          )}
          </>
          )}
        </nav>
      </ScrollArea>

      {/* Footer */}
      <div className="shrink-0 border-t border-border/40 px-2 py-2">
        <Link
          href="/users"
          title={collapsed ? t("nav.settings") : undefined}
          className={cn(navItemClass(pathname === "/users"), collapsed && "justify-center px-0")}
        >
          <Settings className="h-4 w-4" />
          {!collapsed && <span className="truncate">{t("nav.settings")}</span>}
        </Link>
      </div>
    </div>
  );
}

