// 基础设施工具库 API 客户端

import { apiClient } from "./client";

export type InfraTargetKind = "postgres" | "mysql" | "sqlite" | "ssh";

export interface InfraTarget {
  id: string;
  identifier: string;
  name: string;
  kind: InfraTargetKind;
  host?: string | null;
  port?: number | null;
  database?: string | null;
  username?: string | null;
  password?: string; // 遮蔽回显
  ssh_key_path?: string | null;
  allow_write: boolean;
  description?: string | null;
  // SSH 隧道支持
  ssh_tunnel_host?: string | null;
  ssh_tunnel_port?: number | null;
  ssh_tunnel_username?: string | null;
  ssh_tunnel_password?: string; // 遮蔽回显
  created_at?: string | null;
  updated_at?: string | null;
}

export interface InfraTargetPayload {
  name: string;
  kind: InfraTargetKind;
  host?: string;
  port?: number;
  database?: string;
  username?: string;
  password?: string;
  ssh_key_path?: string;
  allow_write: boolean;
  description?: string;
  // SSH 隧道支持
  ssh_tunnel_host?: string;
  ssh_tunnel_port?: number;
  ssh_tunnel_username?: string;
  ssh_tunnel_password?: string;
}

export async function listInfraTargets(
  projectId: string,
  kind?: InfraTargetKind
): Promise<{ total: number; items: InfraTarget[] }> {
  return apiClient.get(`/projects/${projectId}/infra-targets`, {
    params: kind ? { kind } : undefined,
  });
}

export async function createInfraTarget(
  projectId: string,
  data: InfraTargetPayload
): Promise<InfraTarget> {
  return apiClient.post(`/projects/${projectId}/infra-targets`, data);
}

export async function updateInfraTarget(
  projectId: string,
  id: string,
  data: Partial<InfraTargetPayload>
): Promise<InfraTarget> {
  return apiClient.patch(`/projects/${projectId}/infra-targets/${id}`, data);
}

export async function deleteInfraTarget(projectId: string, id: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/infra-targets/${id}`);
}

export interface InfraTestResult {
  success: boolean;
  latency_ms: number;
  message: string;
}

export async function testInfraTarget(projectId: string, id: string): Promise<InfraTestResult> {
  return apiClient.post(`/projects/${projectId}/infra-targets/${id}/test`, {});
}
