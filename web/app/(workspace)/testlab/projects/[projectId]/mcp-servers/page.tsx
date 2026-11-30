"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/**
 * 融合变更(W1a, 2026-11-07):
 * 项目内 MCP 配置页与基座 /space/mcp 数据早已同源(都读写 settings/mcp.json),
 * 本页是冗余 UI。改为永久跳转到 /space/mcp,保留旧 URL 不 404。
 */
export default function McpServersRedirect() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/space/mcp");
  }, [router]);
  return null;
}
