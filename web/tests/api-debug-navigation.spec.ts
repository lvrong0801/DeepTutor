import fs from "node:fs";
import { expect, it } from "vitest";

const sidebar = "features/testlab/legacy/components/layout/sidebar.tsx";
const originalPage = "app/(workspace)/testlab/projects/[projectId]/api-tests/page.tsx";

it("places 接口调试 first in the navigation actually consumed by the current shell", async () => {
  const { TESTLAB_NAV } = await import("../features/testlab/domains");
  const api = TESTLAB_NAV.find((group) => group.id === "api-tests");
  expect(api?.items?.map((item) => ({ label: item.label, path: item.path }))).toEqual([
    { label: "接口调试", path: "/api-tests" },
    { label: "数据集", path: "/api-tests/datasets" },
    { label: "场景设计", path: "/api-tests/scenarios" },
    { label: "测试报告", path: "/api-tests/reports" },
  ]);
  expect(api?.path).toBe("/api-tests");
});

it("restores the original API workbench as the exact 接口调试 child above datasets", () => {
  const source = fs.readFileSync(sidebar, "utf8");
  const section = source.slice(
    source.indexOf("const apiTestSubItems"),
    source.indexOf("const webTestSubItems"),
  );
  const items = [...section.matchAll(/\{ title: "([^"]+)", href: "([^"]+)", exact: (true|false) \}/g)]
    .map((match) => ({ title: match[1], href: match[2], exact: match[3] === "true" }));

  expect(items).toEqual([
    { title: "接口调试", href: "/api-tests", exact: true },
    { title: "数据集", href: "/api-tests/datasets", exact: false },
    { title: "场景设计", href: "/api-tests/scenarios", exact: false },
    { title: "测试报告", href: "/api-tests/reports", exact: false },
  ]);
  // 必须是精确匹配，否则 /datasets、/scenarios、/reports 会同时高亮接口调试。
  expect(source).toContain("sub.exact ? isExactActive(sub.href)");
});

it("keeps the established API debug page and its real workbench components", () => {
  const source = fs.readFileSync(originalPage, "utf8");
  expect(source).toContain("<APIFolderTree");
  expect(source).toContain("<APIEndpointList");
  expect(source).toContain("<APIEndpointSidebar");
  expect(source).toContain("runAPITest");
  expect(source).not.toContain("尚未实现");
});
