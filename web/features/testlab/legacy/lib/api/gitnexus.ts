import { apiClient } from "./client";

export type GitnexusState =
  | "running"
  | "installing"
  | "starting"
  | "stopped"
  | "error";

export interface GitnexusStatus {
  state: GitnexusState;
  url: string;
  detail: string;
}

export const gitnexusApi = {
  status: () => apiClient.get<GitnexusStatus>("/gitnexus/status"),
  ensure: () => apiClient.post<GitnexusStatus>("/gitnexus/ensure"),
};
