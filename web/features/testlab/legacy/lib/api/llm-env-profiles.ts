// LLM 环境凭证档案 API 客户端

import { apiClient } from "./client";

export interface LlmEnvProfile {
  id: string;
  identifier: string;
  name: string;
  base_url: string;
  model: string;
  api_key: string; // 遮蔽值(sk-V...xxxx),未改动提交遮蔽值后端不覆盖
  description?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface LlmEnvProfilePayload {
  name: string;
  base_url: string;
  model: string;
  api_key: string;
  description?: string;
}

export async function listLlmEnvProfiles(
  projectId: string,
  params?: { search?: string }
): Promise<{ total: number; items: LlmEnvProfile[] }> {
  return apiClient.get(`/projects/${projectId}/llm-env-profiles`, { params });
}

export async function createLlmEnvProfile(
  projectId: string,
  data: LlmEnvProfilePayload
): Promise<LlmEnvProfile> {
  return apiClient.post(`/projects/${projectId}/llm-env-profiles`, data);
}

export async function updateLlmEnvProfile(
  projectId: string,
  profileId: string,
  data: Partial<LlmEnvProfilePayload>
): Promise<LlmEnvProfile> {
  return apiClient.patch(`/projects/${projectId}/llm-env-profiles/${profileId}`, data);
}

export async function deleteLlmEnvProfile(
  projectId: string,
  profileId: string
): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/llm-env-profiles/${profileId}`);
}
