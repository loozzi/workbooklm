export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

interface FetchOpts {
  token: string;
  method?: string;
  json?: unknown;
  form?: FormData;
  signal?: AbortSignal;
}

export async function apiFetch<T>(path: string, { token, method = "GET", json, form, signal }: FetchOpts): Promise<T> {
  const headers: Record<string, string> = {};
  if (token) headers["Authorization"] = `Bearer ${token}`;
  let body: BodyInit | undefined;
  if (form) {
    body = form; // browser sets multipart boundary; never set Content-Type here
  } else if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  }
  const res = await fetch(`/api${path}`, { method, headers, body, signal });
  if (res.status === 204) return undefined as T;
  if (!res.ok) {
    let code = "UNKNOWN";
    let message = `Request failed with status ${res.status}`;
    try {
      const errBody = await res.json();
      code = errBody?.error?.code ?? code;
      message = errBody?.error?.message ?? message;
    } catch {
      // non-JSON error body: keep the fallback message
    }
    throw new ApiError(res.status, code, message);
  }
  return (await res.json()) as T;
}

// The one place an error becomes text. Auth codes get a hint because the fix
// (the key menu in the header) is not where the error shows up.
export function describeError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "AUTH_TOKEN_EXPIRED") return `${e.code}: ${e.message} — refresh your token from the key menu and retry.`;
    if (e.code === "AUTH_INVALID_TOKEN") return `${e.code}: ${e.message} — paste a fresh token in the key menu.`;
    return `${e.code}: ${e.message}`;
  }
  return e instanceof Error ? e.message : "Unknown error";
}
