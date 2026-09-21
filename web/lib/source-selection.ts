"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";
import type { Source } from "@/lib/types";

// Which sources of a notebook are ticked for answering. Stored as the *unticked*
// ids, not the ticked ones: a source uploaded later is then in by default, the way
// every source was before the checkboxes existed, instead of silently left out of
// answers until someone notices and ticks it.
//
// Browser-only on purpose. The API takes the subset per question (`source_ids` on
// POST /notebooks/{id}/chat) and stores nothing, so there is no server state for
// two tabs or two devices to disagree about — only this viewer's preference.
const PREFIX = "workbooklm.excluded-sources.";

// Storage blocked (private mode): the selection lives for this page only.
const memory = new Map<string, string>();
const listeners = new Set<() => void>();

function subscribe(cb: () => void) {
  listeners.add(cb);
  window.addEventListener("storage", cb); // ticked in another tab
  return () => {
    listeners.delete(cb);
    window.removeEventListener("storage", cb);
  };
}

// The raw string, not the parsed array: useSyncExternalStore compares snapshots
// with Object.is, and a fresh array per read would re-render forever.
function read(notebookId: string): string {
  try {
    return localStorage.getItem(PREFIX + notebookId) ?? "";
  } catch {
    return memory.get(notebookId) ?? "";
  }
}

function write(notebookId: string, excluded: string[]) {
  const value = excluded.length ? JSON.stringify(excluded) : "";
  if (value) memory.set(notebookId, value);
  else memory.delete(notebookId);
  try {
    if (value) localStorage.setItem(PREFIX + notebookId, value);
    else localStorage.removeItem(PREFIX + notebookId);
  } catch {
    // storage blocked: `memory` above still has it
  }
  listeners.forEach((cb) => cb());
}

function parse(raw: string): Set<string> {
  if (!raw) return new Set();
  try {
    const ids: unknown = JSON.parse(raw);
    return new Set(Array.isArray(ids) ? ids.filter((id): id is string => typeof id === "string") : []);
  } catch {
    return new Set(); // a corrupt entry falls back to "everything ticked"
  }
}

export interface SourceSelection {
  isSelected: (sourceId: string) => boolean;
  toggle: (sourceId: string) => void;
  setAll: (selected: boolean) => void;
  selectedCount: number;
  total: number;
  /** What to send as `source_ids`: null = every source (the API default). */
  sourceIds: string[] | null;
}

export function useSourceSelection(notebookId: string, sources: Source[] | undefined): SourceSelection {
  const snapshot = useCallback(() => read(notebookId), [notebookId]);
  // "" on the server and during hydration: everything ticked, which is also what
  // a notebook nobody has unticked anything in looks like.
  const raw = useSyncExternalStore(subscribe, snapshot, () => "");
  const excluded = useMemo(() => parse(raw), [raw]);

  const ids = useMemo(() => (sources ?? []).map((s) => s.id), [sources]);
  const selected = useMemo(() => ids.filter((id) => !excluded.has(id)), [ids, excluded]);

  // Every write keeps only ids that still exist, so a deleted source's id does
  // not linger in storage for as long as the notebook does.
  const toggle = useCallback(
    (sourceId: string) => {
      const next = ids.filter((id) => (id === sourceId ? !excluded.has(id) : excluded.has(id)));
      write(notebookId, next);
    },
    [notebookId, ids, excluded],
  );
  const setAll = useCallback((on: boolean) => write(notebookId, on ? [] : ids), [notebookId, ids]);

  return {
    isSelected: (sourceId) => !excluded.has(sourceId),
    toggle,
    setAll,
    selectedCount: selected.length,
    total: ids.length,
    // Nothing unticked is "all", sent as null rather than as the full list: a
    // source that finishes uploading between this render and the request is then
    // still searched.
    sourceIds: selected.length === ids.length ? null : selected,
  };
}
