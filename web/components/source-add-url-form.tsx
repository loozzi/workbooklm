"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";

export function SourceAddUrlForm({ notebookId, onUploaded }: { notebookId: string; onUploaded: () => void }) {
  const { token } = useToken();
  const [url, setUrl] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);

  async function submit() {
    if (!url.trim()) return;
    setMsg(null);
    setIsError(false);
    try {
      const res = await apiFetch<{ source_id: string; status: string }>(`/notebooks/${notebookId}/add-url`, {
        token,
        method: "POST",
        json: { url: url.trim() },
      });
      setMsg(`accepted: ${res.source_id} (${res.status})`);
      setUrl("");
      onUploaded();
    } catch (e) {
      setIsError(true);
      if (e instanceof ApiError && e.status === 404) {
        setMsg("ADD_URL_UNSUPPORTED: backend has no POST /notebooks/{id}/add-url yet (HTTP 404)");
      } else {
        setMsg(e instanceof ApiError ? `${e.code}: ${e.message}` : "Unknown error");
      }
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input
        className="w-96"
        placeholder="https://example.com/article"
        value={url}
        onChange={(e) => setUrl(e.target.value)}
      />
      <Button onClick={submit} disabled={!url.trim()}>Add URL</Button>
      {msg && <Badge tone={isError ? "bad" : "ok"}>{msg}</Badge>}
    </div>
  );
}
