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

/** The presigned URL behind `/sources/{id}/download`, read from the proxy as JSON
 *  (see the redirect note in app/api). `inline` signs it to be displayed — the
 *  viewer's — rather than saved. */
export async function sourceUrl(sourceId: string, token: string, { inline = false } = {}): Promise<string> {
  const headers: Record<string, string> = { "x-workbooklm-resolve-redirect": "1" };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const res = await fetch(`/api/sources/${sourceId}/download${inline ? "?inline=true" : ""}`, { headers });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body?.url) {
    throw new ApiError(res.status, body?.error?.code ?? "UNKNOWN", body?.error?.message ?? `Download failed with status ${res.status}`);
  }
  return body.url;
}

/**
 * Download a source's original file with the bearer token attached.
 *
 * A plain `<a href="/api/sources/{id}/download">` sends no Authorization header, so
 * with auth enabled it got a 401 JSON body instead of the file. Here the proxy
 * resolves the backend's redirect to the presigned URL (see the route handler) and
 * the browser opens that URL directly. The tab is opened *before* the await so
 * popup blockers still see it as a response to the click.
 */
export async function downloadSource(sourceId: string, token: string): Promise<void> {
  const tab = window.open("", "_blank");
  // Severed by hand: `noopener` in window.open's features would return null here,
  // and the tab is needed to navigate it once the URL is known.
  if (tab) tab.opener = null;
  try {
    const url = await sourceUrl(sourceId, token);
    if (tab) tab.location.href = url;
    else window.location.assign(url); // popups blocked outright: use this tab
  } catch (e) {
    tab?.close();
    throw e;
  }
}
