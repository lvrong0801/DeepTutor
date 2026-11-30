"use client";

import * as React from "react";
import { Bot } from "lucide-react";
import type { Assistant } from "@langchain/langgraph-sdk";
import { ClientProvider } from "@/features/testlab/legacy/providers/ClientProvider";
import { ChatProvider, useChatContext } from "@/features/testlab/legacy/providers/ChatProvider";
import { ChatInterface } from "@/features/testlab/legacy/components/langgraph/ChatInterface";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";

const CHAT_AGENT_ID = "chat_agent";

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 6) return "夜深了";
  if (hour < 12) return "早上好";
  if (hour < 14) return "中午好";
  if (hour < 18) return "下午好";
  return "晚上好";
}

// 空会话时在消息区中央展示欢迎语;有消息后自动消失(不挤压布局,采用绝对定位覆盖)
function EmptyGreeting() {
  const { messages, isThreadLoading } = useChatContext();
  if (isThreadLoading || messages.length > 0) return null;

  return (
    <div className="pointer-events-none absolute inset-x-0 top-0 bottom-[120px] z-10 flex flex-col items-center justify-center gap-3 px-6 text-center">
      <Bot className="h-10 w-10 text-primary" />
      <p className="text-xl font-semibold">{getGreeting()}，我是你的资深测试工程师</p>
      <p className="max-w-xl text-sm text-muted-foreground">
        任何测试相关问题都可以问我：用例设计、自动化测试、接口测试、性能测试、安全测试、缺陷分析、质量体系……
      </p>
    </div>
  );
}

export function HomeAIChat() {
  const { langgraphToken } = useAuth();
  const deploymentUrl =
    process.env.NEXT_PUBLIC_LANGGRAPH_API_URL || "http://127.0.0.1:2026";

  const assistant = React.useMemo<Assistant>(
    () => ({
      assistant_id: CHAT_AGENT_ID,
      graph_id: CHAT_AGENT_ID,
      config: {},
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      metadata: {},
      version: 1,
      name: "资深测试工程师",
      context: {},
    }),
    []
  );

  return (
    <ClientProvider deploymentUrl={deploymentUrl} apiKey={langgraphToken ?? ""}>
      <ChatProvider activeAssistant={assistant}>
        <div className="relative flex h-full flex-col">
          <EmptyGreeting />
          <ChatInterface assistant={assistant} />
        </div>
      </ChatProvider>
    </ClientProvider>
  );
}
