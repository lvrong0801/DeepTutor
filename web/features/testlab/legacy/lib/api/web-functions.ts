/**
 * Web 功能和子功能相关的 API 客户端函数
 */

import { apiClient } from "./client";

// ==================== 类型定义 ====================

export interface WebFunction {
  id: string;
  identifier: string;
  display_name: string;
  name: string;
  description: string | null;
  base_url: string | null;
  business_module: string | null;
  navigation: any;
  pages: any;
  tags: any;
  custom_config: any;
  folder_id: string | null;
  total_sub_functions: number;
  total_test_cases: number;
  total_test_runs: number;
  last_run_status: string | null;
  sort_order: number;
  created_at: string;
  updated_at: string | null;
}

export interface WebSubFunction {
  id: string;
  identifier: string;
  function_id: string;
  display_name: string;
  name: string;
  description: string | null;
  test_type: string;
  target_pages: any;
  test_scenario: string | null;
  test_data: any;
  expected_results: any;
  priority: string;
  tags: any;
  custom_config: any;
  folder_id: string | null;
  total_test_cases: number;
  total_test_runs: number;
  last_run_status: string | null;
  sort_order: number;
  created_at: string;
  updated_at: string | null;
}

export interface CreateWebFunctionRequest {
  display_name: string;
  name: string;
  folder_id?: string;
  description?: string;
  base_url?: string;
  business_module?: string;
  navigation?: any;
  pages?: any;
  tags?: any;
  custom_config?: any;
  sort_order?: number;
}

export interface UpdateWebFunctionRequest {
  display_name?: string;
  name?: string;
  folder_id?: string | null;
  description?: string;
  base_url?: string;
  business_module?: string;
  navigation?: any;
  pages?: any;
  tags?: any;
  custom_config?: any;
  sort_order?: number;
}

export interface CreateWebSubFunctionRequest {
  function_id: string;
  display_name: string;
  name: string;
  folder_id?: string;
  description?: string;
  test_type?: string;
  target_pages?: any;
  test_scenario?: string;
  test_data?: any;
  expected_results?: any;
  priority?: string;
  tags?: any;
  custom_config?: any;
  sort_order?: number;
}

export interface ReorderWebSubFunctionsRequest {
  items: { id: string; sort_order: string }[];
  folder_id?: string | null;
  function_id?: string;
}

export interface UpdateWebSubFunctionRequest {
  identifier?: string;
  display_name?: string;
  name?: string;
  /** 归属文件夹 ID；传 null 表示移出文件夹 */
  folder_id?: string | null;
  description?: string;
  test_type?: string;
  target_pages?: any;
  test_scenario?: string;
  test_data?: any;
  expected_results?: any;
  priority?: string;
  tags?: any;
  custom_config?: any;
  sort_order?: number;
}

export interface WebFunctionListResponse {
  items: WebFunction[];
  total: number;
  offset: number;
  limit: number;
}

export interface WebSubFunctionListResponse {
  items: WebSubFunction[];
  total: number;
  offset: number;
  limit: number;
}

export interface WebSubFunctionDeletionResult {
  success: boolean;
  requires_confirmation: boolean;
  sub_function_id: string;
  scene_identifier: string;
  display_name: string;
  artifact_counts: { suites: number; runs: number; attachments: number };
  suites: string[];
  removable_runs: string[];
  preserved_shared_runs: { id: string; identifier: string; reason: string }[];
  object_definition_preserved: boolean;
  message: string;
  backup_path?: string;
  verification?: Record<string, boolean>;
}

export function webSceneDeletionNote(preview: WebSubFunctionDeletionResult): string {
  const counts = preview.artifact_counts;
  const scope = `将备份并删除 ${counts.suites} 个测试套件、${counts.runs} 条场景专属运行、${counts.attachments} 个附件，然后删除场景定义及脚本文件。`;
  const shared = preview.preserved_shared_runs.length;
  return `${scope}${shared ? `另有 ${shared} 条与其他场景共享的运行及其证据将完整保留。` : ""}备份成功后才开始删除，请勿重复提交。`;
}

// ==================== Web 功能 API 函数 ====================

/**
 * 获取项目的 Web 功能列表
 */
export async function listWebFunctions(
  projectIdentifier: string,
  params?: {
    p?: number;
    page_size?: number;
    folder_id?: string;
    unfiled?: boolean;
    search?: string;
  }
): Promise<WebFunctionListResponse> {
  const response = await apiClient.get<{ data: WebFunctionListResponse }>(
    `/projects/${projectIdentifier}/web-functions`,
    { params }
  );
  return response.data;
}

/**
 * 获取 Web 功能详情
 */
export async function getWebFunction(
  projectIdentifier: string,
  functionId: string
): Promise<WebFunction> {
  const response = await apiClient.get<{ data: WebFunction }>(
    `/projects/${projectIdentifier}/web-functions/${functionId}`
  );
  return response.data;
}

/**
 * 创建 Web 功能
 */
export async function createWebFunction(
  projectIdentifier: string,
  data: CreateWebFunctionRequest
): Promise<WebFunction> {
  const response = await apiClient.post<{ data: WebFunction }>(
    `/projects/${projectIdentifier}/web-functions`,
    data
  );
  return response.data;
}

/**
 * 更新 Web 功能
 */
export async function updateWebFunction(
  projectIdentifier: string,
  functionId: string,
  data: UpdateWebFunctionRequest
): Promise<WebFunction> {
  const response = await apiClient.patch<{ data: WebFunction }>(
    `/projects/${projectIdentifier}/web-functions/${functionId}`,
    data
  );
  return response.data;
}

/**
 * 删除 Web 功能
 */
export async function deleteWebFunction(
  projectIdentifier: string,
  functionId: string
): Promise<{ success: boolean; message: string }> {
  const response = await apiClient.delete<{ data: { success: boolean; message: string } }>(
    `/projects/${projectIdentifier}/web-functions/${functionId}`
  );
  return response.data;
}

/**
 * 批量执行 Web 功能下所有 Web 测试
 */
export interface WebFunctionBatchRunResult {
  functions: { id: string; name: string }[];
  total_tests: number;
  triggered: number;
  skipped_no_script: number;
  items: {
    web_test_id: string;
    name: string;
    function_id: string | null;
    status: "queued" | "skipped";
    reason?: string;
  }[];
}

export async function batchRunWebFunctions(
  projectIdentifier: string,
  functionIds: string[]
): Promise<WebFunctionBatchRunResult> {
  const response = await apiClient.post<{
    success: boolean;
    data: WebFunctionBatchRunResult;
    message?: string;
  }>(`/projects/${projectIdentifier}/web-functions/batch-run`, {
    function_ids: functionIds,
  });
  return response.data;
}

// ==================== AI 生成测试 ====================

export interface GenerateTestsRequest {
  prompt?: string;
  web_execution_mode?: "headful" | "headless";
}

export interface GenerateTestsResponse {
  sub_function_id: string;
  thread_id: string;
  total_test_cases_added: number;
  artifact_attachment_ids: string[];
  message: string;
}

/**
 * 触发 AI (web_agent) 为指定 Web 子功能生成测试用例。
 * 走 backend 中转至 LangGraph :2026, 同步等结果(默认 60s 内 V1)。
 * 落库后前端刷新即可见图标由灰时钟 → 绿对勾。
 */
export async function generateTestsForSubFunction(
  projectIdentifier: string,
  subFunctionId: string,
  body: GenerateTestsRequest = {}
): Promise<GenerateTestsResponse> {
  const response = await apiClient.post<{
    success: boolean;
    data: GenerateTestsResponse & { error?: string };
    message?: string;
  }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions/${subFunctionId}/generate-tests`,
    body
    // V1 同步等待 web_agent 一次 run (30-90s), fetch 无 timeout 字段,
    // 后端 :8200 自己有 600s 超时, 浏览器默认长时间挂起即可
  );
  if (response.data.error) {
    throw new Error(response.data.error);
  }
  return response.data;
}

// ==================== Web 子功能 API 函数 ====================

/**
 * 获取项目的 Web 子功能列表
 */
export async function listWebSubFunctions(
  projectIdentifier: string,
  params?: {
    p?: number;
    page_size?: number;
    function_id?: string;
    folder_id?: string;
    unfiled?: boolean;
    search?: string;
  }
): Promise<WebSubFunctionListResponse> {
  const response = await apiClient.get<{ data: WebSubFunctionListResponse }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions`,
    { params }
  );
  return response.data;
}

/**
 * 获取 Web 子功能详情
 */
export async function getWebSubFunction(
  projectIdentifier: string,
  subFunctionId: string
): Promise<WebSubFunction> {
  const response = await apiClient.get<{ data: WebSubFunction }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions/${subFunctionId}`
  );
  return response.data;
}

/**
 * 创建 Web 子功能
 */
export async function createWebSubFunction(
  projectIdentifier: string,
  data: CreateWebSubFunctionRequest
): Promise<WebSubFunction> {
  const response = await apiClient.post<{ data: WebSubFunction }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions`,
    data
  );
  return response.data;
}

/**
 * 更新 Web 子功能
 */
export async function updateWebSubFunction(
  projectIdentifier: string,
  subFunctionId: string,
  data: UpdateWebSubFunctionRequest
): Promise<WebSubFunction> {
  const response = await apiClient.patch<{ data: WebSubFunction }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions/${subFunctionId}`,
    data
  );
  return response.data;
}

/**
 * 原子保存同一文件夹或功能下的完整场景顺序。
 */
export async function reorderWebSubFunctions(
  projectIdentifier: string,
  data: ReorderWebSubFunctionsRequest
): Promise<{ items: { id: string; sort_order: number }[] }> {
  const response = await apiClient.put<{
    data: { items: { id: string; sort_order: number }[] };
  }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions/order`,
    data
  );
  return response.data;
}

/**
 * 删除 Web 子功能
 */
export function deleteWebSubFunction(
  projectIdentifier: string,
  subFunctionId: string
): Promise<WebSubFunctionDeletionResult>;
export function deleteWebSubFunction(
  projectIdentifier: string,
  subFunctionId: string,
  confirmation: { confirm: true; expected_identifier: string }
): Promise<WebSubFunctionDeletionResult>;
export async function deleteWebSubFunction(
  projectIdentifier: string,
  subFunctionId: string,
  confirmation?: { confirm: true; expected_identifier: string }
): Promise<WebSubFunctionDeletionResult> {
  const response = await apiClient.delete<{ data: WebSubFunctionDeletionResult }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions/${subFunctionId}`,
    confirmation ? { data: confirmation } : undefined
  );
  return response.data;
}

/**
 * 获取文件夹下的 Web 功能
 */
export async function getFolderWebFunctions(
  projectIdentifier: string,
  folderId: string,
  params?: {
    offset?: number;
    limit?: number;
    search?: string;
  }
): Promise<WebFunctionListResponse> {
  const response = await apiClient.get<{ data: WebFunctionListResponse }>(
    `/projects/${projectIdentifier}/web-functions`,
    {
      params: {
        ...params,
        folder_id: folderId,
      },
    }
  );
  return response.data;
}

/**
 * 获取文件夹下的 Web 子功能
 */
export async function getFolderWebSubFunctions(
  projectIdentifier: string,
  folderId: string,
  params?: {
    offset?: number;
    limit?: number;
    search?: string;
  }
): Promise<WebSubFunctionListResponse> {
  const response = await apiClient.get<{ data: WebSubFunctionListResponse }>(
    `/projects/${projectIdentifier}/web-functions/sub-functions`,
    {
      params: {
        ...params,
        folder_id: folderId,
      },
    }
  );
  return response.data;
}
