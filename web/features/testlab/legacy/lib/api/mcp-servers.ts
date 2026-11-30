// MCP 服务库 API 客户端（融合版）
//
// 原版走测试平台 :8002 的独立 mcp-servers 存储；融合后直接对接 DeepTutor 原生
// MCP 注册表（/api/settings/mcp，同一份配置驱动基座聊天的全部 MCP 工具）。
// 协议差异在此映射：legacy 的 streamable_http ↔ 基座 streamableHttp；
// 工具超时字段、连接状态（基座由管理器统一托管，无手动 start/stop 进程）。
//
// 注意：本文件在 legacy 目录下是手工适配层，不是 automatic_ui 的原样搬运。

import { apiFetch, apiUrl, asJsonOrThrow } from "@/lib/api";

export type MCPTransport = "stdio" | "sse" | "streamable_http";

type NativeTransport = "stdio" | "sse" | "streamableHttp";

interface NativeConfig {
  type: NativeTransport | null;
  command: string;
  args: string[];
  env: Record<string, string>;
  cwd: string;
  url: string;
  headers: Record<string, string>;
  tool_timeout: number;
  enabled_tools: string[];
  disabled_tools: string[];
  enabled: boolean;
  auth?: "" | "oauth";
  catalog_entry?: string;
  [key: string]: unknown;
}

interface NativeStatusRow {
  name: string;
  transport: string;
  status: "connecting" | "connected" | "error" | "needs_auth" | "disabled";
  error: string;
  tools: { name: string; description: string }[];
}

interface NativeSettings {
  servers: Record<string, NativeConfig>;
  status: NativeStatusRow[];
}

export interface MCPServerItem {
  id: string;
  slug: string;
  name: string;
  description?: string | null;
  transport: MCPTransport;
  command?: string | null;
  args: string[];
  env: Record<string, string>;
  url?: string | null;
  headers: Record<string, string>;
  enabled: boolean;
  tool_timeout_seconds?: number | null;
  process_alive?: boolean | null;
  agents: string[];
  last_test_ok?: boolean | null;
  last_test_tools?: number | null;
  last_test_error?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface MCPServerPayload {
  slug?: string;
  name?: string;
  description?: string | null;
  transport?: MCPTransport;
  command?: string | null;
  args?: string[];
  env?: Record<string, string>;
  url?: string | null;
  headers?: Record<string, string>;
  enabled?: boolean;
  tool_timeout_seconds?: number | null;
}

async function getSettings(): Promise<NativeSettings> {
  const response = await apiFetch(apiUrl("/api/settings/mcp"), { cache: "no-store" });
  return (await asJsonOrThrow(response)) as NativeSettings;
}

async function sendSettings(path: string, method: string, body: unknown): Promise<NativeSettings> {
  const response = await apiFetch(apiUrl(path), {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return (await asJsonOrThrow(response)) as NativeSettings;
}

function toTransport(native: NativeTransport | null | undefined): MCPTransport {
  if (native === "streamableHttp") return "streamable_http";
  return native ?? "stdio";
}

function toItem(name: string, cfg: NativeConfig, rows: NativeStatusRow[]): MCPServerItem {
  const row = rows.find((item) => item.name === name);
  return {
    id: name,
    slug: name,
    name,
    description: null,
    transport: toTransport(cfg.type),
    command: cfg.command || null,
    args: cfg.args ?? [],
    env: cfg.env ?? {},
    url: cfg.url || null,
    headers: cfg.headers ?? {},
    enabled: cfg.enabled ?? true,
    tool_timeout_seconds: cfg.tool_timeout ?? 30,
    process_alive: row ? row.status === "connected" : null,
    agents: [],
    last_test_ok: row ? row.status === "connected" || row.status === "needs_auth" : null,
    last_test_tools: row?.tools?.length ?? null,
    last_test_error: row?.status === "error" ? row.error || null : null,
  };
}

function toNativePayload(data: MCPServerPayload): Partial<NativeConfig> {
  const payload: Partial<NativeConfig> = {};
  if (data.transport !== undefined) {
    payload.type =
      data.transport === "streamable_http"
        ? "streamableHttp"
        : (data.transport as NativeTransport);
  }
  if (data.command !== undefined) payload.command = data.command || "";
  if (data.args !== undefined) payload.args = data.args;
  if (data.env !== undefined) payload.env = data.env;
  if (data.url !== undefined) payload.url = data.url || "";
  if (data.headers !== undefined) payload.headers = data.headers;
  if (data.enabled !== undefined) payload.enabled = data.enabled;
  if (data.tool_timeout_seconds !== undefined) {
    payload.tool_timeout = Math.max(1, Math.min(600, data.tool_timeout_seconds || 30));
  }
  return payload;
}

export async function listMCPServers(): Promise<{ items: MCPServerItem[]; total: number }> {
  const settings = await getSettings();
  const items = Object.entries(settings.servers).map(([name, cfg]) =>
    toItem(name, cfg, settings.status ?? [])
  );
  return { items, total: items.length };
}

export async function createMCPServer(
  data: Required<Pick<MCPServerPayload, "slug" | "name" | "transport">> & MCPServerPayload
): Promise<MCPServerItem> {
  const name = data.slug;
  const settings = await sendSettings(
    `/api/settings/mcp/servers/${encodeURIComponent(name)}`,
    "PUT",
    toNativePayload(data)
  );
  const cfg = settings.servers[name];
  return cfg
    ? toItem(name, cfg, settings.status ?? [])
    : toItem(name, { ...toNativePayload(data) } as NativeConfig, []);
}

export async function updateMCPServer(id: string, data: MCPServerPayload): Promise<MCPServerItem> {
  // 合并到现有配置再整体保存，避免丢掉表单没有建模的字段
  // （enabled_tools / disabled_tools / auth / catalog_entry 等）。
  const current = await getSettings();
  const existing = current.servers[id];
  const settings = await sendSettings(
    `/api/settings/mcp/servers/${encodeURIComponent(id)}`,
    "PUT",
    { ...(existing ?? {}), ...toNativePayload(data) }
  );
  const cfg = settings.servers[id];
  return toItem(id, cfg ?? (existing ?? ({} as NativeConfig)), settings.status ?? []);
}

export async function deleteMCPServer(id: string): Promise<{ deleted: boolean }> {
  const response = await apiFetch(apiUrl(`/api/settings/mcp/servers/${encodeURIComponent(id)}`), {
    method: "DELETE",
  });
  await asJsonOrThrow(response);
  return { deleted: true };
}

async function probe(id: string): Promise<{ ok: boolean; tools_count: number | null; error: string | null }> {
  const settings = await getSettings();
  const cfg = settings.servers[id];
  if (!cfg) throw new Error(`MCP 服务不存在：${id}`);
  const response = await apiFetch(apiUrl("/api/settings/mcp/test"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cfg),
  });
  const result = (await asJsonOrThrow(response)) as {
    ok: boolean;
    tools?: { name: string }[];
    error?: string;
  };
  return {
    ok: Boolean(result.ok),
    tools_count: result.tools?.length ?? null,
    error: result.error || null,
  };
}

export async function testMCPServer(
  id: string,
  timeout = 30
): Promise<{ ok: boolean; tools_count?: number | null; error?: string | null }> {
  void timeout; // 基座探测自带超时策略
  return probe(id);
}

export interface MCPProcessResult {
  ok: boolean;
  alive: boolean;
  pid?: number | null;
  message?: string | null;
}

export async function startMCPServer(id: string): Promise<MCPProcessResult> {
  // 基座没有独立进程：管理器在会话期自动托管连接，这里用一次探测
  // 确认可达性，同时预热连接。
  const result = await probe(id);
  return {
    ok: result.ok,
    alive: result.ok,
    pid: null,
    message: result.ok
      ? `连接正常，可用工具 ${result.tools_count ?? 0} 个`
      : result.error || "连接失败",
  };
}

export async function stopMCPServer(id: string): Promise<MCPProcessResult> {
  void id;
  return {
    ok: true,
    alive: true,
    pid: null,
    message: "DeepTutor 由 MCP 管理器统一托管连接，无需手动停止",
  };
}

export async function setMCPServerBindings(
  id: string,
  agents: string[]
): Promise<{ server_id: string; agents: string[] }> {
  // 融合后 MCP 工具按账号全局生效，绑定仅作兼容回显
  return { server_id: id, agents };
}
