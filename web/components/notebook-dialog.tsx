"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, describeError } from "@/lib/api";
import type { Notebook } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/dialog";
import { Alert } from "@/components/ui/alert";

/**
 * Create a notebook, or — given one — edit its name and description.
 *
 * The form mounts only while the dialog is open, so every opening starts from
 * the notebook as it is now rather than from what was typed and abandoned last
 * time (for an edit that would show a stale name as if it were current).
 */
export function NotebookDialog({
  open,
  notebook,
  onClose,
  onSaved,
}: {
  open: boolean;
  notebook?: Notebook; // absent = create
  onClose: () => void;
  onSaved: (nb: Notebook) => void;
}) {
  return (
    <Dialog open={open} onClose={onClose} title={notebook ? "Edit notebook" : "New notebook"}>
      {open && <NotebookForm notebook={notebook} onClose={onClose} onSaved={onSaved} />}
    </Dialog>
  );
}

function NotebookForm({ notebook, onClose, onSaved }: { notebook?: Notebook; onClose: () => void; onSaved: (nb: Notebook) => void }) {
  const { token } = useToken();
  const [name, setName] = useState(notebook?.name ?? "");
  const [description, setDescription] = useState(notebook?.description ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const next = { name: name.trim(), description: description.trim() || null };
  // PATCH sends only what changed: an absent key means "leave it" to the backend,
  // and an empty description is sent as null, which clears it.
  const changes = notebook
    ? Object.fromEntries(Object.entries(next).filter(([k, v]) => v !== notebook[k as keyof typeof next]))
    : next;
  const unchanged = notebook !== undefined && Object.keys(changes).length === 0;

  async function submit() {
    if (!next.name || busy) return;
    if (unchanged) return onClose();
    setError(null);
    setBusy(true);
    try {
      const nb = await apiFetch<Notebook>(notebook ? `/notebooks/${notebook.id}` : "/notebooks", {
        token,
        method: notebook ? "PATCH" : "POST",
        json: changes,
      });
      onSaved(nb);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <label className="flex flex-col gap-1.5 text-sm font-medium">
        Name
        <Input autoFocus maxLength={255} placeholder="e.g. Vector databases" value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <label className="flex flex-col gap-1.5 text-sm font-medium">
        <span>
          Description <span className="font-normal text-muted">(optional)</span>
        </span>
        <Textarea rows={3} placeholder="What is this notebook about?" value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
      {error && <Alert>{error}</Alert>}
      <div className="mt-1 flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={!next.name || busy}>
          {notebook ? (busy ? "Saving…" : "Save") : busy ? "Creating…" : "Create"}
        </Button>
      </div>
    </form>
  );
}
