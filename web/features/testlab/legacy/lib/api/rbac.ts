/**
 * RBAC (roles / users / project members) API client
 *
 * 后端路由(全部走 apiClient, cookie + /api/v2 前缀):
 *   /api/v2/admin/users/*                     — admin 建/查/改/删用户、重置密码
 *   /api/v2/projects/{identifier}/members/*   — 项目成员列表 / 增加 / 移除 / 改角色
 *
 * 项目路径段用 identifier(string, 如 "PR-0001") 与项目其它接口保持一致;
 * 后端 project_members 内部会解析成 UUID 给 permissions/service 层。
 *
 * 权限语义与后端 security/permissions.py 保持一致:
 *   - admin       全平台(全部 admin/users 接口 + 任意项目 member 管理)
 *   - owner       单项目内可 manage members(对接 /projects/{id}/members 写接口)
 *   - member      仅可 read members(GET 列表)
 */
import { apiClient } from "./client";
import type { MessageResponse, PaginatedResponse, SuccessResponse } from "./types";

// ============================================================ 类型(对齐后端 schemas/admin_user.py)

export type PlatformRole = "admin" | "user";
export type ProjectRole = "owner" | "member";

export interface AdminUser {
  id: string;
  email: string;
  username: string;
  role: PlatformRole;
  is_active: boolean;
  created_at: string;
  updated_at?: string | null;
}

export interface AdminUserCreate {
  email: string;
  username: string;
  initial_password: string;
  role?: PlatformRole;
  is_active?: boolean;
  /** 创建用户同时要写入 project_members 的项目 identifier 列表(如 ["PR-0001"]) */
  project_identifiers?: string[];
}

export interface AdminUserUpdate {
  email?: string;
  username?: string;
  role?: PlatformRole;
  is_active?: boolean;
}

export interface ProjectMember {
  id: string;
  project_id: string;
  user_id: string;
  role: ProjectRole;
  invited_by?: string | null;
  created_at: string;
  updated_at?: string | null;
  user_email?: string | null;
  username?: string | null;
}

/** admin 视角:某用户在某项目的归属 */
export interface UserProjectMembership {
  project_identifier: string;
  project_name: string;
  role: ProjectRole;
}

// ============================================================ admin users

/** 列全部用户(admin 视角,平台全量) */
export async function listUsers(p = 1, pageSize = 200) {
  const resp = await apiClient.get<PaginatedResponse<AdminUser>>("/admin/users", {
    params: { p, page_size: pageSize },
  });
  return resp;
}

/** admin 创建用户 */
export function createUser(data: AdminUserCreate) {
  return apiClient.post<SuccessResponse<AdminUser>>("/admin/users", data);
}

/** admin 修改用户(不能改自己 role / 不能降最后一个 admin) */
export function updateUser(userId: string, data: AdminUserUpdate) {
  return apiClient.patch<SuccessResponse<AdminUser>>(`/admin/users/${userId}`, data);
}

/** admin 删除用户(不能删自己 / 不能删最后一个 admin) */
export function deleteUser(userId: string) {
  return apiClient.delete<MessageResponse>(`/admin/users/${userId}`);
}

/** admin 重置某用户密码 */
export function resetUserPassword(userId: string, newPassword: string) {
  return apiClient.post<MessageResponse>(`/admin/users/${userId}/reset-password`, {
    new_password: newPassword,
  });
}

/** admin:按 username 查用户在哪些项目(基座 JSON 账号和 testlab PG 账号共享 username) */
export async function listUserProjectMemberships(username: string) {
  const resp = await apiClient.get<SuccessResponse<UserProjectMembership[]>>(
    `/admin/users/by-username/${encodeURIComponent(username)}/project-memberships`,
  );
  return resp.data ?? [];
}

/** admin:按 username 全量覆盖用户的项目归属;返回覆盖后的最新归属 */
export async function replaceUserProjectMemberships(
  username: string,
  projectIdentifiers: string[],
) {
  const resp = await apiClient.put<SuccessResponse<UserProjectMembership[]>>(
    `/admin/users/by-username/${encodeURIComponent(username)}/project-memberships`,
    { project_identifiers: projectIdentifiers },
  );
  return resp.data ?? [];
}

// ============================================================ project members

/** 列项目成员(can_view 可访问;projectIdentifier 如 "PR-0001") */
export async function listProjectMembers(projectIdentifier: string) {
  const resp = await apiClient.get<SuccessResponse<ProjectMember[]>>(
    `/projects/${projectIdentifier}/members`
  );
  return resp.data ?? [];
}

/** 添加成员(owner 或 admin) */
export async function addProjectMember(
  projectIdentifier: string,
  userId: string,
  role: ProjectRole = "member"
) {
  const resp = await apiClient.post<SuccessResponse<ProjectMember>>(
    `/projects/${projectIdentifier}/members`,
    { user_id: userId, role }
  );
  return resp.data;
}

/** 移除成员(不能移除 owner / 不能移除最后一个成员) */
export function removeProjectMember(projectIdentifier: string, userId: string) {
  return apiClient.delete<MessageResponse>(
    `/projects/${projectIdentifier}/members/${userId}`
  );
}

/** 修改成员角色(不能改成 owner / 不能改 owner) */
export async function updateProjectMemberRole(
  projectIdentifier: string,
  userId: string,
  role: ProjectRole
) {
  const resp = await apiClient.patch<SuccessResponse<ProjectMember>>(
    `/projects/${projectIdentifier}/members/${userId}`,
    { role }
  );
  return resp.data;
}
