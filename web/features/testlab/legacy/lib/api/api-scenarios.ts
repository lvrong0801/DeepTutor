/**
 * API 场景(场景设计页)相关 API 客户端
 * 对应后端 api_case_gen.py 的 /api-scenarios 路由组
 */

import { apiClient } from "./client";

// ==================== 类型定义 ====================

export interface APIScenario {
  id: string;
  name: string;
  folder_id: string | null;
  total_cases: number;
  with_script_count: number;
  priorities: string[];
  latest_case_at: string | null;
  created_at: string | null;
  sort_order: number | null;
}

export interface APIScenarioGenerateResponse {
  task_id: string;
  strategy: "existing" | "merge" | "new";
  scenario: { id: string; name: string };
  endpoint_count: number;
  message: string;
}

// ==================== API 函数 ====================

const base = (projectIdentifier: string) => `/projects/${projectIdentifier}`;

export async function reorderAPIScenarios(
  projectIdentifier: string,
  folderId: string,
  items: { id: string; sort_order: string | null }[]
) {
  return apiClient.put<{ items: { id: string; sort_order: number }[]; scope: "folder" }>(
    `${base(projectIdentifier)}/api-scenarios/order`,
    { folder_id: folderId, items }
  );
}

export const apiScenarioApi = {
  /** 场景列表(folder_id 过滤到某文件夹,search 模糊匹配名称) */
  list(projectIdentifier: string, params: { folder_id?: string; search?: string } = {}) {
    return apiClient.get<{ items: APIScenario[]; total: number }>(
      `${base(projectIdentifier)}/api-scenarios`,
      { params }
    );
  },

  /** 更新场景:改名(级联用例)/移动文件夹(folder_id 传 null 移出) */
  update(
    projectIdentifier: string,
    scenarioId: string,
    body: { name?: string; folder_id?: string | null }
  ) {
    return apiClient.patch<{ id: string; name: string; folder_id: string | null }>(
      `${base(projectIdentifier)}/api-scenarios/${scenarioId}`,
      body
    );
  },

  /** 批量归纳场景到文件夹(folder_id 传 null 移出) */
  batchMove(projectIdentifier: string, ids: string[], folderId: string | null) {
    return apiClient.post<{ moved: number; folder_id: string | null }>(
      `${base(projectIdentifier)}/api-scenarios/batch-move`,
      { ids, folder_id: folderId }
    );
  },

  /** 批量执行 N 个场景下所有用例(含无脚本的,后台 runner 自行报错) */
  batchRun(projectIdentifier: string, scenarioIds: string[]) {
    return apiClient.post<{
      scenarios: { id: string; name: string }[];
      total_cases: number;
      triggered: number;
      skipped_no_script: number;
      items: {
        case_id: string;
        case_no: string;
        title: string;
        scenario: string | null;
        status: "queued" | "skipped";
        reason?: string;
      }[];
    }>(`${base(projectIdentifier)}/api-scenarios/batch-run`, {
      scenario_ids: scenarioIds,
    });
  },

  /** 删除场景(名下还有用例时后端 409 拦截) */
  remove(projectIdentifier: string, scenarioId: string) {
    return apiClient.delete<{ deleted: boolean; id: string; name: string }>(
      `${base(projectIdentifier)}/api-scenarios/${scenarioId}`
    );
  },

  /** 场景「AI 生成测试」:三策略补用例 → 起四阶段管线任务,进度到「用例设计」看 */
  generateTests(
    projectIdentifier: string,
    scenarioId: string,
    body: {
      strategy?: "existing" | "merge" | "new";
      notes?: string;
      endpoint_ids?: string[];
    } = {}
  ) {
    return apiClient.post<APIScenarioGenerateResponse>(
      `${base(projectIdentifier)}/api-scenarios/${scenarioId}/generate-tests`,
      body
    );
  },
};
