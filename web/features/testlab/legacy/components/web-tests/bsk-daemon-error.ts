export interface DaemonErrorOutput {
  stdout?: string;
  stderr?: string;
}

export function daemonErrorDetail(action: DaemonErrorOutput): string {
  const output = (action.stderr || action.stdout || "").trim();
  return output.split(/\r?\n/).filter(Boolean).at(-1)?.slice(0, 500) || "未知错误";
}
