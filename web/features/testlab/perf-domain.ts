import type { PerfCategory } from "@/features/testlab/legacy/lib/api/perf-tests";

export type PerfDomain = Extract<PerfCategory, "llm" | "business">;

export const PERF_DOMAINS: Record<PerfDomain, {
  title: string;
  description: string;
  datasetModule: "perf_llm" | "perf_business";
  agentSlug: "perf_llm_agent" | "perf_business_agent";
}> = {
  llm: {title: "大模型性能", description: "大模型推理：TTFT、生成速率与并发承载", datasetModule: "perf_llm", agentSlug: "perf_llm_agent"},
  business: {title: "常规业务性能", description: "常规业务接口：TPS、时延与错误率", datasetModule: "perf_business", agentSlug: "perf_business_agent"},
};

export function isPerfDomain(value: string): value is PerfDomain {
  return value === "llm" || value === "business";
}

export function perfDomainPath(projectId: string, domain: PerfDomain, leaf = "scenarios"): string {
  return `/testlab/projects/${projectId}/perf-tests/${domain}/${leaf}`;
}

export function perfAssistantLabel(domain?: PerfDomain): string {
  return domain ? `${PERF_DOMAINS[domain].title} AI 助手` : "性能测试 AI 助手";
}

export function legacyDatasetModules(domain: PerfDomain): Array<"perf" | "perf_llm" | "perf_business"> {
  return [PERF_DOMAINS[domain].datasetModule, "perf"];
}
