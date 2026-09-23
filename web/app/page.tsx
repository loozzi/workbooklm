"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight, Plus } from "lucide-react";
import { useApi } from "@/lib/use-api";
import type { Notebook, NotebookListItem, Page } from "@/lib/types";
import { NotebookDialog } from "@/components/notebook-dialog";
import { NotebookList } from "@/components/notebook-list";
import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/alert";

const PAGE_SIZE = 12;

export default function Home() {
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<Notebook | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const notebooks = useApi<Page<NotebookListItem>>(`/notebooks?page=${page}&page_size=${PAGE_SIZE}`);
  const data = notebooks.data;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const error = actionError ?? notebooks.error;

  return (
    <main className="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Notebooks</h1>
          <p className="mt-1 text-sm text-muted">
            {data ? `${data.total} notebook${data.total === 1 ? "" : "s"}` : "Loading…"} · upload sources, then ask questions
            grounded in them.
          </p>
        </div>
        <Button onClick={() => setCreating(true)}>
          <Plus className="size-4" /> New notebook
        </Button>
      </div>

      {error && (
        <div className="mt-6">
          <Alert onClose={actionError ? () => setActionError(null) : undefined}>{error}</Alert>
        </div>
      )}

      <div className="mt-6">
        <NotebookList
          items={data?.items}
          onCreate={() => setCreating(true)}
          onEdit={setEditing}
          onDeleted={(id) => {
            notebooks.mutate((d) => ({ ...d, items: d.items.filter((n) => n.id !== id), total: d.total - 1 }));
            notebooks.reload();
          }}
          onError={setActionError}
        />
      </div>

      {data && pages > 1 && (
        <div className="mt-6 flex items-center justify-center gap-3 text-sm text-muted">
          <Button variant="secondary" size="icon" disabled={!data.has_previous} onClick={() => setPage((p) => p - 1)} aria-label="Previous page">
            <ChevronLeft className="size-4" />
          </Button>
          <span>
            Page {data.page} of {pages}
          </span>
          <Button variant="secondary" size="icon" disabled={!data.has_next} onClick={() => setPage((p) => p + 1)} aria-label="Next page">
            <ChevronRight className="size-4" />
          </Button>
        </div>
      )}

      <NotebookDialog
        open={creating}
        onClose={() => setCreating(false)}
        onSaved={() => {
          setCreating(false);
          setPage(1);
          notebooks.reload();
        }}
      />
      <NotebookDialog
        open={editing !== null}
        notebook={editing ?? undefined}
        onClose={() => setEditing(null)}
        onSaved={(nb) => {
          setEditing(null);
          // Merged, not replaced: the PATCH reply is a plain Notebook, without the
          // list's last_active_at. An edit is not activity, so the order stays put.
          notebooks.mutate((d) => ({ ...d, items: d.items.map((n) => (n.id === nb.id ? { ...n, ...nb } : n)) }));
        }}
      />
    </main>
  );
}
