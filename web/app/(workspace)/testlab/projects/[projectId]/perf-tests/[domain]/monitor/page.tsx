"use client";

import {notFound, useParams} from "next/navigation";
import {isPerfDomain} from "@/features/testlab/perf-domain";
import {GPUMonitorDashboard} from "@/app/(workspace)/testlab/projects/[projectId]/perf-tests/monitor/page";

export default function PerfDomainMonitorPage() {
  const params = useParams<{domain: string}>();
  if (!isPerfDomain(params.domain)) notFound();
  return <GPUMonitorDashboard key={`${params.domain}-monitor`} domain={params.domain} />;
}
