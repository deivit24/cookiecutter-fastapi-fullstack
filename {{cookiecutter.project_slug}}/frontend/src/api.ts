// Tiny API client: bearer auth + transparent refresh-token rotation.
// Tokens live in localStorage for simplicity; for stricter XSS protection,
// move the refresh token to an HttpOnly cookie.

const BASE = "/api/v1";
const STORAGE_KEY = "auth";

export type Tokens = { access_token: string; refresh_token: string };
export type Page<T> = { items: T[]; total: number; limit: number; offset: number };
export type User = {
  id: string;
  username: string;
  email: string;
  full_name: string | null;
  is_superuser: boolean;
  is_verified: boolean;
};

export type ModelList = { default: string; models: string[] };

export type Conversation = {
  id: string;
  title: string | null;
  model: string;
  system_prompt: string | null;
  temperature: number | null;
  pinned: boolean;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  last_message_at: string;
};

export type MessageStatus = "streaming" | "complete" | "error" | "cancelled";

export type ChatMessage = {
  id: string;
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  status: MessageStatus;
  model: string | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
  error: string | null;
  created_at: string;
};

export type ConversationDetail = Conversation & { messages: ChatMessage[] };

// The events of POST /conversations/{id}/messages, in order (see the backend route).
export type ChatEvent =
  | { event: "message.created"; data: { user_message_id: string; assistant_message_id: string } }
  | { event: "delta"; data: { text: string } }
  | {
      event: "usage";
      data: { prompt_tokens: number; completion_tokens: number; cost_usd: number | null };
    }
  | { event: "done"; data: { status: "complete" | "cancelled" } }
  | { event: "error"; data: { message: string; code: string } };

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

let tokens: Tokens | null = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "null");
const listeners = new Set<() => void>();

export function setTokens(next: Tokens | null) {
  tokens = next;
  if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  else localStorage.removeItem(STORAGE_KEY);
  listeners.forEach((fn) => fn());
}

export const isLoggedIn = () => tokens !== null;
export function onAuthChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

async function errorMessage(res: Response): Promise<string> {
  const body = await res.json().catch(() => null);
  if (typeof body?.detail === "string") return body.detail;
  if (Array.isArray(body?.detail)) return body.detail.map((d: { msg: string }) => d.msg).join(", ");
  return res.statusText;
}

let refreshing: Promise<boolean> | null = null;

function refresh(): Promise<boolean> {
  // Share one refresh between concurrent requests (refresh tokens are single-use).
  refreshing ??= (async () => {
    const res = await fetch(`${BASE}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: tokens?.refresh_token }),
    });
    setTokens(res.ok ? await res.json() : null);
    return res.ok;
  })().finally(() => (refreshing = null));
  return refreshing;
}

type Options = {
  method?: string;
  json?: unknown;
  form?: Record<string, string>;
  signal?: AbortSignal;
};

// Sends the request with the access token; on a 401, refreshes the tokens once and retries.
async function request(path: string, { method = "GET", json, form, signal }: Options): Promise<Response> {
  const send = () => {
    const headers: Record<string, string> = {};
    let body: BodyInit | undefined;
    if (json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(json);
    } else if (form) {
      body = new URLSearchParams(form);
    }
    if (tokens) headers.Authorization = `Bearer ${tokens.access_token}`;
    return fetch(BASE + path, { method, headers, body, signal });
  };

  let res = await send();
  if (res.status === 401 && tokens && (await refresh())) res = await send();
  if (!res.ok) throw new ApiError(res.status, await errorMessage(res));
  return res;
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const res = await request(path, options);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

// Server-sent events over POST (EventSource only does GET and can't send the auth header).
// The token is refreshed on a 401 before the stream opens, because a 401 comes back before
// any event. Aborting `signal` closes the connection, which the server treats as a cancel.
export async function* stream<E extends { event: string; data: unknown }>(
  path: string,
  options: Options = {},
): AsyncGenerator<E> {
  const res = await request(path, { method: "POST", ...options });
  if (!res.body) throw new ApiError(res.status, "The response has no body");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      buffer += value.replaceAll("\r\n", "\n");
      let end: number;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const event = parseEvent(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (event) yield event as E;
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined); // stops the download if the caller quits early
  }
}

function parseEvent(block: string): { event: string; data: unknown } | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  return data.length ? { event, data: JSON.parse(data.join("\n")) } : null; // ":" lines are comments
}

export async function login(username: string, password: string) {
  setTokens(await api<Tokens>("/auth/login", { method: "POST", form: { username, password } }));
}

export async function logout() {
  if (tokens) {
    await api("/auth/logout", { method: "POST", json: { refresh_token: tokens.refresh_token } }).catch(
      () => undefined,
    );
  }
  setTokens(null);
}
