/**
 * 测试平台的导航树 — 与 ai-automatic-test-platform/automatic_ui 的
 * `components/layout/sidebar.tsx` 一一对应（顺序、分组、子项都照原平台），
 * 这样从旧平台过来的人不用重新找入口。
 *
 * `path` 是「项目内相对路由」，不含 /testlab/projects/{id} 前缀；真正的链接
 * 由 TestlabNavigation 拼上当前项目标识。这样同一份菜单在任意项目下都成立。
 */

import {
  Database,
  FileText,
  FlaskConical,
  Gauge,
  Globe,
  Layers,
  Monitor,
  PlayCircle,
  Plug,
  Puzzle,
  Shield,
  Smartphone,
  Timer,
  Users,
  Wrench,
  type LucideIcon,
} from "lucide-react";

export interface TestlabNavItem {
  label: string;
  /** 项目内相对路径，如 /test-cases/design。 */
  path: string;
  /** 兼容旧页面：列表页对应的后端透传域（records/{kind}）。 */
  kind?: string;
  /** 三级子项（可选），如 APP 测试 → Android 测试 → 设备列表/测试集/... */
  items?: TestlabNavItem[];
}

export interface TestlabNavGroup {
  id: string;
  label: string;
  icon: LucideIcon;
  /** 域主页（项目内相对路径）。 */
  path: string;
  items: TestlabNavItem[];
  /** 兼容旧页面：旧的绝对 href。 */
  href?: string;
}

/** 项目列表（原平台的 /projects）。 */
export const TESTLAB_PROJECTS_PATH = "/testlab/projects";
/** 兼容旧页面：平台入口。 */
export const TESTLAB_HOME = TESTLAB_PROJECTS_PATH;

export const TESTLAB_NAV: TestlabNavGroup[] = [
  {
    id: "test-cases",
    label: "测试用例",
    icon: FileText,
    path: "/test-cases",
    items: [
      { label: "用例设计", path: "/test-cases/design" },
      { label: "测试点评审", path: "/test-cases/review" },
      { label: "用例库", path: "/test-cases/library" },
      { label: "用例文档", path: "/test-cases/documents" },
    ],
  },
  {
    id: "api-tests",
    label: "API 测试",
    icon: Database,
    path: "/api-tests",
    items: [
      { label: "接口调试", path: "/api-tests" },
      { label: "数据集", path: "/api-tests/datasets" },
      { label: "场景设计", path: "/api-tests/scenarios" },
      { label: "测试报告", path: "/api-tests/reports" },
    ],
  },
  {
    id: "web-tests",
    label: "Web 测试",
    icon: Globe,
    path: "/web-tests",
    items: [
      { label: "数据集", path: "/web-tests/datasets" },
      { label: "场景设计", path: "/web-tests/scenarios" },
      { label: "测试报告", path: "/web-tests/reports" },
    ],
  },
  {
    id: "perf-tests",
    label: "性能测试",
    icon: Gauge,
    path: "/perf-tests",
    items: [
      {
        label: "大模型性能", path: "/perf-tests/llm",
        items: [
          { label: "数据集", path: "/perf-tests/llm/datasets" },
          { label: "场景设计", path: "/perf-tests/llm/scenarios" },
          { label: "测试报告", path: "/perf-tests/llm/reports" },
          { label: "性能监控", path: "/perf-tests/llm/monitor" },
        ],
      },
      {
        label: "常规业务性能", path: "/perf-tests/business",
        items: [
          { label: "数据集", path: "/perf-tests/business/datasets" },
          { label: "场景设计", path: "/perf-tests/business/scenarios" },
          { label: "测试报告", path: "/perf-tests/business/reports" },
          { label: "性能监控", path: "/perf-tests/business/monitor" },
        ],
      },
    ],
  },
  {
    id: "android-tests",
    label: "APP 测试",
    icon: Smartphone,
    path: "/android-tests",
    items: [
      {
        label: "Android 测试",
        path: "/android-tests",
        items: [
          { label: "设备列表", path: "/android-tests/devices" },
          { label: "测试集", path: "/android-tests/library" },
          { label: "场景设计", path: "/android-tests/scenarios" },
          { label: "测试报告", path: "/android-tests/reports" },
        ],
      },
    ],
  },
  {
    id: "pentest",
    label: "安全测试",
    icon: Shield,
    path: "/pentest",
    items: [],
  },
  {
    id: "fullstack-analysis",
    label: "全栈分析",
    icon: Layers,
    path: "/fullstack-analysis",
    items: [],
  },
  {
    id: "test-runs",
    label: "测试运行",
    icon: PlayCircle,
    path: "/test-runs",
    items: [{ label: "定时任务", path: "/test-runs/schedules" }],
  },
  // 技能库 / MCP 服务两组已从菜单移除：基座「个性化」里已有 MCP 服务与技能
  // 配置，测试平台后端（deeptutor/testlab_backend）直接消费基座配置，
  // 不再需要平台内的独立入口。旧页面路由保留但不再进菜单。
  {
    id: "infra-tools",
    label: "基础设施",
    icon: Wrench,
    path: "/infra-tools",
    items: [],
  },
  // 项目成员管理已从项目侧栏移除：RBAC 收进基座主页左下角的「系统管理」，
  // 用户/角色一律平台级，不走项目内入口。
];

/** 当前路径落在哪个一级域（用于自动展开）。 */
export function groupForProjectPath(pathname: string): string | null {
  const match = pathname.match(/^\/testlab\/projects\/[^/]+(\/.*)?$/);
  if (!match) return null;
  const rest = match[1] || "/test-cases";
  for (const group of TESTLAB_NAV) {
    if (rest === group.path || rest.startsWith(`${group.path}/`)) return group.id;
  }
  return null;
}

/** 项目内相对路径 → 绝对路径。 */
export function testlabProjectHref(projectId: string | null, path: string): string {
  if (!projectId) return TESTLAB_PROJECTS_PATH;
  return `${TESTLAB_PROJECTS_PATH}/${projectId}${path}`;
}

/** 兼容旧页面：页头标题反查。支持三级嵌套。 */
export function testlabPageTitle(pathname: string): string {
  const match = pathname.match(/^\/testlab\/projects\/[^/]+(\/.*)?$/);
  if (!match) return "测试平台";
  const rest = match[1] || "/test-cases";
  for (const group of TESTLAB_NAV) {
    for (const entry of group.items) {
      if (entry.path === rest) return `${group.label} · ${entry.label}`;
      if (entry.items) {
        const sub = entry.items.find(s => s.path === rest);
        if (sub) return `${group.label} · ${entry.label} · ${sub.label}`;
      }
    }
    if (group.path === rest) return group.label;
  }
  return "测试平台";
}

export const TESTLAB_GROUP_ICONS: Record<string, LucideIcon> = {
  "test-cases": FileText,
  "api-tests": Database,
  "web-tests": Globe,
  "perf-tests": Gauge,
  "android-tests": Smartphone,
  pentest: Shield,
  "fullstack-analysis": Layers,
  "test-runs": PlayCircle,
  skills: Puzzle,
  "mcp-servers": Plug,
  "infra-tools": Wrench,
  workbench: FlaskConical,
  runs: PlayCircle,
  schedules: Timer,
  monitor: Monitor,
  mcp: Plug,
  infra: Wrench,
};
