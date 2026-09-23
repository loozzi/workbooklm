import type { Source } from "@/lib/types";

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

export function timeAgo(iso: string, now: number = Date.now()): string {
  const s = Math.round((new Date(iso).getTime() - now) / 1000);
  const abs = Math.abs(s);
  if (abs < 60) return rtf.format(s, "second");
  if (abs < 3600) return rtf.format(Math.round(s / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(s / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(Math.round(s / 86400), "day");
  return new Date(iso).toLocaleDateString();
}

const fullDate = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });

/** "Sep 23, 2026, 9:49 AM" — the exact time behind a `timeAgo`, for its tooltip. */
export function formatDateTime(iso: string): string {
  return fullDate.format(new Date(iso));
}

// A web source is named by the page's own title once the worker has fetched it.
// Until then (or for a page with no title) its filename is the URL; show the
// host + path, not the scheme.
export function displayName(source: Pick<Source, "filename" | "source_type" | "title">): string {
  if (source.title) return source.title;
  const { filename } = source;
  if (source.source_type !== "web") return filename;
  try {
    const u = new URL(filename);
    return `${u.host}${u.pathname === "/" ? "" : u.pathname}`;
  } catch {
    return filename;
  }
}

// Spend is usually cents or less per notebook, so a fixed two decimals would show
// most of it as $0.00. Keep four significant digits below a dollar instead.
export function formatCost(usd: string | number): string {
  const n = typeof usd === "string" ? Number(usd) : usd;
  if (!Number.isFinite(n) || n === 0) return "$0";
  if (n >= 1) return `$${n.toFixed(2)}`;
  return `$${n.toPrecision(4).replace(/0+$/, "").replace(/\.$/, "")}`;
}

const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });

export function formatCount(n: number): string {
  return n < 10_000 ? n.toLocaleString("en") : compact.format(n);
}
