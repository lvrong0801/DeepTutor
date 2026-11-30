import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ComponentProps, ReactNode } from "react";
import { SidebarNav } from "@/components/sidebar/SidebarNav";
import { TestlabNavigation } from "@/components/sidebar/TestlabNavigation";
import { CategoryBody, CategoryTabs, useCategoryNavigation } from "@/components/sidebar/CategoryNavigation";
import { PERF_DOMAINS, perfAssistantLabel } from "@/features/testlab/perf-domain";

vi.mock("next/navigation", () => ({
  usePathname: () => "/testlab/projects/PR-1/web-tests/scenarios",
  useRouter: () => ({ push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/link", () => ({
  default: ({ children, prefetch, ...props }: Omit<ComponentProps<"a">, "prefetch"> & {
    children?: ReactNode;
    prefetch?: boolean;
  }) => <a data-prefetch={String(prefetch)} {...props}>{children}</a>,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({ learningPolicy: null }),
}));
vi.mock("@/hooks/useModules", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/hooks/useModules")>(),
  useModules: () => ({ modules: [] }),
}));
vi.mock("@/components/access/CapabilityAccessContext", () => ({
  useCapabilityAccess: () => ({ has: () => true }),
}));
vi.mock("@/components/layout/AppShell", () => ({
  useSidebarDrawer: () => null,
}));
vi.mock("@/features/testlab/legacy/lib/api/projects", () => ({
  getProjects: vi.fn(async () => ({
    success: true,
    data: [{ identifier: "PR-1", name: "项目一" }],
  })),
  createProject: vi.fn(),
}));

function expectProjectChildren() {
  expect(screen.getByRole("link", { name: "全部项目" })).toHaveAttribute("href", "/testlab/projects");
  expect(screen.getByRole("link", { name: "测试用例子菜单" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Web 测试子菜单" })).toBeInTheDocument();
  for (const link of document.querySelectorAll("a[data-prefetch]")) {
    expect(link).toHaveAttribute("data-prefetch", "false");
  }
}

it("routes each performance domain to its own graph", () => {
  expect(PERF_DOMAINS.llm.agentSlug).toBe("perf_llm_agent");
  expect(PERF_DOMAINS.business.agentSlug).toBe("perf_business_agent");
  expect(PERF_DOMAINS.llm.datasetModule).toBe("perf_llm");
  expect(PERF_DOMAINS.business.datasetModule).toBe("perf_business");
  expect(PERF_DOMAINS.llm.agentSlug).not.toBe(PERF_DOMAINS.business.agentSlug);
  expect(perfAssistantLabel("llm")).toBe("大模型性能 AI 助手");
  expect(perfAssistantLabel("business")).toBe("常规业务性能 AI 助手");
  expect(perfAssistantLabel()).toBe("性能测试 AI 助手");
});

it("expanded sidebar toggles group and subgroup by clicking their names", async () => {
  await act(async () => {
    render(<TestlabNavigation />);
  });
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "收起Web 测试子菜单" })).toBeInTheDocument();
  });
  expect(screen.queryByRole("button", { name: "展开Web 测试子菜单" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "收起Web 测试子菜单" }));
  expect(screen.getByRole("button", { name: "展开Web 测试子菜单" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "场景设计" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "展开Web 测试子菜单" }));
  expect(screen.getByRole("link", { name: "场景设计" })).toHaveAttribute(
    "href", "/testlab/projects/PR-1/web-tests/scenarios",
  );

  fireEvent.click(screen.getByRole("button", { name: "展开性能测试子菜单" }));
  expect(screen.queryByRole("button", { name: "展开性能测试子菜单" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开大模型性能子菜单" }));
  expect(screen.getByRole("link", { name: "性能监控" })).toHaveAttribute(
    "href", "/testlab/projects/PR-1/perf-tests/llm/monitor",
  );
  fireEvent.click(screen.getByRole("button", { name: "收起大模型性能子菜单" }));
  expect(screen.queryByRole("link", { name: "性能监控" })).not.toBeInTheDocument();
});

it("classic sidebar shows the current testlab module's children, not workspace modules", async () => {
  await act(async () => {
    render(<SidebarNav collapsed onHomeClick={vi.fn()} onNavigate={vi.fn()} />);
  });
  await waitFor(expectProjectChildren);
  fireEvent.focus(screen.getByRole("link", { name: "测试用例子菜单" }));
  expect(screen.getByRole("link", { name: "用例库" })).toBeInTheDocument();
  fireEvent.focus(screen.getByRole("link", { name: "Web 测试子菜单" }));
  expect(screen.queryByRole("link", { name: "用例库" })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "场景设计" })).toHaveAttribute("href", "/testlab/projects/PR-1/web-tests/scenarios");
  expect(screen.queryByRole("link", { name: "navigation.home" })).not.toBeInTheDocument();
});

it("modern sidebar retains only the current category and its testlab children", async () => {
  function ModernNavigation() {
    const nav = useCategoryNavigation();
    return <><CategoryTabs nav={nav} collapsed /><CategoryBody nav={nav} collapsed sessions={null} /></>;
  }
  await act(async () => {
    render(<ModernNavigation />);
  });
  await waitFor(expectProjectChildren);
  fireEvent.focus(screen.getByRole("link", { name: "Web 测试子菜单" }));
  expect(screen.getByRole("link", { name: "场景设计" })).toHaveAttribute("href", "/testlab/projects/PR-1/web-tests/scenarios");
  expect(screen.getByRole("tab", { name: "navigation.testlab" })).toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "navigation.home" })).not.toBeInTheDocument();
});
