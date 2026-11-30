import { apiFetch, apiUrl } from "@/lib/api";

/** Mirrors `deeptutor/api/routers/space_cli_apps.py`. */
export const CLI_APPS_BASE_PATH = "/api/space/cli-apps";

/** Where the code comes from — the only honest input to "should I install this?". */
export type CliAppTrust = "first-party" | "third-party";

export type CliAppRuntime = "python" | "node" | "none";

/** One installed app, as the calling account sees it. */
export interface CliApp {
  id: string;
  display_name: string;
  description: string;
  category: string;
  /** The name the chat agent calls it by, e.g. `cli_blender`. */
  tool_name: string;
  entry_point: string;
  runtime: CliAppRuntime;
  installed_at: string;
  version: string;
  /** Commit or ref this install is fixed to; `""` when it floats. */
  pin: string;
  trust: CliAppTrust;
  /** Whether an administrator granted this account access to it. */
  granted: boolean;
  /** Whether it is switched on for this account. False whenever not granted. */
  enabled: boolean;
  /** False once the snapshot no longer lists it: removable, not offerable. */
  in_catalog: boolean;
  /**
   * Testlab agents this app is routed to. Empty when no agent has been
   * assigned — assignment is opt-in, never default-on, and the chat agent is
   * only offered apps with no routing concern at all (this field is for the
   * admin's routing UI).
   */
  agents: string[];
}

/** Why the list may be unusable even when it is not empty. */
export interface CliAppAccess {
  /** True for an administrator: every installed app is available. */
  unrestricted: boolean;
  /** True when the account's grant denies code execution outright. */
  exec_denied: boolean;
}

export interface CliAppState {
  apps: CliApp[];
  access: CliAppAccess;
  /** The reviewed CLI-Anything commit first-party installs are pinned to. */
  catalog_pin: string;
  /** Install output, present only on the response to an install. */
  log?: string;
}

export interface CliCatalogEntry {
  id: string;
  display_name: string;
  description: string;
  category: string;
  origin: string;
  trust: CliAppTrust;
  requires: string;
  homepage: string;
  source_url: string;
  entry_point: string;
  runtime: CliAppRuntime;
  install_kind: string;
  /** The requirement or package that would be installed, including any pin. */
  install_target: string;
  installable: boolean;
  /** Whether the install resolves to one fixed revision. */
  pinned: boolean;
  /** Present only when `installable` is false, and written for a person. */
  unsupported_reason: string;
  install_notes: string;
  installed: boolean;
}

export interface CliCatalogPage {
  entries: CliCatalogEntry[];
  /** Empty once the last page has been served. */
  next_cursor: string;
  total: number;
  categories: Record<string, number>;
  catalog_pin: string;
}

/**
 * A refused request, carrying the backend's reason and — for a failed install —
 * its output. The log is the only actionable thing about a failed install, so it
 * rides on the error rather than being left on the server.
 */
export class CliAppError extends Error {
  readonly code: string;
  readonly log: string;

  constructor(message: string, code = "", log = "") {
    super(message);
    this.name = "CliAppError";
    this.code = code;
    this.log = log;
  }
}

async function asJson(response: Response) {
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let code = "";
    let log = "";
    try {
      const body = await response.json();
      const detail = (body as { detail?: unknown } | null)?.detail;
      if (detail && typeof detail === "object") {
        const shaped = detail as {
          code?: unknown;
          message?: unknown;
          log?: unknown;
        };
        code = String(shaped.code ?? "");
        log = String(shaped.log ?? "");
        if (shaped.message) message = String(shaped.message);
      } else if (detail) {
        message = String(detail);
      }
    } catch {
      /* keep the status line */
    }
    throw new CliAppError(message, code, log);
  }
  return response.json();
}

function str(value: unknown, fallback = ""): string {
  return value === undefined || value === null ? fallback : String(value);
}

function normalizeApp(raw: unknown): CliApp {
  const item = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(item.id),
    display_name: str(item.display_name),
    description: str(item.description),
    category: str(item.category),
    tool_name: str(item.tool_name),
    entry_point: str(item.entry_point),
    runtime: (str(item.runtime, "python") as CliAppRuntime) ?? "python",
    installed_at: str(item.installed_at),
    version: str(item.version),
    pin: str(item.pin),
    trust: (str(item.trust, "third-party") as CliAppTrust) ?? "third-party",
    granted: Boolean(item.granted),
    enabled: Boolean(item.enabled),
    // Absent field reads as "still catalogued": treating it as withdrawn would
    // hide a working app behind a warning.
    in_catalog: item.in_catalog === undefined ? true : Boolean(item.in_catalog),
    agents: Array.isArray(item.agents) ? item.agents.map((a) => String(a)) : [],
  };
}

function normalizeState(raw: unknown): CliAppState {
  const data = (raw ?? {}) as Record<string, unknown>;
  const access = (data.access ?? {}) as Record<string, unknown>;
  return {
    apps: Array.isArray(data.apps) ? data.apps.map(normalizeApp) : [],
    access: {
      unrestricted: Boolean(access.unrestricted),
      exec_denied: Boolean(access.exec_denied),
    },
    catalog_pin: str(data.catalog_pin),
    ...(data.log === undefined ? {} : { log: str(data.log) }),
  };
}

function normalizeEntry(raw: unknown): CliCatalogEntry {
  const item = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(item.id),
    display_name: str(item.display_name),
    description: str(item.description),
    category: str(item.category),
    origin: str(item.origin),
    trust: (str(item.trust, "third-party") as CliAppTrust) ?? "third-party",
    requires: str(item.requires),
    homepage: str(item.homepage),
    source_url: str(item.source_url),
    entry_point: str(item.entry_point),
    runtime: (str(item.runtime, "python") as CliAppRuntime) ?? "python",
    install_kind: str(item.install_kind),
    install_target: str(item.install_target),
    installable: Boolean(item.installable),
    pinned: Boolean(item.pinned),
    unsupported_reason: str(item.unsupported_reason),
    install_notes: str(item.install_notes),
    installed: Boolean(item.installed),
  };
}

export async function getCliApps(): Promise<CliAppState> {
  const response = await apiFetch(apiUrl(`${CLI_APPS_BASE_PATH}/apps`), {
    cache: "no-store",
  });
  return normalizeState(await asJson(response));
}

export async function setCliAppEnabled(
  appId: string,
  enabled: boolean,
): Promise<CliAppState> {
  const response = await apiFetch(
    apiUrl(`${CLI_APPS_BASE_PATH}/apps/${encodeURIComponent(appId)}/enabled`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    },
  );
  return normalizeState(await asJson(response));
}

export async function getCliCatalog(
  query: {
    q?: string;
    category?: string;
    installableOnly?: boolean;
    cursor?: string;
    limit?: number;
  } = {},
): Promise<CliCatalogPage> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.category) params.set("category", query.category);
  if (query.installableOnly === false) params.set("installable_only", "false");
  if (query.cursor) params.set("cursor", query.cursor);
  if (query.limit) params.set("limit", String(query.limit));
  const search = params.toString();
  const response = await apiFetch(
    apiUrl(`${CLI_APPS_BASE_PATH}/catalog${search ? `?${search}` : ""}`),
    { cache: "no-store" },
  );
  const data = await asJson(response);
  const counts = (data?.categories ?? {}) as Record<string, unknown>;
  return {
    entries: Array.isArray(data?.entries)
      ? data.entries.map(normalizeEntry)
      : [],
    next_cursor: str(data?.next_cursor),
    total: typeof data?.total === "number" ? data.total : 0,
    categories: Object.fromEntries(
      Object.entries(counts).map(([category, count]) => [
        category,
        typeof count === "number" ? count : 0,
      ]),
    ),
    catalog_pin: str(data?.catalog_pin),
  };
}

/** Administrator only; a non-admin caller gets a 403 from the route itself. */
export async function installCliApp(appId: string): Promise<CliAppState> {
  const response = await apiFetch(
    apiUrl(
      `${CLI_APPS_BASE_PATH}/catalog/${encodeURIComponent(appId)}/install`,
    ),
    { method: "POST" },
  );
  return normalizeState(await asJson(response));
}

/** Administrator only. */
export async function uninstallCliApp(appId: string): Promise<CliAppState> {
  const response = await apiFetch(
    apiUrl(`${CLI_APPS_BASE_PATH}/apps/${encodeURIComponent(appId)}`),
    { method: "DELETE" },
  );
  return normalizeState(await asJson(response));
}

// ── agent routing ─────────────────────────────────────────────────────────
//
// The admin-only routing surface for testlab agents. Routing is not a grant:
// install, account grant, per-user preference and `exec` still have to pass
// for a tool call to land. These calls only edit which agent's bridge may
// even see an installed app.

/** One option the routing picker offers. */
export interface CliAgentChoice {
  id: string;
  label: string;
}

export interface CliAgentAssignments {
  agents: CliAgentChoice[];
  /** Sparse map — an absent key means "no apps are routed to this agent". */
  assignments: Record<string, string[]>;
}

function normalizeAssignments(raw: unknown): CliAgentAssignments {
  const data = (raw ?? {}) as Record<string, unknown>;
  const agents = Array.isArray(data.agents) ? data.agents : [];
  const rawAssignments = (data.assignments ?? {}) as Record<string, unknown>;
  return {
    agents: agents.map((row) => {
      const item = (row ?? {}) as Record<string, unknown>;
      return { id: str(item.id), label: str(item.label) || str(item.id) };
    }),
    assignments: Object.fromEntries(
      Object.entries(rawAssignments).map(([agent, apps]) => [
        agent,
        Array.isArray(apps) ? apps.map((a) => String(a)) : [],
      ]),
    ),
  };
}

/** Administrator only. */
export async function getCliAgentAssignments(): Promise<CliAgentAssignments> {
  const response = await apiFetch(
    apiUrl(`${CLI_APPS_BASE_PATH}/agent-assignments`),
    { cache: "no-store" },
  );
  return normalizeAssignments(await asJson(response));
}

/**
 * Replace the agents one installed app is routed to. The list is a complete
 * replacement, not a delta. Administrator only.
 */
export async function setCliAppAgents(
  appId: string,
  agents: string[],
): Promise<{ app_id: string; agents: string[]; assignments: CliAgentAssignments }> {
  const response = await apiFetch(
    apiUrl(`${CLI_APPS_BASE_PATH}/apps/${encodeURIComponent(appId)}/agents`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agents }),
    },
  );
  const data = (await asJson(response)) as Record<string, unknown>;
  return {
    app_id: str(data.app_id),
    agents: Array.isArray(data.agents) ? data.agents.map((a) => String(a)) : [],
    assignments: normalizeAssignments(data.assignments),
  };
}
