// 性能测试 API 客户端

import { apiClient } from "./client";

export type PerfCategory = "llm" | "agent" | "business";
export type PerfRunCategory = PerfCategory | "mixed";
export type PerfStatus = "pending" | "running" | "completed" | "failed" | "cancelled" | "error";

export interface PerfScenario {
  id: string;
  identifier: string;
  name: string;
  category: PerfCategory;
  category_label: string;
  description?: string | null;
  config: Record<string, unknown>;
  thresholds: Record<string, number>;
  script_path?: string | null;
  folder_id?: string | null;
  sort_order: number | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PerfSweepTierResult {
  concurrency: number;
  status: PerfStatus;
  metrics?: PerfMetrics | null;
  error?: string | null;
  error_message?: string | null;
  failure_reasons?: string[] | null;
}

export interface PerfMetrics {
  total_requests: number;
  success: number;
  failed: number;
  error_rate: number;
  rps?: number | null;
  avg_ms?: number | null;
  min_ms?: number | null;
  p50_ms?: number | null;
  p95_ms?: number | null;
  p99_ms?: number | null;
  max_ms?: number | null;
  errors_by_type?: Record<string, number>;
  sampled?: boolean;
  ttft_avg_ms?: number | null;
  ttft_p90_ms?: number | null;
  ttft_p95_ms?: number | null;
  ttft_p99_ms?: number | null;
  steady_cv_pct?: number | null;
  aborted_by_thresholds?: string[] | null;
  gpu_telemetry?: {
    samples?: number;
    avg_util_pct?: number;
    max_util_pct?: number;
    avg_mem_pct?: number;
    max_power_w?: number;
    max_temp_c?: number;
    errors?: string[];
  } | null;
  completion_tokens_total?: number | null;
  tokens_per_sec_avg?: number | null;
  // EvalScope(llm)专属
  engine?: string;
  tpot_avg_ms?: number | null;
  itl_avg_ms?: number | null;
  total_throughput_tok_s?: number | null;
  kv_cache_hit_rate_pct?: number | null;
  tail?: string[];
  // sweep 扫荡档位进度
  sweep_tiers?: PerfSweepTierResult[] | null;
  scenarios?: PerfOperationScenario[];
  current_tier?: number | null;
  tiers_completed?: number | null;
  tiers_planned?: number | null;
}

export interface PerfOperationScenario {
  scenario_id: string;
  scenario_identifier?: string;
  name?: string;
  scenario_name?: string;
  category: PerfCategory;
  status: PerfStatus;
  metrics?: PerfMetrics | null;
  config?: Record<string, unknown>;
  thresholds?: Record<string, number> | null;
  error_message?: string | null;
  failure_reasons?: string[] | null;
  sweep_tiers?: PerfSweepTierResult[] | null;
}

export interface PerfRunLive {
  running: boolean;
  engine?: string;
  elapsed_ms: number;
  progress: PerfMetrics;
  in_flight: number;
  scenario_index?: number | null;
  scenario_name?: string | null;
  current_tier?: number | null;
  tiers_planned?: number | null;
  tiers_completed?: number | null;
}

export interface PerfRun {
  id: string;
  identifier: string;
  name: string;
  category: PerfRunCategory;
  category_label: string;
  status: PerfStatus;
  scope?: "operation" | string | null;
  scenario_count?: number;
  scenarios?: PerfOperationScenario[];
  scenario_id?: string | null;
  config: Record<string, unknown>;
  metrics?: PerfMetrics | null;
  failure_reasons?: string[] | null;
  error_message?: string | null;
  duration_ms?: number | null;
  started_at?: string | null;
  finished_at?: string | null;
  created_at?: string | null;
  live?: PerfRunLive | null;
  has_report?: boolean;
  /** 批量执行分组 ID(同批多次启动共用,报告页聚合) */
  group_id?: string | null;
  /** 组态聚合:是否为组合记录(含多个子 run) */
  is_group?: boolean;
  /** 组态聚合:子 run 数 */
  total?: number;
  /** 组态聚合:子 run 摘要列表(children 的 PerfRun 已简化,无 live) */
  children?: PerfRun[];
}

export interface BatchRunResult {
  run_id: string;
  scenario_count: number;
  total: number;
  items: PerfRun[];
  run: PerfRun;
  /** 兼容旧响应；新父运行的公开主键是 run_id，不是历史物理分组。 */
  group_id: string;
}

export interface PerfOverviewRun {
  id: string;
  identifier: string;
  name: string;
  status: string;
  created_at?: string | null;
  duration_ms?: number | null;
  rps?: number | null;
  p95_ms?: number | null;
  error_rate?: number | null;
  ttft_avg_ms?: number | null;
  tokens_per_sec_avg?: number | null;
  total_requests?: number | null;
}

export interface PerfOverviewModule {
  label: string;
  scenario_count: number;
  total_runs: number;
  running_count: number;
  last_run?: PerfOverviewRun | null;
  recent_runs: PerfOverviewRun[];
}

export interface PerfOverview {
  modules: Record<PerfCategory, PerfOverviewModule>;
}

export async function getPerfOverview(projectId: string): Promise<PerfOverview> {
  return apiClient.get<PerfOverview>(`/projects/${projectId}/perf-overview`);
}

export async function listPerfScenarios(
  projectId: string,
  params?: { category?: string; search?: string; folder_id?: string; unfiled?: boolean }
): Promise<{ total: number; items: PerfScenario[] }> {
  return apiClient.get(`/projects/${projectId}/perf-scenarios`, { params });
}

export async function reorderPerfScenarios(
  projectId: string,
  folderId: string,
  items: { id: string; sort_order: string | null }[]
) {
  return apiClient.put<{ items: { id: string; sort_order: number }[]; scope: "folder" }>(
    `/projects/${projectId}/perf-scenarios/order`,
    { folder_id: folderId, items }
  );
}

export async function createPerfScenario(
  projectId: string,
  data: {
    name: string;
    category: PerfCategory;
    description?: string;
    config?: Record<string, unknown>;
    thresholds?: Record<string, number>;
    folder_id?: string;
  }
): Promise<PerfScenario> {
  return apiClient.post(`/projects/${projectId}/perf-scenarios`, data);
}

export async function updatePerfScenario(
  projectId: string,
  scenarioId: string,
  data: Partial<{
    name: string;
    category: PerfCategory;
    description: string;
    config: Record<string, unknown>;
    thresholds: Record<string, number>;
    folder_id: string | null;
  }>
): Promise<PerfScenario> {
  return apiClient.patch(`/projects/${projectId}/perf-scenarios/${scenarioId}`, data);
}

export async function deletePerfScenario(
  projectId: string,
  scenarioId: string
): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/perf-scenarios/${scenarioId}`);
}

export interface PerfScriptFile {
  name: string;
  content: string;
}

export async function getPerfScenarioScript(
  projectId: string,
  scenarioId: string
): Promise<{ script_path: string; content: string; files?: PerfScriptFile[] }> {
  return apiClient.get(`/projects/${projectId}/perf-scenarios/${scenarioId}/script`);
}

export async function startPerfRun(
  projectId: string,
  scenarioId: string,
  workerId: string,
  groupId?: string,
  confirmModelRequests?: boolean,
): Promise<PerfRun> {
  return apiClient.post(`/projects/${projectId}/perf-runs`, {
    scenario_id: scenarioId,
    worker_id: workerId,
    ...(groupId ? { group_id: groupId } : {}),
    confirm_model_requests: confirmModelRequests === true,
  });
}

/** 批量启动多个场景的压测,共享 group_id,报告页聚合为一条记录 */
export async function startPerfRunBatch(
  projectId: string,
  scenarioIds: string[],
  workerId: string,
): Promise<BatchRunResult> {
  return apiClient.post(`/projects/${projectId}/perf-runs/batch`, {
    scenario_ids: scenarioIds,
    worker_id: workerId,
  });
}

export async function listPerfRuns(
  projectId: string,
  params?: {
    category?: string;
    status?: string;
    search?: string;
    page?: number;
    page_size?: number;
  }
): Promise<{ total: number; page: number; page_size: number; items: PerfRun[] }> {
  return apiClient.get(`/projects/${projectId}/perf-runs`, { params });
}

export async function getPerfRun(projectId: string, runId: string): Promise<PerfRun> {
  return apiClient.get(`/projects/${projectId}/perf-runs/${runId}`);
}

export async function cancelPerfRun(
  projectId: string,
  runId: string
): Promise<{ cancelled: boolean; identifier: string }> {
  return apiClient.post(`/projects/${projectId}/perf-runs/${runId}/cancel`);
}

export async function deletePerfRun(projectId: string, runId: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/perf-runs/${runId}`);
}

// ------------------------------------------------------------ sweep 扫荡

export interface SweepTier {
  concurrency: number;
  identifier?: string;
  status?: string;
  rps?: number | null;
  tokens_per_sec?: number | null;
  p95_ms?: number | null;
  ttft_p95_ms?: number | null;
  error_rate?: number | null;
  bw_growth_pct?: number;
  p95_growth_pct?: number;
  hits: string[];
}

export interface SweepAnalysis {
  found: boolean;
  knee_concurrency?: number | null;
  waterline_concurrency?: number | null;
  peak_tokens_per_sec?: number | null;
  baseline_ttft_p95_ms?: number | null;
  rules: string[];
  tiers: SweepTier[];
  scenario?: { id: string; identifier: string; name: string };
}

export function isSweepScenario(s: PerfScenario): boolean {
  return Array.isArray((s.config as Record<string, unknown>)?.concurrency);
}

export async function getSweepAnalysis(
  projectId: string,
  scenarioId: string,
  baselineRunId?: string
): Promise<SweepAnalysis> {
  return apiClient.get(
    `/projects/${projectId}/perf-scenarios/${scenarioId}/sweep-analysis`,
    { params: baselineRunId ? { baseline_run_id: baselineRunId } : undefined }
  );
}

export async function backfillSweepHold(
  projectId: string,
  scenarioId: string,
  data?: { baseline_run_id?: string; duration_seconds?: number }
): Promise<PerfScenario> {
  return apiClient.post(
    `/projects/${projectId}/perf-scenarios/${scenarioId}/sweep-backfill-hold`,
    data ?? {}
  );
}
