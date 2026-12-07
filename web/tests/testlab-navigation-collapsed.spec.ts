import fs from "node:fs";
import { expect, it } from "vitest";

const source = fs.readFileSync("components/sidebar/TestlabNavigation.tsx", "utf8");

it("starts every platform navigation group collapsed, including performance tests", () => {
  expect(source).toContain("const [openGroups, setOpenGroups] = useState<string[]>([]);");
  expect(source).toContain("(id: string) => openGroups.includes(id)");
  // 不允许特殊模块在首帧自动展开，也不允许当前路由强制展开。
  expect(source).not.toContain('return id === "test-cases"');
  expect(source).not.toContain("openGroups === null");
  expect(source).not.toContain("need.push(owner)");
});

it("does not restore or persist old expansion state while preserving manual toggles", () => {
  expect(source).not.toContain("OPEN_GROUPS_KEY");
  expect(source).not.toContain("readOpen()");
  expect(source).not.toContain('setItem(OPEN_GROUPS_KEY');
  expect(source).toContain("currentOpen.filter(item => item !== id)");
  expect(source).toContain(": [...currentOpen, id]");
  expect(source).toContain("setOpenGroups(next);");
  // 路由高亮与项目记忆是独立职责，不应被折叠默认值误删。
  expect(source).toContain("const owner = useMemo(() => groupForProjectPath(pathname)");
  expect(source).toContain("readProject()");
});
