import fs from "node:fs";
import { expect, it } from "vitest";

const route = "app/(workspace)/testlab/projects/[projectId]/perf-tests/scenarios/page.tsx";

it("keeps the scenario-design page free of recent-run list, polling and run dialogs", () => {
  const source = fs.readFileSync(route, "utf8");
  expect(source).not.toContain("runs.map");
  expect(source).not.toContain("<RunDetailDialog");
  expect(source).not.toContain("deletingRun");
  expect(source).not.toContain("setInterval");
  expect(source).toContain("handleSelectFolder");
  expect(source).toContain("<PerfScenarioOrderRow");
  expect(source).toContain("<ScenarioDetailDrawer");
  expect(source).toContain("<PressureHostSelector");
});
