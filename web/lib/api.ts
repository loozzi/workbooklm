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
}

export async function apiFetch<T>(path: string, { token, method = "GET", json, form }: FetchOpts): Promise<T> {
  const headers: Record<string, string> = {};
  if (token) headers["Authorization"] = `Bearer ${token}`;
  let body: BodyInit | undefined;
  if (form) {
    body = form; // browser sets multipart boundary; never set Content-Type here
  } else if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  }
  const res = await fetch(`/api${path}`, { method, headers, body });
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
