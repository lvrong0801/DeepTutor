/** 定时测试任务 API */

import { apiClient } from "./client";

export interface ScheduledTask {
  id: string;
  name: string;
  module: string;
  target_type: string;
  target_ids: string[];
  target_config: {
    dataset_name?: string;
    base_url?: string;
    variables?: Record<string, unknown>;
    headless?: boolean;
    device_id?: string | null;
    timeout?: number;
    [k: string]: unknown;
  };
  trigger_type: "cron" | "interval" | "once";
  trigger_config: Record<string, unknown>;
  max_rounds: number | null;
  rounds_done: number;
  status: "active" | "paused" | "completed";
  next_run_at: string | null;
  last_run_at: string | null;
  last_status: "passed" | "failed" | "error" | null;
  created_at: string | null;
}

export interface TaskRunSummaryItem {
  target_id: string;
  name: string;
  status: "passed" | "failed" | "error" | "skipped";
  detail: string;
  parent_run_id?: string;
  parent_run_identifier?: string;
}

export interface ScheduledTaskRun {
  id: string;
  round_no: number;
  status: "running" | "passed" | "failed" | "error";
  started_at: string | null;
  finished_at: string | null;
  created_at: string | null;
  summary?: TaskRunSummaryItem[];
}

export interface TargetOption {
  id: string;
  name: string;
  identifier?: string;
  steps?: number;
  cases?: number;
  kind?: string;
  folder_id?: string | null;
}

export interface TargetFolder {
  id: string;
  name: string;
  parent_id: string | null;
  folder_type: string;
}

export interface TaskIn {
  name: string;
  module: string;
  target_type: string;
  target_ids: string[];
  target_config: Record<string, unknown>;
  trigger_type: string;
  trigger_config: Record<string, unknown>;
  max_rounds?: number | null;
}

const base = (pid: string) => `/projects/${pid}/scheduled-tasks`;

export const scheduledTaskApi = {
  list(pid: string) {
    return apiClient.get<{ items: ScheduledTask[]; total: number }>(base(pid));
  },
  targets(pid: string, module: string) {
    return apiClient.get<Record<string, TargetOption[] | { name: string; kind: string }[]>>(
      `${base(pid)}/targets`,
      { params: { module } }
    );
  },
  create(pid: string, body: TaskIn) {
    return apiClient.post<ScheduledTask>(base(pid), body);
  },
  update(pid: string, id: string, body: Partial<TaskIn>) {
    return apiClient.patch<ScheduledTask>(`${base(pid)}/${id}`, body);
  },
  toggle(pid: string, id: string) {
    return apiClient.post<ScheduledTask>(`${base(pid)}/${id}/toggle`);
  },
  runNow(pid: string, id: string) {
    return apiClient.post<{ started: boolean; round_no: number; schedule_run_id: string }>(`${base(pid)}/${id}/run-now`);
  },
  remove(pid: string, id: string) {
    return apiClient.delete<{ deleted: boolean; name: string }>(`${base(pid)}/${id}`);
  },
  runs(pid: string, id: string, page = 1) {
    return apiClient.get<{ total: number; items: ScheduledTaskRun[] }>(`${base(pid)}/${id}/runs`, {
      params: { page },
    });
  },
  runDetail(pid: string, id: string, runId: string) {
    return apiClient.get<ScheduledTaskRun>(`${base(pid)}/${id}/runs/${runId}`);
  },
};
