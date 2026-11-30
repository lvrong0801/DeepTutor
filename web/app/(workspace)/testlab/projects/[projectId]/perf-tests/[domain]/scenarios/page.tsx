"use client";

import {notFound, useParams} from "next/navigation";
import {isPerfDomain} from "@/features/testlab/perf-domain";
import {PerfScenariosView} from "@/app/(workspace)/testlab/projects/[projectId]/perf-tests/scenarios/page";

export default function PerfDomainScenariosPage() {
  const params = useParams<{domain: string}>();
  if (!isPerfDomain(params.domain)) notFound();
  return <PerfScenariosView key={params.domain} domain={params.domain} />;
}
