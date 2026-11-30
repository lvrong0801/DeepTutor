// 技能库 API 客户端（融合版）
//
// 原版走测试平台 :8002 的独立 skill-store；融合后直接对接 DeepTutor 原生技能服务
// （/api/testlab/skill-store 是基座 testlab 路由上的适配层，落到 /api/skills 同一
// 份数据）。技能与基座聊天里的技能库完全同源，无需绑定 Agent。
//
// 注意：本文件在 legacy 目录下是手工适配层，不是 automatic_ui 的原样搬运；
// 其余 legacy 文件同此例外。

import { apiFetch, apiUrl, asJsonOrThrow } from "@/lib/api";

export interface SkillItem {
  slug: string;
  name: string;
  description?: string | null;
  license?: string | null;
  /** 基座原生来源：user（自建）/ builtin（内置）/ admin（管理员分配）; testlab=测试平台方法论 */
  source_type: "builtin" | "store-git" | "store-upload" | "user" | "admin" | "testlab" | string;
  source_url?: string | null;
  source_ref?: string | null;
  group?: string | null;
  group_agent?: string | null;
  /** 勾选=enabled; testlab 技能恒为 [group_agent] 或 [] */
  agents: string[];
  removable: boolean;
  created_at?: string | null;
  tags?: string[];
  /** 仅 testlab 技能:SKILL.md 是否已存在磁盘 */
  present?: boolean;
  /** 仅 testlab 技能:开关状态(默认 true) */
  enabled?: boolean;
  /** 仅 testlab 技能:SKILL.md 绝对路径 */
  path?: string;
}

export interface SkillAgentTarget {
  name: string;
  label: string;
  skills_dir: string;
}

async function getJson<T>(path: string): Promise<T> {
  const response = await apiFetch(apiUrl(path), { cache: "no-store" });
  return (await asJsonOrThrow(response)) as T;
}

async function sendJson<T>(path: string, method: string, body?: unknown): Promise<T> {
  const response = await apiFetch(apiUrl(path), {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return (await asJsonOrThrow(response)) as T;
}

export async function listSkills(): Promise<{ items: SkillItem[]; total: number }> {
  return getJson("/api/testlab/skill-store");
}

export async function listSkillAgents(): Promise<{ items: SkillAgentTarget[] }> {
  return getJson("/api/testlab/skill-store/agents");
}

export async function installSkillFromGit(
  url: string,
  subdir?: string
): Promise<{ installed: SkillItem[]; count: number; warnings?: string[] }> {
  return sendJson("/api/testlab/skill-store/install", "POST", {
    url,
    subdir: subdir || "",
  });
}

export interface SkillCandidate {
  in_repo_path: string;
  dir_name: string;
}

export interface ScanGitResult {
  url: string;
  subdir: string | null;
  candidates: SkillCandidate[];
}

export async function scanGitRepo(url: string, subdir?: string): Promise<ScanGitResult> {
  return sendJson("/api/testlab/skill-store/scan-git", "POST", {
    url,
    subdir: subdir || "",
  });
}

export interface InstallAgentResult {
  agent: string;
  status: string;
  target: string;
}

export interface InstallGitAgentResult {
  skill: string;
  agents: InstallAgentResult[];
  warnings: string[];
}

export async function installGitSkillToAgents(params: {
  url: string;
  subdir?: string;
  in_repo_path: string;
  skill_name?: string;
  agents: string[];
}): Promise<InstallGitAgentResult> {
  return sendJson("/api/testlab/skill-store/install-git-agent", "POST", {
    url: params.url,
    subdir: params.subdir || "",
    in_repo_path: params.in_repo_path,
    skill_name: params.skill_name || "",
    agents: params.agents,
  });
}

export async function installSkillFromZip(
  file: File
): Promise<{ installed: SkillItem[]; count: number; warnings?: string[] }> {
  const formData = new FormData();
  formData.append("file", file);
  const response = await apiFetch(apiUrl("/api/testlab/skill-store/upload"), {
    method: "POST",
    credentials: "include",
    body: formData,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || error.message || "安装失败");
  }
  return response.json();
}

export async function getSkillContent(slug: string): Promise<{ slug: string; content: string }> {
  return getJson(`/api/testlab/skill-store/${encodeURIComponent(slug)}/content`);
}

export async function setSkillBindings(
  slug: string,
  agents: string[]
): Promise<{ skill_ref: string; agents: string[]; warnings: string[] }> {
  return sendJson(`/api/testlab/skill-store/${encodeURIComponent(slug)}/bindings`, "PUT", { agents });
}

export interface SkillToggleResult {
  slug: string;
  agent: string;
  enabled: boolean;
}

export async function toggleSkill(
  slug: string,
  agent: string,
  enabled: boolean
): Promise<SkillToggleResult> {
  return sendJson(`/api/testlab/skill-store/${encodeURIComponent(slug)}/toggle`, "PUT", {
    agent,
    enabled,
  });
}

export async function uninstallSkill(slug: string): Promise<{ deleted: boolean }> {
  return sendJson(`/api/testlab/skill-store/${encodeURIComponent(slug)}`, "DELETE");
}
