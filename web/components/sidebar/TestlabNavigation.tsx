"use client";

/**
 * 测试平台侧栏导航（DeepTutor 全局侧栏里的那一段）。
 *
 * 菜单树、顺序、子项都照搬原平台 automatic_ui/components/layout/sidebar.tsx；
 * 差别只有两点：
 *   1. 原平台的侧栏自带项目下拉，这里同样保留（选项目 = 换项目上下文）；
 *   2. 原平台的链接是 /projects/{id}/...，这里统一加 /testlab 前缀。
 *
 * 项目标识优先从当前 URL 推断，其次用上次选过的项目；两者都没有时，所有
 * 入口都回到项目列表，避免拼出 404 的链接。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { createPortal } from "react-dom";
import { usePathname, useRouter } from "next/navigation";
import {
  Check,
  ChevronDown,
  ChevronRight,
  FolderKanban,
  Loader2,
  Plus,
} from "lucide-react";

import { useSidebarDrawer } from "@/components/layout/AppShell";
import Tooltip from "@/shared/ui/Tooltip";
import { createProject, getProjects } from "@/features/testlab/legacy/lib/api/projects";
import type { ProjectInfo } from "@/features/testlab/legacy/lib/api/types";
import {
  TESTLAB_NAV,
  TESTLAB_PROJECTS_PATH,
  groupForProjectPath,
  testlabProjectHref,
  type TestlabNavGroup,
} from "@/features/testlab/domains";

const OPEN_GROUPS_KEY = "deeptutor.testlab.openGroups";
const CURRENT_PROJECT_KEY = "deeptutor.testlab.project";

// 2026-11-08 笔记本紧凑响应式(最终断点统一为 2xl): 笔记本 1366-1536 屏幕减去
// 220px 侧边栏后 ≈1146-1316px 内容宽,处于紧缩模式;2xl(≥1536 视口)起才用宽松版式。
const ROW =
  "flex min-h-7 2xl:min-h-8 items-center gap-1.5 2xl:gap-2 rounded-md px-2 2xl:px-2.5 py-1 2xl:py-1.5 text-[12.5px] 2xl:text-[13px] transition-colors";
const ROW_ACTIVE = "bg-[var(--accent)] font-medium text-[var(--foreground)]";
const ROW_IDLE =
  "text-foreground/85 hover:bg-background/60 hover:text-[var(--foreground)]";
const SUB_ROW =
  "flex min-h-6 2xl:min-h-7 items-center rounded-md pl-[26px] 2xl:pl-[30px] pr-2 text-[12px] 2xl:text-[12.5px] transition-colors";
const LEAF_ROW =
  "flex min-h-6 2xl:min-h-7 items-center rounded-md pl-[44px] 2xl:pl-[52px] pr-2 text-[12px] 2xl:text-[12.5px] transition-colors";

function readOpen(): string[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(OPEN_GROUPS_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : null;
    return Array.isArray(parsed) ? parsed.filter(item => typeof item === "string") : [];
  } catch {
    return [];
  }
}

function readProject(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.localStorage.getItem(CURRENT_PROJECT_KEY) || "";
  } catch {
    return "";
  }
}

function writeProject(identifier: string) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(CURRENT_PROJECT_KEY, identifier);
  } catch {
    /* 隐私模式写不进去不影响本次会话 */
  }
}

/* ------------------------------------------------------------------ */
/* 项目选择器                                                          */
/* ------------------------------------------------------------------ */

function ProjectPicker({
  projects,
  current,
  loading,
  error,
  onSelect,
  onCreated,
}: {
  projects: ProjectInfo[];
  current: string;
  loading: boolean;
  error: string;
  onSelect: (project: ProjectInfo) => void;
  onCreated: (project: ProjectInfo) => void;
}) {
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [createError, setCreateError] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const drawer = useSidebarDrawer();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const active = projects.find(item => item.identifier === current);

  const submit = async () => {
    const value = name.trim();
    if (!value || busy) return;
    setBusy(true);
    setCreateError("");
    try {
      const response = await createProject({ name: value });
      const created = response?.data;
      setName("");
      setCreating(false);
      setOpen(false);
      if (created) onCreated(created);
    } catch (exc) {
      setCreateError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div ref={rootRef} className="relative px-0.5">
      <button
        type="button"
        onClick={() => setOpen(prev => !prev)}
        aria-haspopup="menu"
        aria-expanded={open}
        title={active?.name || "选择项目"}
        className={`${ROW} w-full pr-1.5 ${open ? ROW_ACTIVE : ROW_IDLE}`}
      >
        <FolderKanban size={14} strokeWidth={1.7} className="shrink-0 2xl:size-[15px]" />
        <span className="min-w-0 flex-1 truncate text-left">
          {loading && !projects.length ? "加载项目…" : active?.name || "选择项目"}
        </span>
        <ChevronDown
          size={12}
          strokeWidth={1.8}
          className={`shrink-0 opacity-50 transition-transform 2xl:size-[13px] ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open ? (
        <div
          role="menu"
          className="absolute left-0 right-0 top-full z-50 mt-1 overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--popover)] p-1 shadow-xl"
        >
          <div className="max-h-64 overflow-y-auto">
            {projects.length === 0 ? (
              <p className="px-2 py-2 text-[12px] text-muted-foreground">
                {error ? `项目加载失败：${error}` : "还没有项目，先建一个。"}
              </p>
            ) : (
              projects.map(project => (
                <button
                  key={project.identifier}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    onSelect(project);
                    setOpen(false);
                    drawer?.close();
                  }}
                  className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] text-[var(--foreground)] transition-colors hover:bg-[var(--muted)]"
                >
                  <span className="min-w-0 flex-1 truncate">{project.name}</span>
                  <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                    {project.identifier}
                  </span>
                  {project.identifier === current ? (
                    <Check size={13} className="shrink-0 text-primary" />
                  ) : null}
                </button>
              ))
            )}
          </div>

          <div className="my-1 border-t border-border/60" />

          {creating ? (
            <div className="space-y-1.5 p-1">
              <input
                autoFocus
                value={name}
                onChange={event => setName(event.target.value)}
                onKeyDown={event => {
                  if (event.key === "Enter") void submit();
                }}
                placeholder="项目名称，如「订单服务二期」"
                className="h-8 w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2 text-[12.5px] outline-none focus:ring-1 focus:ring-[var(--ring)]"
              />
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={() => void submit()}
                  disabled={busy || !name.trim()}
                  className="flex h-7 flex-1 items-center justify-center gap-1 rounded-md bg-primary text-[12px] font-medium text-primary-foreground disabled:opacity-60"
                >
                  {busy ? <Loader2 size={12} className="animate-spin" /> : null}
                  创建
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setCreating(false);
                    setCreateError("");
                  }}
                  className="h-7 rounded-md px-2 text-[12px] text-muted-foreground hover:bg-[var(--muted)]"
                >
                  取消
                </button>
              </div>
              {createError ? (
                <p className="px-1 text-[11px] text-destructive">{createError}</p>
              ) : null}
            </div>
          ) : (
            <button
              type="button"
              role="menuitem"
              onClick={() => setCreating(true)}
              className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[12.5px] text-[var(--foreground)] transition-colors hover:bg-[var(--muted)]"
            >
              <Plus size={13} strokeWidth={1.8} />
              新建项目
            </button>
          )}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 分组行                                                              */
/* ------------------------------------------------------------------ */

function GroupRow({
  group,
  href,
  open,
  active,
  onToggle,
}: {
  group: TestlabNavGroup;
  href: string;
  open: boolean;
  active: boolean;
  onToggle: () => void;
}) {
  const Icon = group.icon;
  const hasChildren = group.items.length > 0;
  return (
    <div className="relative">
      {hasChildren ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-label={`${open ? "收起" : "展开"}${group.label}子菜单`}
          title={`${open ? "收起" : "展开"}${group.label}子菜单`}
          className={`${ROW} w-full ${active ? ROW_ACTIVE : ROW_IDLE}`}
        >
          <Icon size={14} strokeWidth={active ? 1.9 : 1.7} className="shrink-0 2xl:size-[15px]" />
          <span className="min-w-0 flex-1 truncate text-left">{group.label}</span>
          {open ? (
            <ChevronDown size={13} strokeWidth={1.8} className="shrink-0 opacity-60 2xl:size-[14px]" />
          ) : (
            <ChevronRight size={13} strokeWidth={1.8} className="shrink-0 opacity-60 2xl:size-[14px]" />
          )}
        </button>
      ) : (
        <Link
          href={href}
          prefetch={false}
          aria-current={active ? "page" : undefined}
          className={`${ROW} ${active ? ROW_ACTIVE : ROW_IDLE}`}
        >
          <Icon size={14} strokeWidth={active ? 1.9 : 1.7} className="shrink-0 2xl:size-[15px]" />
          <span className="min-w-0 flex-1 truncate text-left">{group.label}</span>
        </Link>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 主导航                                                              */
/* ------------------------------------------------------------------ */

export function TestlabNavigation({ collapsed = false }: { collapsed?: boolean }) {
  const pathname = usePathname();
  const router = useRouter();
  const drawer = useSidebarDrawer();

  const [openGroups, setOpenGroups] = useState<string[] | null>(null);
  const [projects, setProjects] = useState<ProjectInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [storedProject, setStoredProject] = useState("");
  const [railMenu, setRailMenu] = useState<{ group: TestlabNavGroup; top: number } | null>(null);
  const railMenuRef = useRef<HTMLDivElement>(null);

  const projectFromPath = useMemo(() => {
    const match = pathname.match(/^\/testlab\/projects\/([^/]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }, [pathname]);

  // 外部存储只能在挂载后读，避免服务端与客户端首屏不一致。
  useEffect(() => {
    setStoredProject(readProject());
    setOpenGroups(readOpen());
  }, []);

  // 进到某个项目里就记住它，下次从别的页面回来还落在这儿。
  useEffect(() => {
    if (projectFromPath) {
      writeProject(projectFromPath);
      setStoredProject(projectFromPath);
    }
  }, [projectFromPath]);

  const loadProjects = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await getProjects({ page_size: 100 });
      const list = response?.success && response.data ? response.data : [];
      setProjects(list);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadProjects();
    // 项目管理页的增删改查通过全局事件通知侧栏同步刷新
    const onChanged = () => void loadProjects();
    window.addEventListener("testlab:projects-changed", onChanged);
    return () => window.removeEventListener("testlab:projects-changed", onChanged);
  }, [loadProjects]);

  const current = useMemo(() => {
    const candidate = projectFromPath || storedProject;
    if (!candidate) return "";
    if (projects.length === 0) return candidate;
    return projects.some(item => item.identifier === candidate)
      ? candidate
      : projects[0]?.identifier || "";
  }, [projectFromPath, storedProject, projects]);

  const owner = useMemo(() => groupForProjectPath(pathname), [pathname]);

  // 当前所在的一级域 +（若有）二级 sub-group 自动展开一次；只写进 openGroups，
  // 不做强制展开，用户随后手动收起不会被顶回去。
  useEffect(() => {
    if (!owner) return;
    // 找出当前路径命中的二级 sub-group（有 items 的 item），一并自动展开
    const groupMeta = TESTLAB_NAV.find(g => g.id === owner);
    let subId: string | null = null;
    if (groupMeta) {
      const match = pathname.match(/^\/testlab\/projects\/[^/]+(\/.*)?$/);
      const rest = match?.[1] || "";
      const sub = groupMeta.items.find(
        item =>
          (item.items?.length ?? 0) > 0 &&
          rest !== item.path &&
          rest.startsWith(`${item.path}/`) &&
          item.items!.some(leaf => leaf.path === rest)
      );
      if (sub) subId = `${owner}::${sub.path}`;
    }
    setOpenGroups(prev => {
      const base = prev ?? [];
      const need: string[] = [];
      if (!base.includes(owner)) need.push(owner);
      if (subId && !base.includes(subId)) need.push(subId);
      if (need.length === 0) return prev;
      const next = [...base, ...need];
      try {
        window.localStorage.setItem(OPEN_GROUPS_KEY, JSON.stringify(next));
      } catch {
        /* 隐私模式写不进去不影响本次会话 */
      }
      return next;
    });
  }, [owner, pathname]);

  const isOpen = useCallback(
    (id: string) => {
      // 首帧（openGroups 还没从 localStorage 读出来）保持测试用例默认展开，
      // 之后完全由 openGroups 决定，手动收起任何分组（含当前所在域）都生效。
      if (openGroups === null) return id === "test-cases";
      return openGroups.includes(id);
    },
    [openGroups]
  );

  const toggle = useCallback(
    (id: string) => {
      const currentOpen = openGroups ?? [];
      const next = currentOpen.includes(id)
        ? currentOpen.filter(item => item !== id)
        : [...currentOpen, id];
      setOpenGroups(next);
      try {
        window.localStorage.setItem(OPEN_GROUPS_KEY, JSON.stringify(next));
      } catch {
        /* 忽略：不影响本次会话 */
      }
    },
    [openGroups]
  );

  const openProject = useCallback(
    (identifier: string) => {
      writeProject(identifier);
      setStoredProject(identifier);
      router.push(`${TESTLAB_PROJECTS_PATH}/${identifier}/test-cases`);
    },
    [router]
  );

  useEffect(() => {
    if (!railMenu) return;
    const close = () => setRailMenu(null);
    const onScroll = (event: Event) => {
      if (railMenuRef.current?.contains(event.target as Node)) return;
      close();
    };
    window.addEventListener("resize", close);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [railMenu]);

  const openRailMenu = (group: TestlabNavGroup, root: HTMLDivElement) => {
    const bounds = root.getBoundingClientRect();
    setRailMenu({ group, top: Math.floor(Math.min(bounds.top, window.innerHeight * 0.35)) });
  };
  const closeRailMenuOutside = (target: EventTarget | null) => {
    if (!railMenuRef.current?.contains(target as Node)) setRailMenu(null);
  };

  if (collapsed) {
    return (
      <nav aria-label="测试平台导航" className="flex flex-col items-center gap-1 py-1">
        <Tooltip label="全部项目" side="right">
          <Link
            href={TESTLAB_PROJECTS_PATH}
            prefetch={false}
            onClick={() => drawer?.close()}
            aria-label="全部项目"
            aria-current={pathname === TESTLAB_PROJECTS_PATH ? "page" : undefined}
            className={`${pathname === TESTLAB_PROJECTS_PATH ? ROW_ACTIVE : ""} dt-nav-icon`}
          >
            <FolderKanban size={17} strokeWidth={1.7} />
          </Link>
        </Tooltip>
        {TESTLAB_NAV.map(group => {
          const Icon = group.icon;
          const selected = owner === group.id;
          return (
            <div
              key={group.id}
              className="relative"
              onMouseEnter={event => openRailMenu(group, event.currentTarget)}
              onMouseLeave={event => closeRailMenuOutside(event.relatedTarget)}
              onFocus={event => openRailMenu(group, event.currentTarget)}
              onBlur={event => closeRailMenuOutside(event.relatedTarget)}
            >
              <Tooltip label={group.label} side="right">
                <Link
                  href={testlabProjectHref(current, group.path)}
                  prefetch={false}
                  onClick={() => drawer?.close()}
                  aria-current={selected ? "page" : undefined}
                  aria-label={`${group.label}子菜单`}
                  className={`${selected ? ROW_ACTIVE : ROW_IDLE} dt-nav-icon`}
                >
                  <Icon size={17} strokeWidth={selected ? 1.9 : 1.7} />
                </Link>
              </Tooltip>
              {group.items.length > 0 && railMenu?.group.id === group.id && typeof document !== "undefined" ? createPortal(
                <div
                  ref={railMenuRef}
                  className="fixed left-[68px] z-[90] pl-0"
                  style={{ top: railMenu.top }}
                  onMouseLeave={event => closeRailMenuOutside(event.relatedTarget)}
                  onBlur={event => closeRailMenuOutside(event.relatedTarget)}
                >
                  <div className="max-h-[65vh] w-52 overflow-y-auto rounded-xl border border-[var(--border)] bg-[var(--popover)] p-1.5 text-[13px] text-[var(--foreground)] shadow-xl">
                    <div className="px-2 pb-1.5 pt-1 text-xs font-medium text-[var(--muted-foreground)]">
                      {group.label}
                    </div>
                    {group.items.map(item => {
                      const itemHref = testlabProjectHref(current, item.path);
                      const itemSelected = pathname === itemHref;
                      return (
                        <div key={item.path}>
                          <Link
                            href={itemHref}
                            prefetch={false}
                            onClick={() => drawer?.close()}
                            aria-current={itemSelected ? "page" : undefined}
                            className={`flex min-h-8 items-center rounded-lg px-2.5 py-1.5 hover:bg-[var(--muted)] ${
                              itemSelected ? ROW_ACTIVE : "text-foreground/85"
                            }`}
                          >
                            {item.label}
                          </Link>
                          {(item.items?.length ?? 0) > 0 ? (
                            <div className="ml-3 border-l border-[var(--border)] pl-1.5">
                              {item.items!.map(leaf => {
                                const leafHref = testlabProjectHref(current, leaf.path);
                                return (
                                  <Link
                                    key={leaf.path}
                                    href={leafHref}
                                    prefetch={false}
                                    onClick={() => drawer?.close()}
                                    aria-current={pathname === leafHref ? "page" : undefined}
                                    className={`flex min-h-7 items-center rounded-lg px-2 py-1.5 text-[12px] hover:bg-[var(--muted)] ${
                                      pathname === leafHref ? ROW_ACTIVE : "text-foreground/70"
                                    }`}
                                  >
                                    {leaf.label}
                                  </Link>
                                );
                              })}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
              </div>, document.body) : null}
            </div>
          );
        })}
      </nav>
    );
  }

  return (
    <div className="pb-2">
      <ProjectPicker
        projects={projects}
        current={current}
        loading={loading}
        error={error}
        onSelect={project => openProject(project.identifier)}
        onCreated={project => {
          setProjects(prev => [project, ...prev]);
          openProject(project.identifier);
        }}
      />

      <nav aria-label="测试平台导航" className="mt-0.5 2xl:mt-1 flex flex-col gap-px px-0.5">
        <Link
          href={TESTLAB_PROJECTS_PATH}
          prefetch={false}
          onClick={() => drawer?.close()}
          aria-current={pathname === TESTLAB_PROJECTS_PATH ? "page" : undefined}
          className={`${ROW} ${pathname === TESTLAB_PROJECTS_PATH ? ROW_ACTIVE : ROW_IDLE}`}
        >
          <FolderKanban size={14} strokeWidth={1.7} className="shrink-0 2xl:size-[15px]" />
          <span className="min-w-0 flex-1 truncate">全部项目</span>
        </Link>

        {!current ? (
          <p className="px-2.5 py-2 text-[11.5px] leading-relaxed text-muted-foreground">
            选一个项目后，各测试域才能打开。
          </p>
        ) : null}

        {TESTLAB_NAV.map(group => {
          const href = testlabProjectHref(current, group.path);
          const open = isOpen(group.id);
          const active = owner === group.id;
          return (
            <div key={group.id} className="flex flex-col gap-px">
              <GroupRow
                group={group}
                href={href}
                open={open}
                active={active}
                onToggle={() => toggle(group.id)}
              />
              {open && current
                ? group.items.map(item => {
                    const itemHref = testlabProjectHref(current, item.path);
                    const selected = pathname === itemHref;
                    const hasChildren = (item.items?.length ?? 0) > 0;
                    const subId = `${group.id}::${item.path}`;
                    const subOpen = hasChildren && isOpen(subId);
                    if (!hasChildren) {
                      return (
                        <Link
                          key={item.path}
                          href={itemHref}
                          prefetch={false}
                          onClick={() => drawer?.close()}
                          aria-current={selected ? "page" : undefined}
                          className={`${SUB_ROW} ${
                            selected
                              ? ROW_ACTIVE
                              : "text-foreground/70 hover:bg-background/60 hover:text-[var(--foreground)]"
                          }`}
                        >
                          <span className="min-w-0 flex-1 truncate">{item.label}</span>
                        </Link>
                      );
                    }
                    return (
                      <div key={item.path} className="flex flex-col gap-px">
                        <div className="relative">
                          <button
                            type="button"
                            onClick={() => toggle(subId)}
                            aria-expanded={subOpen}
                            aria-label={`${subOpen ? "收起" : "展开"}${item.label}子菜单`}
                            title={`${subOpen ? "收起" : "展开"}${item.label}子菜单`}
                            className={`${SUB_ROW} w-full ${
                              selected
                                ? ROW_ACTIVE
                                : "text-foreground/70 hover:bg-background/60 hover:text-[var(--foreground)]"
                            }`}
                          >
                            <span className="min-w-0 flex-1 truncate text-left">{item.label}</span>
                            {subOpen ? (
                              <ChevronDown size={11} strokeWidth={1.8} className="shrink-0 opacity-60 2xl:size-[12px]" />
                            ) : (
                              <ChevronRight size={11} strokeWidth={1.8} className="shrink-0 opacity-60 2xl:size-[12px]" />
                            )}
                          </button>
                        </div>
                        {subOpen
                          ? item.items!.map(leaf => {
                              const leafHref = testlabProjectHref(current, leaf.path);
                              const leafSelected = pathname === leafHref;
                              return (
                                <Link
                                  key={leaf.path}
                                  href={leafHref}
                                  prefetch={false}
                                  onClick={() => drawer?.close()}
                                  aria-current={leafSelected ? "page" : undefined}
                                  className={`${LEAF_ROW} ${
                                    leafSelected
                                      ? ROW_ACTIVE
                                      : "text-foreground/60 hover:bg-background/60 hover:text-[var(--foreground)]"
                                  }`}
                                >
                                  <span className="min-w-0 flex-1 truncate">{leaf.label}</span>
                                </Link>
                              );
                            })
                          : null}
                      </div>
                    );
                  })
                : null}
            </div>
          );
        })}
      </nav>
    </div>
  );
}

export default TestlabNavigation;
