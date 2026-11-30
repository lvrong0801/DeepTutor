import {describe, expect, it} from "vitest";
import {TESTLAB_NAV} from "@/features/testlab/domains";
import {isPerfDomain, legacyDatasetModules, PERF_DOMAINS, perfDomainPath} from "@/features/testlab/perf-domain";

describe("performance domains", () => {
  it("exposes two complete domains without an agent creation menu", () => {
    const group = TESTLAB_NAV.find(item => item.id === "perf-tests")!;
    expect(group.items.map(item => item.label)).toEqual(["大模型性能", "常规业务性能"]);
    for (const item of group.items) {
      expect(item.label).not.toContain("智能体");
      expect(item.items?.map(child => child.label)).toEqual(["数据集", "场景设计", "测试报告", "性能监控"]);
    }
    expect(isPerfDomain("agent")).toBe(false);
  });

  it("separates new datasets and routes while keeping explicit legacy read compatibility", () => {
    expect(PERF_DOMAINS.llm.datasetModule).toBe("perf_llm");
    expect(PERF_DOMAINS.business.datasetModule).toBe("perf_business");
    expect(legacyDatasetModules("llm")).toEqual(["perf_llm", "perf"]);
    expect(perfDomainPath("PR-1", "business", "monitor")).toBe("/testlab/projects/PR-1/perf-tests/business/monitor");
  });
});
