import type {
  AlertRecord,
  AlertFilters,
  AlertStats,
  EventFilters,
  EventInput,
  EventRecord,
  EventSearchResponse,
} from "../types";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "/api").replace(
  /\/+$/,
  "",
);
const TOKEN_KEY = "lighthouse-access-token";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function getToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function saveToken(token: string): void {
  sessionStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  sessionStorage.removeItem(TOKEN_KEY);
}

export function apiUrl(path: string): string {
  return `${API_BASE_URL}${path.startsWith("/") ? path : `/${path}`}`;
}

export function websocketUrl(path: string): string {
  const url = new URL(apiUrl(path), window.location.origin);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}

function detailMessage(detail: unknown): string | undefined {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === "object" && item !== null && "msg" in item) {
          return String(item.msg);
        }
        return String(item);
      })
      .join(". ");
  }
  if (typeof detail === "object" && detail !== null && "message" in detail) {
    return String(detail.message);
  }
  return undefined;
}

function statusMessage(status: number): string {
  switch (status) {
    case 401:
      return "Your session has expired. Please sign in again.";
    case 403:
      return "You do not have permission to perform this action.";
    case 404:
      return "The requested item could not be found.";
    case 422:
      return "Some of the submitted information is invalid.";
    case 429:
      return "Too many requests. Please wait a moment and try again.";
    case 500:
      return "The Lighthouse service encountered an error. Please try again.";
    default:
      return status >= 500
        ? "The Lighthouse service is temporarily unavailable."
        : "The request could not be completed.";
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  authenticated = true,
): Promise<T> {
  const headers = new Headers(options.headers);
  const token = getToken();
  if (token && authenticated) headers.set("Authorization", `Bearer ${token}`);
  if (options.body && !(options.body instanceof URLSearchParams)) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(apiUrl(path), { ...options, headers });
  } catch {
    throw new ApiError(0, "Unable to reach Lighthouse. Check the API connection.");
  }

  const responseText = await response.text();
  let payload: unknown;
  if (responseText) {
    try {
      payload = JSON.parse(responseText);
    } catch {
      payload = responseText;
    }
  }
  if (!response.ok) {
    const detail =
      typeof payload === "object" && payload !== null && "detail" in payload
        ? payload.detail
        : undefined;
    const message = detailMessage(detail) || statusMessage(response.status);
    if (response.status === 401 && token && authenticated) {
      window.dispatchEvent(new Event("lighthouse:unauthorized"));
    }
    throw new ApiError(response.status, message, detail);
  }
  return payload as T;
}

export const api = {
  register: (payload: { username: string; email: string; password: string }) =>
    request<{ id: number; username: string; email: string; created_at: string }>(
      "/auth/register",
      { method: "POST", body: JSON.stringify(payload) },
      false,
    ),
  login: (username: string, password: string) =>
    request<{ access_token: string; token_type: string }>(
      "/auth/login",
      {
        method: "POST",
        body: new URLSearchParams({ username, password }),
      },
      false,
    ),
  createWebsocketTicket: () =>
    request<{ ticket: string; expires_in: number }>("/auth/ws-ticket", {
      method: "POST",
    }),
  events: (filters: EventFilters = {}) => {
    const params = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => {
      if (value !== undefined && value !== "") params.set(key, String(value));
    });
    return request<EventRecord[]>(`/events${params.size ? `?${params}` : ""}`);
  },
  ingestEvent: (payload: EventInput) =>
    request<EventRecord>("/events/ingest", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  event: (id: number) => request<EventRecord>(`/events/${id}`),
  searchEvents: (query: string, severity?: string) => {
    const params = new URLSearchParams();
    if (query.trim()) params.set("q", query.trim());
    if (severity) params.set("severity", severity);
    return request<EventSearchResponse>(`/events/search?${params}`);
  },
  alerts: (
    skip = 0,
    limit = 20,
    filters: AlertFilters = {},
    signal?: AbortSignal,
  ) => {
    const params = new URLSearchParams({ skip: String(skip), limit: String(limit) });
    Object.entries(filters).forEach(([key, value]) => {
      if (value) params.set(key, value);
    });
    return request<AlertRecord[]>(
      `/alerts?${params}`,
      { signal },
    );
  },
  alertStats: () => request<AlertStats>("/alerts/stats"),
  resolveAlert: (id: number) =>
    request<AlertRecord>(`/alerts/${id}/resolve`, { method: "PATCH" }),
  health: () =>
    request<{ status: string; dependencies: Record<string, string> }>(
      "/health/ready",
      {},
      false,
    ),
};

export function formatApiError(error: unknown): string {
  return error instanceof Error
    ? error.message
    : "Something went wrong. Please try again.";
}
