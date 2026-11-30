"use client";
import * as React from "react";
import { toast } from "sonner";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/features/testlab/legacy/components/ui/select";
import { listPerfWorkers, type PerfWorker } from "@/features/testlab/legacy/lib/api/perf-workers";

export function pressureWorkerKey(projectId: string): string {
  return `testlab.perf.worker.${projectId}`;
}

export function PressureHostSelector({
  projectId, workerId, onSelect, refreshToken = 0,
}: {
  projectId: string;
  workerId: string;
  onSelect: (workerId: string) => void;
  refreshToken?: number;
}) {
  const [workers, setWorkers] = React.useState<PerfWorker[]>([]);
  const [loading, setLoading] = React.useState(true);
  React.useEffect(() => {
    let active = true;
    setLoading(true);
    void listPerfWorkers(projectId).then(result => {
      if (!active) return;
      setWorkers(result.items);
    }).catch((error: Error) => {
      if (active) toast.error(`读取压测机失败：${error.message}`);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [projectId, refreshToken]);
  return <div className="space-y-1">
    <label className="text-xs text-muted-foreground" htmlFor="pressure-host-select">执行压测机 *</label>
    <Select value={workerId} onValueChange={onSelect}>
      <SelectTrigger id="pressure-host-select" aria-label="执行压测机" className="w-[280px]">
        <SelectValue placeholder={loading ? "正在读取压测机…" : "请选择压测机"} />
      </SelectTrigger>
      <SelectContent>
        {workers.map(worker => <SelectItem key={worker.id} value={worker.id}>
          {worker.name} · {worker.username}@{worker.host}:{worker.port}
        </SelectItem>)}
        {workers.length === 0 && !loading ? <div className="px-3 py-2 text-sm text-muted-foreground">暂无 SSH 压测机，请先点“压测机”添加</div> : null}
      </SelectContent>
    </Select>
  </div>;
}
