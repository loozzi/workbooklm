"use client";

import { useCallback, useEffect, useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import type { IngestStatusPayload, Page, Source } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

const STATUS_TONE: Record<string, "default" | "ok" | "warn" | "bad"> = {
  pending: "warn",
  processing: "warn",
  processed: "ok",
  failed: "bad",
};

export function SourceTable({ notebookId, refreshKey }: { notebookId: string; refreshKey: number }) {
  const { token } = useToken();
  const [sources, setSources] = useState<Source[]>([]);
  const [inProgress, setInProgress] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [list, status] = await Promise.all([
        apiFetch<Page<Source>>(`/notebooks/${notebookId}/sources?page=1&page_size=50`, { token }),
        apiFetch<IngestStatusPayload>(`/notebooks/${notebookId}/sources/status`, { token }),
      ]);
      setSources(list.items);
      setInProgress(status.in_progress);
      setError(null);
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }, [notebookId, token]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  useEffect(() => {
    if (!inProgress) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [inProgress, load]);

  async function reingest(id: string) {
    try {
      await apiFetch(`/sources/${id}/reingest`, { token, method: "POST" });
      load();
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }

  async function remove(id: string) {
    if (!confirm("Delete this source, its chunks and its files?")) return;
    try {
      await apiFetch<void>(`/sources/${id}`, { token, method: "DELETE" });
      load();
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }

  return (
    <div className="flex flex-col gap-2">
      {error && <Badge tone="bad">{error}</Badge>}
      {inProgress && <Badge tone="warn">ingestion in progress — polling every 2s</Badge>}
      {sources.length === 0 && <p className="text-sm text-zinc-500">No sources yet.</p>}
      {sources.map((s) => (
        <div key={s.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-zinc-200 bg-white p-3">
          <div className="text-sm">
            <span className="font-medium">{s.filename}</span>
            <span className="text-zinc-500"> · {s.source_type} · {(s.file_size_bytes / 1024).toFixed(1)} KB · chunks: {s.chunk_count}</span>
            {s.error_message && <p className="text-red-600">{s.error_message}</p>}
          </div>
          <div className="flex items-center gap-2">
            <Badge tone={STATUS_TONE[s.status] ?? "default"}>{s.status}</Badge>
            <a className="text-sm underline" href={`/api/sources/${s.id}/download`}>download</a>
            <Button variant="ghost" onClick={() => reingest(s.id)}>Re-ingest</Button>
            <Button variant="danger" onClick={() => remove(s.id)}>Delete</Button>
          </div>
        </div>
      ))}
    </div>
  );
}
