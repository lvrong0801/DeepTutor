"use client";

import * as React from "react";
import { Bot } from "lucide-react";
import type { Assistant } from "@langchain/langgraph-sdk";
import { ClientProvider } from "@/features/testlab/legacy/providers/ClientProvider";
import { ChatProvider, useChatContext } from "@/features/testlab/legacy/providers/ChatProvider";
import { ChatInterface } from "@/features/testlab/legacy/components/langgraph/ChatInterface";
import { useAuth } from "@/features/testlab/legacy/providers/AuthProvider";

const CHAT_AGENT_ID = "chat_agent";

function EmptyGreeting() {
  const { messages, isThreadLoading } = useChatContext();
  if (isThreadLoading || messages.length > 0) return null;

  return (
    <div className="pointer-events-none absolute inset-x-0 top-0 bottom-[120px] z-10 flex flex-col items-center justify-center gap-2 px-6 text-center">
      <Bot className="h-8 w-8 text-primary" />
      <p className="text-sm font-semibold">用例设计助手</p>
      <p className="max-w-xl text-xs text-muted-foreground">
        可以和我讨论测试目标、上传需求/设计文档(回形针);分析过程中如有歧义或我拿不准的地方,我会主动向你提问。对话内容会作为补充来源,随下次提取测试点自动纳入。
      </p>
    </div>
  );
}

const TRANSCRIPT_LIMIT = 6000;

function serializeMessage(m: unknown): string {
  const msg = m as { type?: string; content?: unknown };
  const role = msg.type === "human" ? "用户" : msg.type === "ai" ? "助手" : "";
  if (!role) return "";
  let text = "";
  if (typeof msg.content === "string") {
    text = msg.content;
  } else if (Array.isArray(msg.content)) {
    text = msg.content
      .map((c) =>
        typeof c === "string" ? c : ((c as { text?: string }).text ?? "")
      )
      .join("");
  }
  text = text.trim();
  return text ? `${role}:${text}` : "";
}

function TranscriptForwarder({
  onChange,
}: {
  onChange: (text: string) => void;
}) {
  const { messages } = useChatContext();
  React.useEffect(() => {
    const joined = messages.map(serializeMessage).filter(Boolean).join("\n");
    onChange(
      joined.length > TRANSCRIPT_LIMIT ? joined.slice(-TRANSCRIPT_LIMIT) : joined
    );
  }, [messages, onChange]);
  return null;
}

export function DesignChat({
  projectId,
  onTranscriptChange,
}: {
  projectId: string;
  onTranscriptChange?: (text: string) => void;
}) {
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
      name: "用例设计助手",
      context: {},
    }),
    []
  );

  return (
    <ClientProvider deploymentUrl={deploymentUrl} apiKey={langgraphToken ?? ""}>
      <ChatProvider activeAssistant={assistant}>
        <div className="relative flex h-full flex-col">
          <EmptyGreeting />
          {onTranscriptChange && (
            <TranscriptForwarder onChange={onTranscriptChange} />
          )}
          <ChatInterface assistant={assistant} uploadProjectId={projectId} />
        </div>
      </ChatProvider>
    </ClientProvider>
  );
}
