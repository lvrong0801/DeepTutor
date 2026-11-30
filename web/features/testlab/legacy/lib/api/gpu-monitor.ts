// GPU 监控 API 客户端

import { apiClient } from "./client";
import type { PerfDomain } from "@/features/testlab/perf-domain";

export interface MonitorConfig {
  id: string;
  project_id: string;
  name?: string | null;
  api_base_url: string;
  collection_interval: number;
  enabled: boolean;
  description?: string | null;
  category?: PerfDomain | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface MonitorConfigPayload {
  name?: string;
  api_base_url: string;
  api_key?: string;
  collection_interval?: number;
  description?: string;
  category?: PerfDomain;
}

export interface GPUMetric {
  gpu_id: string;
  utilization: number;
  memory_utilization: number;
  memory_used_mb: number;
  memory_total_mb: number;
  temperature: number;
  power_w?: number | null;
}

export interface ModelMetric {
  model_name: string;
  requests_per_minute: number;
  active_requests: number;
  queued_requests: number;
  token_generation_rate: number;
  ttft_p50_ms?: number | null;
  ttft_p95_ms?: number | null;
  ttft_p99_ms?: number | null;
  itl_avg_ms?: number | null;
  tpot_ms?: number | null;
  kv_cache_utilization?: number | null;
  kv_cache_hit_rate?: number | null;
}

export interface MonitorSnapshot {
  id: string;
  perf_run_id: string;
  snapshot_time: number;
  gpu_metrics: GPUMetric[];
  model_metrics: ModelMetric[];
  cluster_summary?: Record<string, any> | null;
}

export interface MonitorReport {
  collection_period: {
    start_time: number;
    end_time: number;
    duration_seconds: number;
    total_snapshots: number;
  };
  gpu_statistics: Record<string, any>;
  model_statistics: Record<string, any>;
  cluster_summary?: Record<string, any>;
  snapshots: Array<{
    timestamp: number;
    gpu_count: number;
    model_count: number;
  }>;
}

export interface MonitorStatus {
  status: "running" | "not_running";
  snapshots_count?: number;
  latest_snapshot_time?: number | null;
  collection_interval?: number;
}

// 配置管理
export async function listMonitorConfigs(projectId: string, category?: PerfDomain): Promise<{ total: number; items: MonitorConfig[] }> {
  return apiClient.get(`/projects/${projectId}/gpu-monitor/configs`, {params: {category}});
}

export async function createMonitorConfig(projectId: string, data: MonitorConfigPayload): Promise<MonitorConfig> {
  return apiClient.post(`/projects/${projectId}/gpu-monitor/configs`, data);
}

export async function updateMonitorConfig(
  projectId: string,
  configId: string,
  data: Partial<MonitorConfigPayload>
): Promise<MonitorConfig> {
  return apiClient.patch(`/projects/${projectId}/gpu-monitor/configs/${configId}`, data);
}

export async function deleteMonitorConfig(projectId: string, configId: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/gpu-monitor/configs/${configId}`);
}

// 监控数据查询
export async function listMonitorSnapshots(
  projectId: string,
  perfRunId: string,
  limit = 100
): Promise<{ total: number; items: MonitorSnapshot[] }> {
  return apiClient.get(`/projects/${projectId}/gpu-monitor/snapshots`, {
    params: { perf_run_id: perfRunId, limit },
  });
}

export async function getMonitorReport(projectId: string, perfRunId: string, category?: PerfDomain): Promise<MonitorReport> {
  return apiClient.get(`/projects/${projectId}/gpu-monitor/report/${perfRunId}`, {params: {category}});
}

// 监控控制
export async function startMonitoring(projectId: string, configId: string): Promise<{ status: string }> {
  return apiClient.post(`/projects/${projectId}/gpu-monitor/start`, { config_id: configId });
}

export async function stopMonitoring(projectId: string): Promise<{ status: string; snapshots_collected?: number }> {
  return apiClient.post(`/projects/${projectId}/gpu-monitor/stop`, {});
}

export async function getMonitoringStatus(projectId: string, category?: PerfDomain): Promise<MonitorStatus> {
  return apiClient.get(`/projects/${projectId}/gpu-monitor/status`, {params: {category}});
}
