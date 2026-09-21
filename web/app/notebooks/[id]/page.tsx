"use client";

import { use, useEffect, useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch } from "@/lib/api";
import type { Notebook } from "@/lib/types";
import { SourceUploadForm } from "@/components/source-upload-form";
import { SourceAddUrlForm } from "@/components/source-add-url-form";
import { SourceTable } from "@/components/source-table";
import { ChatPanel } from "@/components/chat-panel";
import { Button } from "@/components/ui/button";

export default function NotebookDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { token } = useToken();
  const [tab, setTab] = useState<"sources" | "chat">("sources");
  const [notebook, setNotebook] = useState<Notebook | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    apiFetch<Notebook>(`/notebooks/${id}`, { token }).then(setNotebook).catch(() => setNotebook(null));
  }, [id, token]);

  return (
    <div className="flex flex-col gap-4">
      <h1 className="text-xl font-bold">{notebook ? notebook.name : id}</h1>
      <div className="flex gap-2">
        <Button variant={tab === "sources" ? "primary" : "ghost"} onClick={() => setTab("sources")}>Sources</Button>
        <Button variant={tab === "chat" ? "primary" : "ghost"} onClick={() => setTab("chat")}>Chat</Button>
      </div>
      {tab === "sources" && (
        <div className="flex flex-col gap-4">
          <SourceUploadForm notebookId={id} onUploaded={() => setRefreshKey((k) => k + 1)} />
          <SourceAddUrlForm notebookId={id} onUploaded={() => setRefreshKey((k) => k + 1)} />
          <SourceTable notebookId={id} refreshKey={refreshKey} />
        </div>
      )}
      {tab === "chat" && <ChatPanel notebookId={id} />}
    </div>
  );
}
