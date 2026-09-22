"use client";

import Link from "next/link";
import { use } from "react";
import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { useApi } from "@/lib/use-api";
import type { Notebook } from "@/lib/types";
import { NotebookUsageReportView } from "@/components/usage";

// One notebook's usage as a page, reached from the account-wide list. Inside a
// notebook the same report opens as a modal instead (ChatPanel).
export default function NotebookUsagePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const notebook = useApi<Notebook>(`/notebooks/${id}`);

  return (
    <main className="mx-auto flex w-full max-w-5xl flex-col gap-4 px-4 py-8 sm:px-6">
      <div className="min-w-0">
        <Link href="/usage" className="mb-2 inline-flex items-center gap-1 text-xs font-medium text-muted hover:text-text">
          <ArrowLeft className="size-3.5" /> All usage
        </Link>
        <div className="flex min-w-0 items-center gap-2">
          <h1 className="truncate text-2xl font-semibold tracking-tight">{notebook.data?.name ?? (notebook.error ? "Notebook" : "\u00a0")}</h1>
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
      </div>
      <NotebookUsageReportView notebookId={id} chatRow={(sessionId) => ({ href: `/notebooks/${id}?session=${sessionId}` })} />
    </main>
  );
}
