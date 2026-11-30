import { apiFetch, apiUrl as baseApiUrl } from "@/lib/api";
import { invalidateClientCache, withClientCache } from "@/lib/client-cache";
import { asJsonOrThrow as asJson } from "@/lib/api";
import {
  getSkillContent,
  installGitSkillToAgents,
  listSkillAgents as listSkillStoreAgents,
  listSkills as listSkillStoreItems,
  scanGitRepo,
  toggleSkill,
  type SkillAgentTarget,
  type SkillItem,
} from "@/features/testlab/legacy/lib/api/skill-store";

function skillWorkspace(): string {
  return typeof window === "undefined" ? "" : new URLSearchParams(window.location.search).get("skill_workspace") ?? "";
}

function apiUrl(path: string): string {
  const url = baseApiUrl(path);
  const scope = skillWorkspace();
  return scope ? `${url}${url.includes("?") ? "&" : "?"}skill_workspace=${encodeURIComponent(scope)}` : url;
}

const SKILLS_CACHE_PREFIX = "skills:";
const SKILL_TAGS_CACHE_KEY = `${SKILLS_CACHE_PREFIX}tags`;

export type SkillSource = "user" | "builtin" | "admin";

export interface SkillInfo {
  name: string;
  description: string;
  tags: string[];
  source?: SkillSource;
  read_only?: boolean;
}

export interface SkillDetail extends SkillInfo {
  content: string;
}

export interface CreateSkillPayload {
  name: string;
  description: string;
  content: string;
  tags?: string[];
}

export interface UpdateSkillPayload {
  description?: string;
  content?: string;
  rename_to?: string;
  tags?: string[];
}

function normalizeSource(raw: unknown): SkillSource {
  return raw === "builtin" || raw === "admin" ? raw : "user";
}

function normalizeTags(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    const tag = String(item ?? "")
      .trim()
      .toLowerCase();
    if (!tag || seen.has(tag)) continue;
    seen.add(tag);
    out.push(tag);
  }
  return out;
}

export async function listSkills(options?: {
  force?: boolean;
}): Promise<SkillInfo[]> {
  return withClientCache<SkillInfo[]>(
    `${SKILLS_CACHE_PREFIX}list:${skillWorkspace()}`,
    async () => {
      const response = await apiFetch(apiUrl("/api/skills/list"), {
        cache: "no-store",
      });
      const data = await asJson(response);
      const items = Array.isArray(data?.skills) ? data.skills : [];
      return items.map(
        (item: {
          name?: unknown;
          description?: unknown;
          tags?: unknown;
          source?: unknown;
          read_only?: unknown;
        }) => ({
          name: String(item?.name ?? ""),
          description: String(item?.description ?? ""),
          tags: normalizeTags(item?.tags),
          source: normalizeSource(item?.source),
          read_only: Boolean(item?.read_only),
        }),
      );
    },
    { force: options?.force },
  );
}

// ── testlab 方法论技能 ────────────────────────────────────────────
// 个性化页同时显示"测试平台哪些 agent 在用哪些方法论 SKILL.md",
// 数据由后端在 /list 响应里附加(不参与用户/工作区隔离)。

export interface TestlabSkill {
  slug: string;               // "<group>/<name>"
  name: string;
  description?: string | null;
  source_type: "testlab" | "testlab-git";
  source_url?: string | null;
  group: string;
  group_agent: string;
  agents: string[];
  tags: string[];
  present: boolean;
  enabled: boolean;
  path?: string;
}

export interface TestlabAgent {
  name: string;      // testcase_generator_agent / api_agent / ...
  label: string;     // 测试用例 / API 测试 / ...
  group: string;     // testcase / api / ...
}

export interface ListSkillsWithTestlabResponse {
  skills: SkillInfo[];
  testlab_skills: TestlabSkill[];
  testlab_agents: TestlabAgent[];
  testlab_warnings: string[];
}

function normalizeTestlabSkill(item: SkillItem): TestlabSkill {
  return {
    slug: String(item.slug ?? ""),
    name: String(item.name ?? ""),
    description: item.description ?? null,
    source_type: item.source_type === "testlab-git" ? "testlab-git" : "testlab",
    source_url: item.source_url ?? null,
    group: String(item.group ?? ""),
    group_agent: String(item.group_agent ?? ""),
    agents: Array.isArray(item.agents) ? item.agents.map(String) : [],
    tags: normalizeTags(item.tags),
    present: item.present !== false,
    enabled: item.enabled !== false,
    path: item.path,
  };
}

function normalizeTestlabAgent(agent: SkillAgentTarget): TestlabAgent {
  const pathParts = agent.skills_dir.replace(/\\/g, "/").split("/").filter(Boolean);
  return {
    name: String(agent.name ?? ""),
    label: String(agent.label || agent.name || ""),
    group: pathParts[pathParts.length - 1] ?? "",
  };
}

function testlabLoadWarning(resource: string, error: unknown): string {
  const detail = error instanceof Error ? error.message : String(error);
  return `${resource} unavailable: ${detail}`;
}

export async function listSkillsFull(options?: {
  force?: boolean;
}): Promise<ListSkillsWithTestlabResponse> {
  const testlabWarnings: string[] = [];
  const [response, skillStore, agents] = await Promise.all([
    apiFetch(apiUrl("/api/skills/list"), { cache: "no-store" }),
    listSkillStoreItems().catch((error: unknown) => {
      testlabWarnings.push(testlabLoadWarning("Testlab skills", error));
      return null;
    }),
    listSkillStoreAgents().catch((error: unknown) => {
      testlabWarnings.push(testlabLoadWarning("Testlab agents", error));
      return null;
    }),
  ]);
  const data = await asJson(response);
  const items = Array.isArray(data?.skills) ? data.skills : [];
  if (testlabWarnings.length > 0) {
    console.warn("Some Testlab skill metadata could not be loaded", testlabWarnings);
  }
  return {
    skills: items.map(
      (item: {
        name?: unknown;
        description?: unknown;
        tags?: unknown;
        source?: unknown;
        read_only?: unknown;
      }) => ({
        name: String(item?.name ?? ""),
        description: String(item?.description ?? ""),
        tags: normalizeTags(item?.tags),
        source: normalizeSource(item?.source),
        read_only: Boolean(item?.read_only),
      }),
    ),
    testlab_skills: (skillStore?.items ?? [])
      .filter((item) => item.source_type === "testlab" || item.source_type === "testlab-git")
      .map(normalizeTestlabSkill),
    testlab_agents: (agents?.items ?? []).map(normalizeTestlabAgent),
    testlab_warnings: testlabWarnings,
  };
}

export async function toggleTestlabSkill(
  slug: string,
  agent: string,
  enabled: boolean,
): Promise<{ slug: string; agent: string; enabled: boolean }> {
  return toggleSkill(slug, agent, enabled);
}

export async function getTestlabSkillContent(
  slug: string,
): Promise<{ slug: string; content: string }> {
  return getSkillContent(slug);
}

export interface TestlabSkillCandidate {
  in_repo_path: string;
  dir_name: string;
}

export interface TestlabScanGitResult {
  url: string;
  subdir: string | null;
  candidates: TestlabSkillCandidate[];
}

export async function scanTestlabGit(
  url: string,
  subdir?: string,
): Promise<TestlabScanGitResult> {
  return scanGitRepo(url, subdir);
}

export interface TestlabInstallResult {
  skill: string;
  agents: { agent: string; status: string; target: string }[];
  warnings: string[];
}

export async function installTestlabFromGit(params: {
  url: string;
  subdir?: string;
  in_repo_path: string;
  skill_name?: string;
  agents: string[];
}): Promise<TestlabInstallResult> {
  return installGitSkillToAgents(params);
}

// ── Testlab skill evolution (administrator review) ─────────────────────

export interface SkillEvolutionAgent {
  agent: string;
  label: string;
  enabled: boolean;
  revision: number;
  pending_count: number;
}

export interface SkillEvolutionLearning {
  agent: string;
  enabled: boolean;
  revision: number;
}

export interface SkillEvolutionCandidateSummary {
  id: string;
  agent: string;
  skill_key: string;
  revision_no: number;
  operation: "new" | "update";
  bundle_sha256: string;
  status: string;
  source_execution_ids: string[];
  reason: string;
  diff: string;
  evaluation_summary: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

export interface SkillEvolutionFile {
  path: string;
  size: number;
  sha256: string;
}

export interface SkillEvolutionCandidateDetail extends SkillEvolutionCandidateSummary {
  content: string;
  files: SkillEvolutionFile[];
  deployment_revision: number;
}

export type SkillEvolutionAdoptResult = SkillEvolutionCandidateSummary & {
  deployment_revision: number;
};

export type SkillEvolutionFrozenCase = Record<string, unknown>;

export interface SkillEvolutionJob {
  id: string;
  kind: string;
  agent: string;
  status: string;
  result: unknown;
  error: string | null;
}

export interface SkillEvolutionRevertResult {
  agent: string;
  skill_key: string;
  target_revision_id: string | null;
  revision: SkillEvolutionCandidateSummary | null;
  deployment_revision: number;
  file_count: number;
}

const SKILL_EVOLUTION_PATH = "/api/testlab/skill-evolution";

function evolutionPath(agent: string, suffix: string): string {
  return `${SKILL_EVOLUTION_PATH}/agents/${encodeURIComponent(agent)}${suffix}`;
}

async function getEvolutionJson<T>(path: string): Promise<T> {
  const response = await apiFetch(apiUrl(path), { cache: "no-store" });
  return (await asJson(response)) as T;
}

async function sendEvolutionJson<T>(
  path: string,
  method: "POST" | "PUT",
  body: unknown,
): Promise<T> {
  const response = await apiFetch(apiUrl(path), {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return (await asJson(response)) as T;
}

export async function listSkillEvolutionAgents(): Promise<{
  items: SkillEvolutionAgent[];
}> {
  return getEvolutionJson(`${SKILL_EVOLUTION_PATH}/agents`);
}

export async function setSkillEvolutionLearning(
  agent: string,
  enabled: boolean,
  expectedRevision: number,
): Promise<SkillEvolutionLearning> {
  return sendEvolutionJson(evolutionPath(agent, "/learning"), "PUT", {
    enabled,
    expected_revision: expectedRevision,
  });
}

export async function listSkillEvolutionCandidates(
  agent: string,
): Promise<{ items: SkillEvolutionCandidateSummary[] }> {
  return getEvolutionJson(evolutionPath(agent, "/candidates"));
}

export async function getSkillEvolutionCandidate(
  agent: string,
  candidateId: string,
): Promise<SkillEvolutionCandidateDetail> {
  return getEvolutionJson(
    evolutionPath(agent, `/candidates/${encodeURIComponent(candidateId)}`),
  );
}

export async function evaluateSkillEvolutionCandidate(
  agent: string,
  candidateId: string,
  cases: SkillEvolutionFrozenCase[] | null = null,
): Promise<{ job_id: string; status: string }> {
  return sendEvolutionJson(
    evolutionPath(agent, `/candidates/${encodeURIComponent(candidateId)}/evaluate`),
    "POST",
    { cases },
  );
}

export async function adoptSkillEvolutionCandidate(
  agent: string,
  candidateId: string,
  expectedDeploymentRevision: number,
  reason?: string,
): Promise<SkillEvolutionAdoptResult> {
  return sendEvolutionJson(
    evolutionPath(agent, `/candidates/${encodeURIComponent(candidateId)}/adopt`),
    "POST",
    { expected_deployment_revision: expectedDeploymentRevision, reason: reason || "" },
  );
}

export async function rejectSkillEvolutionCandidate(
  agent: string,
  candidateId: string,
  expectedDeploymentRevision: number,
  reason?: string,
): Promise<SkillEvolutionCandidateSummary> {
  return sendEvolutionJson(
    evolutionPath(agent, `/candidates/${encodeURIComponent(candidateId)}/reject`),
    "POST",
    { expected_deployment_revision: expectedDeploymentRevision, reason: reason || "" },
  );
}

export async function revertSkillEvolution(
  agent: string,
  params: {
    skillKey: string;
    targetRevisionId: string;
    expectedDeploymentRevision: number;
    reason?: string;
  },
): Promise<SkillEvolutionRevertResult> {
  return sendEvolutionJson(evolutionPath(agent, "/revert"), "POST", {
    skill_key: params.skillKey,
    target_revision_id: params.targetRevisionId,
    expected_deployment_revision: params.expectedDeploymentRevision,
    reason: params.reason || "",
  });
}

export async function getSkillEvolutionJob(jobId: string): Promise<SkillEvolutionJob> {
  return getEvolutionJson(`${SKILL_EVOLUTION_PATH}/jobs/${encodeURIComponent(jobId)}`);
}

export async function getSkill(name: string): Promise<SkillDetail> {
  const response = await apiFetch(
    apiUrl(`/api/skills/${encodeURIComponent(name)}`),
    {
      cache: "no-store",
    },
  );
  const data = await asJson(response);
  return {
    name: String(data?.name ?? name),
    description: String(data?.description ?? ""),
    content: String(data?.content ?? ""),
    tags: normalizeTags(data?.tags),
    source: normalizeSource(data?.source),
    read_only: Boolean(data?.read_only),
  };
}

export interface InstalledSkill {
  name: string;
  version: string;
  verdict: { status: string; detail: string };
}

/**
 * Import a hub skill (e.g. from EduHub) into the caller's own skill layer.
 * `ref` is a `<hub>:<slug>[@version]` reference — the EduHub import flow always
 * builds an `eduhub:` ref. Surfaces the hub's security verdict so callers can
 * warn on `unknown`/`suspicious` packages.
 */
export async function installSkillFromHub(
  ref: string,
  options?: { name?: string; force?: boolean; allowUnverified?: boolean },
): Promise<InstalledSkill> {
  const response = await apiFetch(apiUrl("/api/skills/install"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ref,
      name: options?.name,
      force: options?.force ?? false,
      allow_unverified: options?.allowUnverified ?? false,
    }),
  });
  const data = await asJson(response);
  invalidateSkillsCache();
  return {
    name: String(data?.skill?.name ?? ""),
    version: String(data?.version ?? ""),
    verdict: {
      status: String(data?.verdict?.status ?? "unknown"),
      detail: String(data?.verdict?.detail ?? ""),
    },
  };
}

// ── EduHub / hub browsing ───────────────────────────────────────────────
// Powers the in-app "Import from EduHub" browser. The backend proxies the
// hub's public catalog (no login, no iframe), so the panel can render hub
// skills in DeepTutor's own UI and download them with one click.

export interface HubSkillListing {
  slug: string;
  name: string;
  summary: string;
  version: string;
  downloads: number;
  stars: number;
  owner: string;
  ownerUrl: string;
}

export interface HubCatalog {
  hub: string;
  /** The hub's website origin (for a "view on EduHub" link out). */
  webUrl: string;
  skills: HubSkillListing[];
}

export interface HubSkillDetail extends HubSkillListing {
  content: string;
  tags: string[];
  /** Direct link to this skill's page on the hub site. */
  webUrl: string;
}

function normalizeHubListing(item: Record<string, unknown>): HubSkillListing {
  return {
    slug: String(item?.slug ?? ""),
    name: String(item?.name ?? item?.slug ?? ""),
    summary: String(item?.summary ?? ""),
    version: String(item?.version ?? ""),
    downloads: Number(item?.downloads ?? 0),
    stars: Number(item?.stars ?? 0),
    owner: String(item?.owner ?? ""),
    ownerUrl: String(item?.owner_url ?? ""),
  };
}

/** List skills available on a hub (default EduHub). `query` filters server-side. */
export async function fetchHubCatalog(options?: {
  hub?: string;
  query?: string;
  limit?: number;
}): Promise<HubCatalog> {
  const params = new URLSearchParams();
  if (options?.hub) params.set("hub", options.hub);
  if (options?.query) params.set("q", options.query);
  if (options?.limit) params.set("limit", String(options.limit));
  const qs = params.toString();
  const response = await apiFetch(
    apiUrl(`/api/skills/hub/catalog${qs ? `?${qs}` : ""}`),
    { cache: "no-store" },
  );
  const data = await asJson(response);
  const skills = Array.isArray(data?.skills) ? data.skills : [];
  return {
    hub: String(data?.hub ?? "eduhub"),
    webUrl: String(data?.web_url ?? ""),
    skills: skills.map((item: Record<string, unknown>) =>
      normalizeHubListing(item),
    ),
  };
}

/** Full metadata + rendered SKILL.md body for one hub skill. */
export async function fetchHubSkillDetail(
  slug: string,
  options?: { hub?: string },
): Promise<HubSkillDetail> {
  const params = new URLSearchParams({ slug });
  if (options?.hub) params.set("hub", options.hub);
  const response = await apiFetch(
    apiUrl(`/api/skills/hub/detail?${params.toString()}`),
    { cache: "no-store" },
  );
  const data = await asJson(response);
  return {
    ...normalizeHubListing(data),
    content: String(data?.content ?? ""),
    tags: normalizeTags(data?.tags),
    webUrl: String(data?.web_url ?? ""),
  };
}

export async function createSkill(
  payload: CreateSkillPayload,
): Promise<SkillInfo> {
  const response = await apiFetch(apiUrl("/api/skills/create"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: payload.name,
      description: payload.description,
      content: payload.content,
      tags: payload.tags ?? [],
    }),
  });
  const data = await asJson(response);
  invalidateSkillsCache();
  return {
    name: String(data?.name ?? payload.name),
    description: String(data?.description ?? payload.description ?? ""),
    tags: normalizeTags(data?.tags ?? payload.tags),
  };
}

export async function updateSkill(
  name: string,
  payload: UpdateSkillPayload,
): Promise<SkillInfo> {
  const response = await apiFetch(
    apiUrl(`/api/skills/${encodeURIComponent(name)}`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const data = await asJson(response);
  invalidateSkillsCache();
  return {
    name: String(data?.name ?? name),
    description: String(data?.description ?? ""),
    tags: normalizeTags(data?.tags),
  };
}

export async function deleteSkill(name: string): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/skills/${encodeURIComponent(name)}`),
    {
      method: "DELETE",
    },
  );
  await asJson(response);
  invalidateSkillsCache();
}

export async function listSkillTags(options?: {
  force?: boolean;
}): Promise<string[]> {
  return withClientCache<string[]>(
    SKILL_TAGS_CACHE_KEY,
    async () => {
      const response = await apiFetch(apiUrl("/api/skills/tags/list"), {
        cache: "no-store",
      });
      const data = await asJson(response);
      return normalizeTags(data?.tags);
    },
    { force: options?.force },
  );
}

export async function createSkillTag(name: string): Promise<string> {
  const response = await apiFetch(apiUrl("/api/skills/tags/create"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  const data = await asJson(response);
  invalidateSkillsCache();
  return String(data?.name ?? name);
}

export async function renameSkillTag(
  oldName: string,
  newName: string,
): Promise<string> {
  const response = await apiFetch(
    apiUrl(`/api/skills/tags/${encodeURIComponent(oldName)}`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rename_to: newName }),
    },
  );
  const data = await asJson(response);
  invalidateSkillsCache();
  return String(data?.name ?? newName);
}

export async function deleteSkillTag(name: string): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/skills/tags/${encodeURIComponent(name)}`),
    {
      method: "DELETE",
    },
  );
  await asJson(response);
  invalidateSkillsCache();
}

export function invalidateSkillsCache() {
  invalidateClientCache(SKILLS_CACHE_PREFIX);
}
