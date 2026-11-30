"use client";

import {notFound, useParams} from "next/navigation";
import {CategoryReport} from "@/features/testlab/legacy/components/reports/category-report";
import {isPerfDomain, PERF_DOMAINS} from "@/features/testlab/perf-domain";

export default function PerfDomainReportsPage() {
  const params = useParams<{projectId: string; domain: string}>();
  if (!isPerfDomain(params.domain)) notFound();
  return <div className="space-y-4">
    <div><h2 className="text-lg font-semibold">{PERF_DOMAINS[params.domain].title}报告</h2>
      <p className="text-sm text-muted-foreground">本域场景的执行统计与最近记录</p></div>
    <CategoryReport key={params.domain} projectId={params.projectId} category="perf" perfCategory={params.domain} />
  </div>;
}
