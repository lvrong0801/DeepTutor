/**
 * Grafana 大屏相关 API:登录/状态/登出
 * 嵌入 iframe 走反代 URL: `${API_ORIGIN}/api/v2/grafana-proxy/...`
 */

const API_ORIGIN = process.env.NEXT_PUBLIC_TESTLAB_API_ORIGIN || "http://127.0.0.1:8200";

export interface GrafanaStatus {
  ok: boolean;
  base: string;
  online: boolean;
  version?: string;
  authenticated: boolean;
  username?: string;
  message?: string;
}

export interface GrafanaLoginRequest {
  base_url: string;
  username: string;
  password: string;
}

export interface GrafanaLoginResponse {
  ok: boolean;
  message: string;
  base_url: string;
  username: string;
  cookies_set: string[];
}

async function _fetch<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`${API_ORIGIN}${path}`, {
    credentials: "include",   // 携带 grafana_session cookie
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!r.ok) {
    let detail = `${r.status} ${r.statusText}`;
    try {
      const d = await r.json();
      detail = d.detail || d.message || detail;
    } catch { /* ignore */ }
    throw new Error(detail);
  }
  return (await r.json()) as T;
}

export function getGrafanaStatus(base?: string): Promise<GrafanaStatus> {
  const q = base ? `?base=${encodeURIComponent(base)}` : "";
  return _fetch<GrafanaStatus>(`/api/v2/grafana/status${q}`);
}

export function postGrafanaLogin(body: GrafanaLoginRequest): Promise<GrafanaLoginResponse> {
  return _fetch<GrafanaLoginResponse>("/api/v2/grafana/login", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function postGrafanaLogout(baseUrl?: string): Promise<{ ok: boolean; cleared?: string | null }> {
  return _fetch<{ ok: boolean; cleared?: string | null }>("/api/v2/grafana/logout", {
    method: "POST",
    body: JSON.stringify({ base_url: baseUrl }),
  });
}

// ============ 配置管理(运行期保存,后端内存) ============

export interface GrafanaConfigItem {
  base: string;
  user: string;
  is_active: boolean;
  login_at: number;
}

export interface GrafanaConfigResponse {
  ok: boolean;
  active_base: string;
  items: GrafanaConfigItem[];
}

export interface GrafanaConfigPutRequest {
  base_url: string;
  username?: string;
  password?: string;
  token?: string;
  make_active?: boolean;
}

export function getGrafanaConfig(): Promise<GrafanaConfigResponse> {
  return _fetch<GrafanaConfigResponse>("/api/v2/grafana/config");
}

export function putGrafanaConfig(body: GrafanaConfigPutRequest): Promise<GrafanaConfigResponse> {
  return _fetch<GrafanaConfigResponse>("/api/v2/grafana/config", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function deleteGrafanaConfig(baseUrl: string): Promise<GrafanaConfigResponse> {
  return _fetch<GrafanaConfigResponse>(
    `/api/v2/grafana/config?base_url=${encodeURIComponent(baseUrl)}`,
    { method: "DELETE" },
  );
}

// ============ URL 构造(已彻底放弃 iframe-proxy;新窗口直连原生 Grafana) ============

export interface BuildGrafanaNativeUrlOptions {
  from?: string;
  to?: string;
  refresh?: string;
  kiosk?: boolean;
  theme?: "light" | "dark";
  vars?: Record<string, string | string[]>;
}

/**
 * 直连原生 Grafana dashboard 的 URL。
 *
 * 用户偏好(2026-11-06):完全放弃 iframe + /grafana-proxy,新窗口打开 Grafana 原始页面。
 * Cookie 走浏览器原生路径 —— 用户首次需在该 Grafana 站点登录一次,后续跳转全丝滑。
 *
 * @param base  Grafana base url(来自 active config,后端通过 getGrafanaConfig 拿)
 * @param uid   dashboard uid
 */
export function buildGrafanaNativeDashboardUrl(
  base: string,
  uid: string,
  opts: BuildGrafanaNativeUrlOptions = {},
): string {
  const params = new URLSearchParams();
  params.set("theme", opts.theme || "light");
  params.set("from", opts.from || "now-1h");
  params.set("to", opts.to || "now");
  if (opts.refresh) params.set("refresh", opts.refresh);
  if (opts.kiosk) params.set("kiosk", "");
  if (opts.vars) {
    Object.entries(opts.vars).forEach(([k, v]) => {
      const arr = Array.isArray(v) ? v : [v];
      arr.forEach((val) => params.append(`var-${k}`, val));
    });
  }
  return `${base.replace(/\/$/, "")}/d/${uid}?${params.toString()}`;
}

/** @deprecated 已废弃:反向代理 iframe 方案会被流式数据/跨域 cookie 等问题困扰 */
export function buildGrafanaProxyDashboardUrl(..._args: unknown[]): never {
  throw new Error(
    "buildGrafanaProxyDashboardUrl 已废弃;改用 buildGrafanaNativeDashboardUrl(base, uid, opts),新窗口直连原生 Grafana。",
  );
}

/** @deprecated 已废弃:同 buildGrafanaNativeDashboardUrl */
export const buildGrafanaDirectUrl = buildGrafanaNativeDashboardUrl;
