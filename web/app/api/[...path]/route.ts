import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const UPSTREAM = process.env.WORKBOOKLM_API_URL ?? "http://localhost:8000";
// Only these headers cross the proxy. Allow-listing (instead of copying all)
// keeps browser junk (cookies, next internals) off the backend.
const FORWARD_HEADERS = ["authorization", "content-type", "accept", "last-event-id"] as const;
const RETURN_HEADERS = ["content-type", "location", "cache-control"] as const;

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  const url = `${UPSTREAM}/${path.join("/")}${req.nextUrl.search}`;
  const headers = new Headers();
  for (const name of FORWARD_HEADERS) {
    const v = req.headers.get(name);
    if (v) headers.set(name, v);
  }
  let upstream: Response;
  try {
    upstream = await fetch(
      url,
      {
        method: req.method,
        headers,
        // req.body is the raw stream: multipart uploads pass through untouched.
        body: req.method === "GET" || req.method === "HEAD" ? undefined : req.body,
        // SSE threads stay open past short timeouts; no redirect following here —
        // the browser follows the /download 302 itself from the returned Location.
        redirect: "manual",
        // Required by undici when body is a ReadableStream (all non-GET proxy traffic).
        duplex: "half",
        // DOM RequestInit has no `duplex`; undici requires it for stream bodies.
      } as RequestInit & { duplex: "half" },
    );
  } catch {
    return Response.json(
      { error: { code: "UPSTREAM_UNREACHABLE", message: `Backend unreachable at ${UPSTREAM}. Is 'make api' running?` } },
      { status: 502 },
    );
  }
  const out = new Headers();
  for (const name of RETURN_HEADERS) {
    const v = upstream.headers.get(name);
    if (v) out.set(name, v);
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export async function GET(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxy(req, ctx);
}
export async function POST(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxy(req, ctx);
}
export async function PATCH(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxy(req, ctx);
}
export async function DELETE(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return proxy(req, ctx);
}
