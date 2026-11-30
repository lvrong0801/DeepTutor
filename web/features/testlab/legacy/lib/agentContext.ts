/**
 * 测试用例 Agent 运行时上下文(与后端 TestCaseGeneratorContext 对应)
 */
export interface AgentContext {
  project_identifier: string;
  folder_id: string;
  template_type: string;
  enable_rag: boolean;
  /** 平台知识库名;空串 = 用平台 ready 的第一个 */
  kb_name: string;
}

export function getDefaultAgentContext(): AgentContext {
  return {
    project_identifier:
      // 未绑定当前项目时不猜项目、不静默写演示库；后续工具会拒绝写入。
      process.env.NEXT_PUBLIC_DEFAULT_PROJECT_IDENTIFIER || "",
    folder_id:
      process.env.NEXT_PUBLIC_DEFAULT_FOLDER_ID ||
      "00000000-0000-0000-0000-000000000101",
    template_type:
      process.env.NEXT_PUBLIC_DEFAULT_TEMPLATE_TYPE || "test_case",
    enable_rag: (process.env.NEXT_PUBLIC_ENABLE_RAG || "true") === "true",
    // 平台知识库名(留空则用平台状态为 ready 的第一个 KB;指定名字后 agent 强制只查这个)
    kb_name: process.env.NEXT_PUBLIC_DEFAULT_KB_NAME || "",
  };
}
