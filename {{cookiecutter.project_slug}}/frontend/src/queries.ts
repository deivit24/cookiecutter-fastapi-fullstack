// Server state shared by several pages, cached by react-query.
import { useQuery } from "@tanstack/react-query";
import { api, type ModelList, type User, type Workspace } from "./api";

export const keys = {
  me: ["me"] as const,
  models: ["models"] as const,
  workspaces: ["workspaces"] as const,
  workspace: (id: string) => ["workspaces", id] as const,
  members: (id: string) => ["workspaces", id, "members"] as const,
  invites: (id: string) => ["workspaces", id, "invites"] as const,
  documents: (id: string) => ["workspaces", id, "documents"] as const,
};

export const useMe = (enabled = true) =>
  useQuery({ queryKey: keys.me, queryFn: () => api<User>("/users/me"), enabled });

export const useModels = () =>
  useQuery({ queryKey: keys.models, queryFn: () => api<ModelList>("/models"), staleTime: 300_000 });

export const useWorkspaces = () =>
  useQuery({ queryKey: keys.workspaces, queryFn: () => api<Workspace[]>("/workspaces") });

export const useWorkspace = (id: string) =>
  useQuery({ queryKey: keys.workspace(id), queryFn: () => api<Workspace>(`/workspaces/${id}`) });
