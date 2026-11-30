import { apiClient } from "./client";

export type AndroidScenarioPriority = "P0" | "P1" | "P2";

export interface AndroidTestScenario {
  id: string;
  identifier: string;
  project_id: string;
  folder_id: string | null;
  name: string;
  description: string | null;
  priority: AndroidScenarioPriority;
  tags: string[];
  app_package: string | null;
  device_id: string | null;
  apk_path: string | null;
  status: string;
  sort_order: number;
  total_test_runs: number;
  last_run_status: string | null;
  custom_config: Record<string, unknown> | null;
  script_path?: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface AndroidScenarioListResponse {
  items: AndroidTestScenario[];
  total: number;
  page: number;
  page_size: number;
}

export interface CreateAndroidScenarioRequest {
  name: string;
  description?: string;
  priority?: AndroidScenarioPriority;
  tags?: string[];
  folder_id?: string;
  app_package?: string;
  device_id?: string;
  apk_path?: string;
  custom_config?: Record<string, unknown>;
}

export async function listAndroidScenarios(
  projectIdentifier: string,
  params?: { p?: number; page_size?: number; search?: string }
): Promise<AndroidScenarioListResponse> {
  const response = await apiClient.get<{ data: AndroidScenarioListResponse }>(
    `/projects/${projectIdentifier}/android-tests/scenarios`,
    { params }
  );
  return response.data;
}

export async function reorderAndroidScenarios(
  projectIdentifier: string,
  items: { id: string; sort_order: string | null }[]
) {
  const response = await apiClient.put<{
    data: { items: { id: string; sort_order: number }[]; scope: "project" };
  }>(`${base(projectIdentifier)}/scenarios/order`, { items });
  return response.data;
}

export async function createAndroidScenario(
  projectIdentifier: string,
  data: CreateAndroidScenarioRequest
): Promise<AndroidTestScenario> {
  const response = await apiClient.post<{ data: AndroidTestScenario }>(
    `/projects/${projectIdentifier}/android-tests/scenarios`,
    data
  );
  return response.data;
}

export async function deleteAndroidScenario(
  projectIdentifier: string,
  scenarioId: string
): Promise<void> {
  await apiClient.delete(
    `/projects/${projectIdentifier}/android-tests/scenarios/${scenarioId}`
  );
}

export interface AndroidRun {
  id: string;
  run_id: string;
  identifier: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled" | string;
  scenario_id: string | null;
  total_tests: number;
  passed_tests: number;
  failed_tests: number;
  skipped_tests: number;
  execution_config: {
    scope?: string;
    selected_scenarios?: Record<string, unknown>[];
    scenarios?: Record<string, unknown>[];
    cases?: Record<string, unknown>[];
    [key: string]: unknown;
  };
  error_message?: string | null;
  duration_ms?: number | null;
  report_path?: string | null;
  created_at: string | null;
}

const base = (projectIdentifier: string) => `/projects/${projectIdentifier}/android-tests`;

export async function getAndroidScenario(
  projectIdentifier: string,
  scenarioId: string
): Promise<AndroidTestScenario> {
  const response = await apiClient.get<{ data: AndroidTestScenario }>(`${base(projectIdentifier)}/scenarios/${scenarioId}`);
  return response.data;
}

export interface AndroidScriptAttachment {
  attachment_id: string;
  file_name: string;
  object_name: string;
  description: string | null;
  created_at: string | null;
}

export async function listAndroidScriptAttachments(
  projectIdentifier: string
): Promise<{ items: AndroidScriptAttachment[]; total: number }> {
  return apiClient.get(`${base(projectIdentifier)}/script-attachments`);
}

export async function bindAndroidScenarioScript(
  projectIdentifier: string,
  scenarioId: string,
  attachmentId: string
): Promise<AndroidTestScenario> {
  return apiClient.put(`${base(projectIdentifier)}/scenarios/${scenarioId}/script`, { attachment_id: attachmentId });
}

/** 一次选择创建唯一公开父运行，不暴露原子场景执行记录。 */
export async function executeAndroidScenarios(
  projectIdentifier: string,
  scenarioIds: string[],
  options: { device_id?: string; timeout?: number } = {}
): Promise<AndroidRun> {
  return apiClient.post(`${base(projectIdentifier)}/runs`, {
    scenario_ids: scenarioIds,
    ...options,
  });
}

export async function listAndroidRuns(projectIdentifier: string): Promise<{ total: number; items: AndroidRun[] }> {
  return apiClient.get(`${base(projectIdentifier)}/runs`);
}

export async function getAndroidRun(projectIdentifier: string, runId: string): Promise<AndroidRun> {
  return apiClient.get(`${base(projectIdentifier)}/runs/${runId}`);
}

export async function cancelAndroidRun(
  projectIdentifier: string,
  runId: string
): Promise<{ cancelled: boolean; status: string }> {
  return apiClient.post(`${base(projectIdentifier)}/runs/${runId}/cancel`);
}
