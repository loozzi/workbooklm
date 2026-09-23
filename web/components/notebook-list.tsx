"use client";

import Link from "next/link";
import { BookOpen, Pencil, Plus, Trash } from "lucide-react";
import { useToken } from "@/lib/token-store";
import { apiFetch, describeError } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import type { Notebook, NotebookListItem } from "@/lib/types";
import { ConfirmPopover } from "@/components/ui/confirm-popover";

export function NotebookList({
  items,
  onCreate,
  onEdit,
  onDeleted,
  onError,
}: {
  items: NotebookListItem[] | undefined;
  onCreate: () => void;
  onEdit: (nb: Notebook) => void;
  onDeleted: (id: string) => void;
  onError: (msg: string) => void;
}) {
  const { token } = useToken();

  async function remove(nb: Notebook) {
    try {
      await apiFetch<void>(`/notebooks/${nb.id}`, { token, method: "DELETE" });
      onDeleted(nb.id);
    } catch (e) {
      onError(describeError(e));
    }
  }

  if (!items) {
    return (
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {Array.from({ length: 3 }, (_, i) => (
          <div key={i} className="h-36 animate-pulse rounded-xl border border-line bg-surface" />
        ))}
      </div>
    );
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      <button
        type="button"
        onClick={onCreate}
        className="flex h-36 flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-line text-sm text-muted transition hover:border-accent hover:bg-accent-soft hover:text-accent"
      >
        <Plus className="size-5" />
        {items.length === 0 ? "Create your first notebook" : "New notebook"}
      </button>
      {items.map((nb) => (
        <div
          key={nb.id}
          className="group relative flex h-36 flex-col rounded-xl border border-line bg-surface p-4 transition hover:border-accent/50 hover:shadow-md"
        >
          <div className="flex items-start gap-3">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent">
              <BookOpen className="size-4" />
            </span>
            <div className="min-w-0 flex-1 pr-14">
              {/* The stretched ::after makes the whole card the link target
                  while the edit and delete buttons above it stay independently clickable. */}
              <Link href={`/notebooks/${nb.id}`} className="line-clamp-2 font-medium leading-snug after:absolute after:inset-0 after:content-['']">
                {nb.name}
              </Link>
            </div>
          </div>
          <p className="mt-2 line-clamp-2 text-sm text-muted">{nb.description || "No description"}</p>
          {/* The time the list is sorted by, so the order explains itself. */}
          <p className="mt-auto text-xs text-muted">Last active {timeAgo(nb.last_active_at)}</p>
          <div className="absolute top-3 right-3 z-10 flex opacity-0 transition group-focus-within:opacity-100 group-hover:opacity-100">
            <button
              type="button"
              onClick={() => onEdit(nb)}
              className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-text"
              aria-label={`Edit ${nb.name}`}
              title="Edit name and description"
            >
              <Pencil className="size-4" />
            </button>
            <ConfirmPopover message={`Delete "${nb.name}" and all of its sources and chats?`} onConfirm={() => remove(nb)}>
              {(open) => (
                <button
                  type="button"
                  onClick={open}
                  className="rounded-md p-1.5 text-muted hover:bg-bad-soft hover:text-bad"
                  aria-label={`Delete ${nb.name}`}
                  title="Delete"
                >
                  <Trash className="size-4" />
                </button>
              )}
            </ConfirmPopover>
          </div>
        </div>
      ))}
    </div>
  );
}
