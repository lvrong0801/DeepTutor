import { apiClient } from "./client";

export interface PerfWorker {
  id: string;
  identifier: string;
  name: string;
  host: string;
  port: number;
  username?: string;
  description?: string;
}

export interface PerfWorkerDependency {
  available: boolean;
  error?: string | null;
}

export interface PerfWorkerRuntime {
  success: boolean;
  message: string;
  ready?: boolean | Record<"llm" | "business", boolean>;
  dependencies?: Partial<Record<"llm" | "business", PerfWorkerDependency>>;
  remote_root?: string;
  python_executable?: string;
}

export interface PerfWorkerPayload {
  name: string;
  host: string;
  port?: number;
  username?: string;
  password?: string;
  ssh_key_path?: string;
  description?: string;
}

export async function listPerfWorkers(projectId: string): Promise<{total: number; items: PerfWorker[]}> {
  return apiClient.get(`/projects/${projectId}/perf-workers`);
}
export async function createPerfWorker(projectId: string, data: PerfWorkerPayload): Promise<PerfWorker> {
  return apiClient.post(`/projects/${projectId}/perf-workers`, data);
}
export async function updatePerfWorker(projectId: string, id: string, data: Partial<PerfWorkerPayload>): Promise<PerfWorker> {
  return apiClient.patch(`/projects/${projectId}/perf-workers/${id}`, data);
}
export async function deletePerfWorker(projectId: string, id: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/perf-workers/${id}`);
}
export async function testPerfWorker(projectId: string, id: string): Promise<PerfWorkerRuntime> {
  return apiClient.post(`/projects/${projectId}/perf-workers/${id}/test`, {});
}
