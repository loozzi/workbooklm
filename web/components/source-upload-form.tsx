"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

export function SourceUploadForm({ notebookId, onUploaded }: { notebookId: string; onUploaded: () => void }) {
  const { token } = useToken();
  const [file, setFile] = useState<File | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);

  async function submit() {
    if (!file) return;
    setMsg(null);
    setIsError(false);
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await apiFetch<{ source_id: string; status: string }>(`/notebooks/${notebookId}/sources`, {
        token,
        method: "POST",
        form,
      });
      setMsg(`accepted: ${res.source_id} (${res.status})`);
      setFile(null);
      onUploaded();
    } catch (e) {
      setIsError(true);
      setMsg(e instanceof ApiError ? `${e.code}: ${e.message}` : "Unknown error");
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        type="file"
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
        className="text-sm"
      />
      <Button onClick={submit} disabled={!file}>Upload</Button>
      {msg && <Badge tone={isError ? "bad" : "ok"}>{msg}</Badge>}
    </div>
  );
}
