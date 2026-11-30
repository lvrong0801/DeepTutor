import useSWRInfinite from "swr/infinite";
import type { Thread } from "@langchain/langgraph-sdk";
import { Client } from "@langchain/langgraph-sdk";
import { getConfig } from "@/features/testlab/legacy/lib/langgraph/config";

export interface ThreadItem {
  id: string;
  updatedAt: Date;
  status: Thread["status"];
  title: string;
  description: string;
  assistantId?: string;
}

const DEFAULT_PAGE_SIZE = 20;

export function useThreads(props: {
  status?: Thread["status"];
  limit?: number;
  token?: string;
  // 当前助手的 graph 名(如 api_agent),按线程 metadata.graph_id 过滤;
  // 不传则退回旧的 env assistant_id 过滤
  graphId?: string;
}) {
  const pageSize = props.limit || DEFAULT_PAGE_SIZE;

  return useSWRInfinite(
    (pageIndex: number, previousPageData: ThreadItem[] | null) => {
      const config = getConfig();
      const apiKey =
        config?.langsmithApiKey ||
        process.env.NEXT_PUBLIC_LANGSMITH_API_KEY ||
        "";

      if (!config) {
        return null;
      }

      // If the previous page returned no items, we've reached the end
      if (previousPageData && previousPageData.length === 0) {
        return null;
      }

      return {
        kind: "threads" as const,
        pageIndex,
        pageSize,
        deploymentUrl: config.deploymentUrl,
        assistantId: config.assistantId,
        graphId: props?.graphId,
        apiKey,
        status: props?.status,
        token: props?.token,
      };
    },
    async ({
      deploymentUrl,
      assistantId,
      graphId,
      apiKey,
      status,
      pageIndex,
      pageSize,
    }: {
      kind: "threads";
      pageIndex: number;
      pageSize: number;
      deploymentUrl: string;
      assistantId: string;
      graphId?: string;
      apiKey: string;
      status?: Thread["status"];
    }) => {
      const headers: Record<string, string> = {};
      if (props?.token) {
        headers["Authorization"] = `Bearer ${props.token}`;
      } else if (apiKey) {
        headers["X-Api-Key"] = apiKey;
      }

      const client = new Client({
        apiUrl: deploymentUrl,
        defaultHeaders: headers,
      });

      // LangGraph 线程 metadata.assistant_id 是 assistant UUID,metadata.graph_id
      // 才是图名;前端 Assistant.assistant_id 约定为图名,故按 graph_id 过滤
      const threads = await client.threads.search({
        limit: pageSize,
        offset: pageIndex * pageSize,
        sortBy: "updated_at" as const,
        sortOrder: "desc" as const,
        status,
        metadata: graphId ? { graph_id: graphId } : { assistant_id: assistantId },
      });

      return threads.map((thread): ThreadItem => {
        let title = "无标题对话";
        let description = "";

        try {
          if (thread.values && typeof thread.values === "object") {
            const values = thread.values as any;
            const firstHumanMessage = values.messages.find(
              (m: any) => m.type === "human"
            );
            if (firstHumanMessage?.content) {
              const content =
                typeof firstHumanMessage.content === "string"
                  ? firstHumanMessage.content
                  : firstHumanMessage.content[0]?.text || "";
              title = content.slice(0, 50) + (content.length > 50 ? "..." : "");
            }
            const firstAiMessage = values.messages.find(
              (m: any) => m.type === "ai"
            );
            if (firstAiMessage?.content) {
              const content =
                typeof firstAiMessage.content === "string"
                  ? firstAiMessage.content
                  : firstAiMessage.content[0]?.text || "";
              description = content.slice(0, 100);
            }
          }
        } catch {
          // 回退到使用对话 ID
          title = `对话 ${thread.thread_id.slice(0, 8)}`;
        }

        return {
          id: thread.thread_id,
          updatedAt: new Date(thread.updated_at),
          status: thread.status,
          title,
          description,
          assistantId,
        };
      });
    },
    {
      revalidateFirstPage: true,
      revalidateOnFocus: true,
    }
  );
}
