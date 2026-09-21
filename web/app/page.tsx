"use client";

import { useCallback, useEffect, useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import type { Notebook, Page } from "@/lib/types";
import { NotebookCreateDialog } from "@/components/notebook-create-dialog";
import { NotebookList } from "@/components/notebook-list";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

const PAGE_SIZE = 10;

export default function Home() {
  const { token } = useToken();
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Page<Notebook> | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await apiFetch<Page<Notebook>>(`/notebooks?page=${page}&page_size=${PAGE_SIZE}`, { token });
      setData(res);
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }, [token, page]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-bold">Notebooks</h1>
        <NotebookCreateDialog
          onCreated={() => {
            setPage(1);
            load();
          }}
        />
      </div>
      {error && <Badge tone="bad">{error}</Badge>}
      {data && (
        <>
          <NotebookList
            items={data.items}
            onDeleted={(id) => setData({ ...data, items: data.items.filter((n) => n.id !== id), total: data.total - 1 })}
            onError={setError}
          />
          <div className="flex items-center gap-2 text-sm">
            <Button variant="ghost" disabled={!data.has_previous} onClick={() => setPage((p) => p - 1)}>Prev</Button>
            <span>page {data.page} / {Math.max(1, Math.ceil(data.total / data.page_size))} ({data.total})</span>
            <Button variant="ghost" disabled={!data.has_next} onClick={() => setPage((p) => p + 1)}>Next</Button>
          </div>
        </>
      )}
    </div>
  );
}
