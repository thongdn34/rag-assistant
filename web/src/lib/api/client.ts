import type { z } from "zod";

import { sessionStore } from "@/lib/auth/store";
import { API_URL, SSO } from "@/lib/env";

const GENERIC_ERROR = "Đã có lỗi xảy ra. Vui lòng thử lại.";
const NETWORK_ERROR = "Không kết nối được máy chủ. Vui lòng thử lại.";
const INVALID_RESPONSE = "Phản hồi từ máy chủ không hợp lệ.";

/** HTTP error carrying the backend's Vietnamese `detail` (FastAPI `{detail}`). */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** FastAPI `detail` is a string for HTTPException, or a list of validation errors (422). */
export function errorDetail(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { msg?: unknown };
      if (typeof first?.msg === "string") return `Dữ liệu không hợp lệ: ${first.msg}`;
    }
  }
  if (status === 401) return "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.";
  if (status === 403) return "Bạn không có quyền thực hiện thao tác này.";
  if (status === 404) return "Không tìm thấy dữ liệu.";
  return GENERIC_ERROR;
}

/** Ends the session on any 401; the auth guard then redirects to `/login`. */
export function handleUnauthorized() {
  if (sessionStore.get()) sessionStore.set(null);
}

export function authHeaders(): Record<string, string> {
  const token = sessionStore.get()?.token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** The SSO session cookie must reach the api even when it is on another port (local development). */
export const CREDENTIALS: RequestCredentials = SSO ? "include" : "same-origin";

export function apiUrl(path: string): string {
  return `${API_URL.replace(/\/$/, "")}${path}`;
}

type RequestOptions = {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  json?: unknown;
  form?: FormData;
  signal?: AbortSignal;
};

/** Raw authorized fetch: throws `ApiError` for non-2xx responses (401 also ends the session). */
export async function apiFetch(path: string, options: RequestOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json", ...authHeaders() };
  let body: BodyInit | undefined;
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  } else if (options.form) {
    body = options.form;
  }
  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      method: options.method ?? (body ? "POST" : "GET"),
      headers,
      body,
      signal: options.signal,
      credentials: CREDENTIALS,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, NETWORK_ERROR);
  }
  if (!response.ok) {
    if (response.status === 401) handleUnauthorized();
    const payload: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, errorDetail(payload, response.status));
  }
  return response;
}

/** Authorized JSON request validated with `schema`. */
export async function apiJson<S extends z.ZodType>(
  path: string,
  schema: S,
  options: RequestOptions = {},
): Promise<z.infer<S>> {
  const response = await apiFetch(path, options);
  const parsed = schema.safeParse(await response.json().catch(() => undefined));
  if (!parsed.success) throw new ApiError(response.status, INVALID_RESPONSE);
  return parsed.data;
}
