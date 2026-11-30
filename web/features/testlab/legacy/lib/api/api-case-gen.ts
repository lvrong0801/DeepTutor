import { apiClient } from "./client";

// ---------- 类型 ----------

export const API_CASE_TYPES = [
  "接口/正常",
  "接口/边界",
  "接口/异常",
  "接口/鉴权",
  "接口/场景",
] as const;

export const API_PRIORITIES = ["P0", "P1", "P2", "P3"] as const;

export const API_CASE_STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  adopted: "已采纳",
  archived: "已归档",
};

export interface APICaseStep {
  action: string;
  expected: string;
}

export interface APICase {
  id: string;
  case_no: string | null;
  title: string;
  module: string | null;
  sub_module: string | null;
  scenario: string | null;
  feature_point: string | null;
  case_type: string;
  priority: string;
  preconditions: string | null;
  steps: APICaseStep[];
  expected_result: string | null;
  test_data: string | null;
  related_interface: string | null;
  remarks: string | null;
  status: string;
  is_scenario: boolean;
  endpoint_ids: string[];
  script_path: string | null;
  script_stale: boolean;
  endpoint_changed: boolean;
  task_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface APICaseListResponse {
  items: APICase[];
  total: number;
  page: number;
  page_size: number;
}

export interface RunResult {
  run_id: string;
  identifier: string;
  status: string;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration_ms: number;
  output_tail: string;
}

// ---------- REST ----------

const base = (projectIdentifier: string) => `/projects/${projectIdentifier}`;

export const apiCaseGenApi = {
  listCases(
    projectIdentifier: string,
    params: {
      p?: number;
      page_size?: number;
      status?: string;
      priority?: string;
      case_type?: string;
      module?: string;
      scenario?: string;
      is_scenario?: boolean;
      search?: string;
    } = {}
  ) {
    return apiClient.get<APICaseListResponse>(`${base(projectIdentifier)}/api-cases`, { params });
  },

  getCase(projectIdentifier: string, caseId: string) {
    return apiClient.get<APICase>(`${base(projectIdentifier)}/api-cases/${caseId}`);
  },

  updateCase(projectIdentifier: string, caseId: string, body: Partial<APICase>) {
    return apiClient.patch<APICase>(`${base(projectIdentifier)}/api-cases/${caseId}`, body);
  },

  deleteCases(projectIdentifier: string, ids: string[]) {
    return apiClient.post<{ deleted: number }>(`${base(projectIdentifier)}/api-cases/delete`, { ids });
  },

  getScript(projectIdentifier: string, caseId: string) {
    return apiClient.get<{ script_path: string; content: string }>(
      `${base(projectIdentifier)}/api-cases/${caseId}/script`
    );
  },

  // 编辑保存脚本(Monaco 编辑器)— 对齐 web-tests PUT /api/v2/attachments/{id}/content
  updateScript(projectIdentifier: string, caseId: string, content: string) {
    return apiClient.patch<{
      case_id: string;
      script_path: string;
      script_stale: boolean;
      size: number;
    }>(`${base(projectIdentifier)}/api-cases/${caseId}/script`, { content });
  },

  regenerateScript(projectIdentifier: string, caseId: string) {
    return apiClient.post<{ case_id: string; script_path: string }>(
      `${base(projectIdentifier)}/api-cases/${caseId}/regenerate-script`
    );
  },

  runCase(projectIdentifier: string, caseId: string) {
    return apiClient.post<RunResult>(`${base(projectIdentifier)}/api-cases/${caseId}/run`);
  },
};
