import {notFound, redirect} from "next/navigation";
import {isPerfDomain} from "@/features/testlab/perf-domain";

export default async function PerfDomainPage({params}: {params: Promise<{projectId: string; domain: string}>}) {
  const {projectId, domain} = await params;
  if (!isPerfDomain(domain)) notFound();
  redirect(`/testlab/projects/${projectId}/perf-tests/${domain}/scenarios`);
}
