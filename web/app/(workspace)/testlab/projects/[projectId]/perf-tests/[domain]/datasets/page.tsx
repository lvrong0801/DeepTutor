"use client";

import {notFound, useParams} from "next/navigation";
import { DatasetsPage } from "@/features/testlab/legacy/components/datasets/datasets-page";
import {isPerfDomain, PERF_DOMAINS} from "@/features/testlab/perf-domain";

export default function PerfDomainDatasetsPage() {
  const params = useParams<{projectId: string; domain: string}>();
  if (!isPerfDomain(params.domain)) notFound();
  return <DatasetsPage key={`${params.projectId}-${params.domain}`} module={PERF_DOMAINS[params.domain].datasetModule} />;
}
