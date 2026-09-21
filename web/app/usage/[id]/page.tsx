"use client";

import Link from "next/link";
import { use, useState } from "react";
import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { useApi } from "@/lib/use-api";
import type { Notebook, NotebookUsageReport } from "@/lib/types";
import { Alert } from "@/components/ui/alert";
import { RangePicker, TotalsCards, UsageTable, WindowNote, operationRows, sinceFor, withSince, type Range } from "@/components/usage";

/**
 * One notebook's spend by chat (GET /notebooks/{id}/usage). Calls with no chat left
 * to name — the chat was deleted, or the call predates the ledger's session link
 * and its message is gone — are one "Other" row.
 */
export default function NotebookUsagePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [range, setRange] = useState<Range>("30d");
  const [since, setSince] = useState<string | null>(() => sinceFor("30d"));
  const notebook = useApi<Notebook>(`/notebooks/${id}`);
  const report = useApi<NotebookUsageReport>(withSince(`/notebooks/${id}/usage`, since));
  const data = report.data;

  const sessions = data?.by_session.map((s) =>
    s.session_id
      ? { key: s.session_id, label: s.title ?? "Untitled chat", href: `/notebooks/${id}?session=${s.session_id}`, figures: s }
      : { key: "other", label: "Other — deleted chats, unlinked calls", other: true, figures: s },
  );

  return (
    <main className="mx-auto flex w-full max-w-5xl flex-col gap-6 px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <Link href="/usage" className="mb-2 inline-flex items-center gap-1 text-xs font-medium text-muted hover:text-text">
            <ArrowLeft className="size-3.5" /> All usage
          </Link>
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="truncate text-2xl font-semibold tracking-tight">{notebook.data?.name ?? (notebook.error ? "Notebook" : " ")}</h1>
            {notebook.data && (
              <Link
                href={`/notebooks/${id}`}
                className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-1 text-xs font-medium text-accent hover:bg-accent-soft"
              >
                Open <ArrowUpRight className="size-3.5" />
              </Link>
            )}
          </div>
          <p className="mt-1 text-sm text-muted">What each chat in this notebook cost in LLM calls.</p>
          <WindowNote since={data?.window.since} until={data?.window.until} />
        </div>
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

      <UsageTable
        title="By chat"
        nameHeader="Chat"
        rows={sessions}
        total={data?.totals}
        empty="No LLM calls in this period."
      />
      <UsageTable
        title="By pipeline step"
        nameHeader="Step"
        rows={operationRows(data?.by_operation)}
        total={data?.totals}
        empty="No LLM calls in this period."
      />
    </main>
  );
}
