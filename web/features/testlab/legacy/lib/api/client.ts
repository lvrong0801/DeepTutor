const API_BASE_URL = "/api/v2";

/** 状态码 → 统一中文提示(与 DeepTutor 整体报错风格保持一致)。 */
const STATUS_TEXT: Record<number, string> = {
  400: "请求参数有误",
  401: "登录已过期,请重新登录",
  403: "没有权限执行此操作",
  404: "请求的资源不存在",
  409: "数据冲突,请刷新后重试",
  413: "上传内容过大",
  422: "请求参数校验未通过",
  429: "请求过于频繁,请稍后再试",
  500: "服务器内部错误",
  502: "服务网关异常",
  503: "服务暂不可用",
  504: "服务响应超时",
};

/** 把后端 detail 归一为可读字符串(FastAPI 校验错误会返回数组/对象)。 */
function normalizeDetail(detail: unknown): string | null {
  if (detail === null || detail === undefined) return null;
  if (typeof detail === "string" && detail.trim()) return detail.trim();
  if (Array.isArray(detail)) {
    // FastAPI 422: [{loc: [...], msg: "..."}, ...]
    const parts = detail
      .map(item => {
        if (item && typeof item === "object" && "msg" in item) {
          return String((item as { msg?: unknown }).msg);
        }
        return typeof item === "string" ? item : JSON.stringify(item);
      })
      .filter(Boolean)
      .slice(0, 3);
    return parts.length ? parts.join("; ") : null;
  }
  if (typeof detail === "object") {
    const msg = (detail as { message?: unknown; error?: unknown });
    if (typeof msg.message === "string") return msg.message;
    if (typeof msg.error === "string") return msg.error;
    try {
      return JSON.stringify(detail);
    } catch {
      return null;
    }
  }
  return String(detail);
}

/** 组装最终报错文案:统一中文前缀 + 必要时的后端细节(截断防刷屏)。 */
function buildErrorMessage(status: number, data: unknown): string {
  const base = STATUS_TEXT[status] || `请求失败(HTTP ${status})`;
  const raw =
    data && typeof data === "object"
      ? ((data as { detail?: unknown; message?: unknown }).detail ??
         (data as { message?: unknown }).message)
      : null;
  const detail = normalizeDetail(raw);
  if (!detail || detail === base) return base;
  const trimmed = detail.length > 200 ? `${detail.slice(0, 200)}…` : detail;
  return `${base}:${trimmed}`;
}

interface RequestOptions extends RequestInit {
  params?: Record<string, string | number | boolean | undefined>;
}

class ApiError extends Error {
  status: number;
  data?: unknown;

  constructor(message: string, status: number, data?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

/** 网络层失败(fetch 抛 TypeError)→ 统一中文提示,不再裸抛 "Failed to fetch"。 */
function wrapNetworkError(exc: unknown): never {
  if (exc instanceof ApiError) throw exc;
  const msg = exc instanceof Error ? exc.message : String(exc);
  if (/Failed to fetch|fetch failed|NetworkError|ECONNREFUSED| Load failed/i.test(msg)) {
    throw new ApiError("无法连接服务后端,请确认 DeepTutor 服务已启动后重试", 0);
  }
  if (/aborted|timeout|timed out/i.test(msg)) {
    throw new ApiError("请求超时,请稍后重试", 0);
  }
  throw new ApiError(`网络异常:${msg}`, 0);
}

let loginRedirectTimer: number | null = null;

function redirectToLoginOnUnauthorized(status: number) {
  if (status !== 401 || typeof window === "undefined") return;
  if (window.location.pathname === "/login") return;
  if (loginRedirectTimer) return;

  loginRedirectTimer = window.setTimeout(() => {
    loginRedirectTimer = null;
    const redirect = `${window.location.pathname}${window.location.search}`;
    window.location.href = `/login?redirect=${encodeURIComponent(redirect)}`;
  }, 300);
}


async function handleResponse<T>(response: Response): Promise<T> {
  const contentType = response.headers.get("content-type");
  const isJson = contentType?.includes("application/json");

  // Handle 204 No Content responses (empty body)
  if (response.status === 204) {
    if (!response.ok) {
      throw new ApiError(`HTTP error! status: ${response.status}`, response.status);
    }
    return undefined as T;
  }

  const data = isJson ? await response.json() : await response.text();

  if (!response.ok) {
    redirectToLoginOnUnauthorized(response.status);

    throw new ApiError(buildErrorMessage(response.status, isJson ? data : null), response.status, data);
  }

  return data as T;
}

async function doFetch(url: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (exc) {
    wrapNetworkError(exc);
  }
}

function buildUrl(
  path: string,
  params?: Record<string, string | number | boolean | undefined>
): string {
  const url = new URL(`${API_BASE_URL}${path}`, window.location.origin);

  if (params) {
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null) {
        url.searchParams.append(key, String(value));
      }
    });
  }

  return url.toString();
}

export const apiClient = {
  async get<T>(path: string, options?: RequestOptions): Promise<T> {
    const url = buildUrl(path, options?.params);
    const response = await doFetch(url, {
      ...options,
      method: "GET",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...options?.headers,
      },
    });
    return handleResponse<T>(response);
  },

  async post<T>(
    path: string,
    body?: unknown,
    options?: RequestOptions
  ): Promise<T> {
    const url = buildUrl(path, options?.params);
    const response = await doFetch(url, {
      ...options,
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...options?.headers,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    return handleResponse<T>(response);
  },

  async put<T>(
    path: string,
    body?: unknown,
    options?: RequestOptions
  ): Promise<T> {
    const url = buildUrl(path, options?.params);
    const response = await doFetch(url, {
      ...options,
      method: "PUT",
      credentials: "include",
      headers: body instanceof FormData
        ? { ...options?.headers }
        : { "Content-Type": "application/json", ...options?.headers },
      body: body instanceof FormData ? body : body ? JSON.stringify(body) : undefined,
    });
    return handleResponse<T>(response);
  },

  async patch<T>(
    path: string,
    body?: unknown,
    options?: RequestOptions
  ): Promise<T> {
    const url = buildUrl(path, options?.params);
    const response = await doFetch(url, {
      ...options,
      method: "PATCH",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...options?.headers,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    return handleResponse<T>(response);
  },

  async delete<T>(
    path: string,
    options?: RequestOptions & { data?: unknown }
  ): Promise<T> {
    const url = buildUrl(path, options?.params);
    const { data, ...restOptions } = options || {};
    const response = await doFetch(url, {
      ...restOptions,
      method: "DELETE",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...restOptions?.headers,
      },
      body: data ? JSON.stringify(data) : undefined,
    });
    return handleResponse<T>(response);
  },
};

export { ApiError };

