"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, describeError } from "@/lib/api";
import type { Notebook } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/dialog";
import { Alert } from "@/components/ui/alert";

export function NotebookCreateDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (nb: Notebook) => void;
}) {
  const { token } = useToken();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!name.trim() || busy) return;
    setError(null);
    setBusy(true);
    try {
      const nb = await apiFetch<Notebook>("/notebooks", {
        token,
        method: "POST",
        json: { name: name.trim(), description: description.trim() || null },
      });
      setName("");
      setDescription("");
      onCreated(nb);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onClose={onClose} title="New notebook">
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <label className="flex flex-col gap-1.5 text-sm font-medium">
          Name
          <Input autoFocus placeholder="e.g. Vector databases" value={name} onChange={(e) => setName(e.target.value)} />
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
          <Button type="submit" disabled={!name.trim() || busy}>
            {busy ? "Creating…" : "Create"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
