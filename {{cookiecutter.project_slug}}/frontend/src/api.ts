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
export type Item = {
  id: string;
  name: string;
  description: string | null;
  price: string;
  stock: number;
  image_url: string | null;
};
export type Order = {
  id: string;
  status: "pending" | "paid" | "shipped" | "cancelled";
  total: string;
  created_at: string;
  lines: { item_id: string | null; item_name: string; unit_price: string; quantity: number }[];
};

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

type Options = { method?: string; json?: unknown; form?: Record<string, string> };

export async function api<T>(path: string, { method = "GET", json, form }: Options = {}): Promise<T> {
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
    return fetch(BASE + path, { method, headers, body });
  };

  let res = await send();
  if (res.status === 401 && tokens && (await refresh())) res = await send();
  if (!res.ok) throw new ApiError(res.status, await errorMessage(res));
  return (res.status === 204 ? undefined : await res.json()) as T;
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
