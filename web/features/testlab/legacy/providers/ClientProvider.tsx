"use client";

import { createContext, useContext, useMemo, ReactNode } from "react";
import { Client } from "@langchain/langgraph-sdk";

interface ClientContextValue {
  client: Client;
}

const ClientContext = createContext<ClientContextValue | null>(null);

interface ClientProviderProps {
  children: ReactNode;
  deploymentUrl: string;
  apiKey?: string;
  token?: string;
}

export function createLangGraphClient(
  deploymentUrl: string,
  apiKey?: string,
  token?: string,
) {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  } else if (apiKey) {
    headers["X-Api-Key"] = apiKey;
  }
  return new Client({
    apiUrl: deploymentUrl,
    defaultHeaders: headers,
  });
}

export function ClientProvider({
  children,
  deploymentUrl,
  apiKey,
  token,
}: ClientProviderProps) {
  const client = useMemo(
    () => createLangGraphClient(deploymentUrl, apiKey, token),
    [deploymentUrl, apiKey, token],
  );

  const value = useMemo(() => ({ client }), [client]);

  return (
    <ClientContext.Provider value={value}>{children}</ClientContext.Provider>
  );
}

export function useClient(): Client {
  const context = useContext(ClientContext);

  if (!context) {
    throw new Error("useClient must be used within a ClientProvider");
  }
  return context.client;
}
