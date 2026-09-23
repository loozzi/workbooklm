"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { formatCost, formatCount } from "@/lib/format";
import { useState } from "react";
import { useApi } from "@/lib/use-api";
import type { NotebookUsageReport, OperationUsage, UsageFigures } from "@/lib/types";
import { Alert } from "@/components/ui/alert";

// The pipeline steps the ledger names (`Operation` in services/llm/schemas.py),
// in words. An operation not listed here shows under its own name.
const OPERATION_LABEL: Record<string, string> = {
  generate: "Answer generation",
  condense_query: "Follow-up condensing",
  hyde: "HyDE rewrite",
  query_rewrite: "Query rewrite",
  multi_query: "Multi-query rewrite",
  title: "Chat titles",
  summarize: "Summaries",
  embed_query: "Query embedding",
  embed_verify: "Citation check embedding",
  embed_documents: "Source embedding",
};

export type Range = "7d" | "30d" | "all";

const RANGES: { value: Range; label: string }[] = [
  { value: "7d", label: "7 days" },
  { value: "30d", label: "30 days" },
  { value: "all", label: "All time" },
];

// The `since` for a range, fixed at the moment it is picked: computed during
// render it would change every time and refetch in a loop.
export function sinceFor(range: Range): string | null {
  if (range === "all") return null;
  const days = range === "7d" ? 7 : 30;
  return new Date(Date.now() - days * 86_400_000).toISOString();
}

export function withSince(path: string, since: string | null): string {
  return since ? `${path}?since=${encodeURIComponent(since)}` : path;
}

export function RangePicker({ value, onChange }: { value: Range; onChange: (r: Range) => void }) {
  return (
    <div className="flex rounded-lg bg-surface-2 p-0.5" role="tablist" aria-label="Period">
      {RANGES.map((r) => (
        <button
          key={r.value}
          type="button"
          role="tab"
          aria-selected={value === r.value}
          onClick={() => onChange(r.value)}
          className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${value === r.value ? "bg-surface text-text shadow-sm" : "text-muted hover:text-text"}`}
        >
          {r.label}
        </button>
      ))}
    </div>
  );
}

export function TotalsCards({ totals }: { totals: UsageFigures | undefined }) {
  const cards: { label: string; value: string; hint?: string }[] = totals
    ? [
        {
          label: "Cost",
          value: (totals.unpriced_calls ? "≥ " : "") + formatCost(totals.cost_usd),
          hint: totals.unpriced_calls ? `${totals.unpriced_calls} call(s) on a model with no price` : undefined,
        },
        { label: "LLM calls", value: formatCount(totals.calls) },
        { label: "Input tokens", value: formatCount(totals.input_tokens) },
        { label: "Output tokens", value: formatCount(totals.output_tokens) },
      ]
    : [];
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {totals
        ? cards.map((c) => (
            <div key={c.label} className="rounded-xl border border-line bg-surface px-4 py-3">
              <p className="text-xs font-medium text-muted">{c.label}</p>
              <p className="mt-1 text-2xl font-semibold tracking-tight tabular-nums">{c.value}</p>
              {c.hint && <p className="mt-0.5 text-xs text-warn">{c.hint}</p>}
            </div>
          ))
        : [0, 1, 2, 3].map((i) => <div key={i} className="h-[4.75rem] animate-pulse rounded-xl border border-line bg-surface" />)}
    </div>
  );
}

export interface UsageRow {
  key: string;
  label: ReactNode;
  href?: string;
  onSelect?: () => void; // in place of `href` where the row acts on this page (the modal)
  // The "Other" bucket: spend whose notebook or chat no longer exists.
  other?: boolean;
  figures: UsageFigures;
}

/**
 * One row per group with its share of the period's cost. Below `sm` the token
 * columns and the bar drop out — the cards above carry the token totals — so the
 * name and the cost fit a phone without scrolling sideways. Rows arrive most
 * expensive first from the API; the bar is relative to the total, so a row's
 * width reads as "this much of the bill".
 */
export function UsageTable({
  title,
  nameHeader,
  rows,
  total,
  empty,
}: {
  title: string;
  nameHeader: string;
  rows: UsageRow[] | undefined;
  total: UsageFigures | undefined;
  empty: string;
}) {
  const totalCost = total ? Number(total.cost_usd) : 0;
  const totalCalls = total?.calls ?? 0;
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-surface">
      <h2 className="border-b border-line px-4 py-3 text-sm font-semibold">{title}</h2>
      {!rows ? (
        <div className="flex flex-col gap-2 p-4">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-8 animate-pulse rounded bg-surface-2" />
          ))}
        </div>
      ) : rows.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-muted">{empty}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted">
                <th className="w-full px-4 py-2 font-medium">{nameHeader}</th>
                <th className="px-3 py-2 text-right font-medium whitespace-nowrap">Calls</th>
                <th className="hidden px-3 py-2 text-right font-medium sm:table-cell">Input</th>
                <th className="hidden px-3 py-2 text-right font-medium sm:table-cell">Output</th>
                <th className="px-4 py-2 text-right font-medium sm:w-40">Cost</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((r) => {
                const cost = Number(r.figures.cost_usd);
                // By calls when nothing was priced, so a free model still shows its share.
                const share = totalCost > 0 ? cost / totalCost : totalCalls > 0 ? r.figures.calls / totalCalls : 0;
                return (
                  <tr key={r.key} className={r.href || r.onSelect ? "hover:bg-surface-2/60" : ""}>
                    <td className="max-w-0 px-4 py-2.5">
                      {r.href ? (
                        <Link href={r.href} className="block truncate font-medium hover:text-accent">
                          {r.label}
                        </Link>
                      ) : r.onSelect ? (
                        <button type="button" onClick={r.onSelect} className="block w-full truncate text-left font-medium hover:text-accent">
                          {r.label}
                        </button>
                      ) : (
                        <span className={`block truncate ${r.other ? "text-muted italic" : "font-medium"}`}>{r.label}</span>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-right tabular-nums">{formatCount(r.figures.calls)}</td>
                    <td className="hidden px-3 py-2.5 text-right text-muted tabular-nums sm:table-cell">{formatCount(r.figures.input_tokens)}</td>
                    <td className="hidden px-3 py-2.5 text-right text-muted tabular-nums sm:table-cell">{formatCount(r.figures.output_tokens)}</td>
                    <td className="px-4 py-2.5">
                      <div className="flex items-center justify-end gap-2">
                        <div className="hidden h-1.5 w-16 overflow-hidden rounded-full bg-surface-2 sm:block" aria-hidden>
                          <div className={`h-full rounded-full ${r.other ? "bg-muted" : "bg-accent"}`} style={{ width: `${Math.round(share * 100)}%` }} />
                        </div>
                        <span className="text-right font-medium whitespace-nowrap tabular-nums sm:w-20">
                          {r.figures.unpriced_calls ? "≥ " : ""}
                          {formatCost(r.figures.cost_usd)}
                        </span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function operationRows(ops: OperationUsage[] | undefined): UsageRow[] | undefined {
  return ops?.map((o) => ({ key: o.operation, label: OPERATION_LABEL[o.operation] ?? o.operation, figures: o }));
}

export function WindowNote({ since, until }: { since?: string; until?: string }) {
  if (!since || !until) return <span />;
  const fmt = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  return (
    <p className="text-xs text-muted">
      {fmt(since)} – {fmt(until)}
    </p>
  );
}

/**
 * One notebook's spend by chat and by step (GET /notebooks/{id}/usage), shared by
 * the `/usage/{id}` page and the notebook's usage modal. Calls with no chat left
 * to name — deleted, or older than the ledger's session link with its message
 * gone — are one "Other" row. `chatRow` decides what a chat row does: a link on
 * the page, "open this chat" in the modal.
 */
export function NotebookUsageReportView({
  notebookId,
  chatRow,
}: {
  notebookId: string;
  chatRow: (sessionId: string) => Pick<UsageRow, "href" | "onSelect">;
}) {
  const [range, setRange] = useState<Range>("30d");
  const [since, setSince] = useState<string | null>(() => sinceFor("30d"));
  const report = useApi<NotebookUsageReport>(withSince(`/notebooks/${notebookId}/usage`, since));
  const data = report.data;

  const sessions = data?.by_session.map((s) =>
    s.session_id
      ? { key: s.session_id, label: s.title ?? "Untitled chat", ...chatRow(s.session_id), figures: s }
      : { key: "other", label: "Other — deleted chats, unlinked calls", other: true, figures: s },
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <WindowNote since={data?.window.since} until={data?.window.until} />
        <RangePicker
          value={range}
          onChange={(r) => {
            setRange(r);
            setSince(sinceFor(r));
          }}
        />
      </div>
      {report.error && <Alert>{report.error}</Alert>}
      <TotalsCards totals={data?.totals} />
      <UsageTable title="By chat" nameHeader="Chat" rows={sessions} total={data?.totals} empty="No LLM calls in this period." />
      <UsageTable
        title="By pipeline step"
        nameHeader="Step"
        rows={operationRows(data?.by_operation)}
        total={data?.totals}
        empty="No LLM calls in this period."
      />
    </div>
  );
}
