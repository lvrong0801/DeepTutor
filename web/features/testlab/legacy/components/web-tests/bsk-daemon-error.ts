export interface DaemonErrorOutput {
  stdout?: string;
  stderr?: string;
}

export async function readActionError(response: Response): Promise<string> {
  const body = await response.text();
  try {
    const payload = JSON.parse(body) as Record<string, unknown>;
    if (typeof payload.detail === "string" && payload.detail.trim()) {
      return `HTTP ${response.status}: ${payload.detail.trim().slice(0, 500)}`;
    }
    if (Array.isArray(payload.detail)) {
      const detail = payload.detail.map((item) => {
        if (!item || typeof item !== "object") return String(item);
        const issue = item as Record<string, unknown>;
        const location = Array.isArray(issue.loc) ? issue.loc.join(".") : "请求";
        return `${location}: ${String(issue.msg || "校验失败")}`;
      }).join("；");
      if (detail) return `HTTP ${response.status}: ${detail.slice(0, 500)}`;
    }
    return `HTTP ${response.status}: ${body.trim().slice(0, 500) || "接口未返回错误详情"}`;
  } catch {
    return `HTTP ${response.status}: ${body.trim().slice(0, 500) || "接口未返回可解析的错误详情"}`;
  }
}

export function daemonErrorDetail(action: DaemonErrorOutput): string {
  const stderr = (action.stderr || "").trim();
  if (stderr) return stderr.split(/\r?\n/).filter(Boolean).at(-1)?.slice(0, 500) || "未知错误";
  // 控制脚本同时输出真实启动错误和恢复指引，不能只保留最后一行。
  const stdout = (action.stdout || "").split(/\r?\n/).filter(Boolean).join(" ").trim();
  return stdout.slice(0, 500) || "未知错误";
}
