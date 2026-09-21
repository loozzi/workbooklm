"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import type { Notebook } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export function NotebookCreateDialog({ onCreated }: { onCreated: (nb: Notebook) => void }) {
  const { token } = useToken();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    setError(null);
    try {
      const nb = await apiFetch<Notebook>("/notebooks", {
        token,
        method: "POST",
        json: { name, description: description || null },
      });
      setOpen(false);
      setName("");
      setDescription("");
      onCreated(nb);
    } catch (e) {
      setError(e instanceof ApiError ? `${e.code}: ${e.message}` : "Unknown error");
    }
  }

  if (!open) return <Button onClick={() => setOpen(true)}>New notebook</Button>;
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-zinc-200 bg-white p-4">
      <Input placeholder="Name (required)" value={name} onChange={(e) => setName(e.target.value)} />
      <Input placeholder="Description (optional)" value={description} onChange={(e) => setDescription(e.target.value)} />
      {error && <p className="text-sm text-red-600">{error}</p>}
      <div className="flex gap-2">
        <Button onClick={submit} disabled={!name.trim()}>Create</Button>
        <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
      </div>
    </div>
  );
}
