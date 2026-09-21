"use client";

import { useCallback, useSyncExternalStore } from "react";

// Which answer thread a chat session is waiting on, so a reload (or coming back
// to the session later) reopens the thread instead of reading the unanswered
// question as a failed run. The run itself never depended on the page — it
// writes to Redis whether or not anyone reads (D35) — only the id was lost.
//
// One key per session rather than one map: two tabs asking in two sessions then
// never overwrite each other's entry.
const PREFIX = "workbooklm.thread.";

// Storage blocked (private mode): the entry lives for this page only, which is
// what the app did before this store existed.
const memory = new Map<string, string>();
const listeners = new Set<() => void>();

function subscribe(cb: () => void) {
  listeners.add(cb);
  window.addEventListener("storage", cb); // another tab started or finished a thread
  return () => {
    listeners.delete(cb);
    window.removeEventListener("storage", cb);
  };
}

function read(sessionId: string): string | null {
  try {
    return localStorage.getItem(PREFIX + sessionId);
  } catch {
    return memory.get(sessionId) ?? null;
  }
}

function write(sessionId: string, threadId: string | null) {
  if (threadId === null) memory.delete(sessionId);
  else memory.set(sessionId, threadId);
  try {
    if (threadId === null) localStorage.removeItem(PREFIX + sessionId);
    else localStorage.setItem(PREFIX + sessionId, threadId);
  } catch {
    // storage blocked: `memory` above still has it
  }
  listeners.forEach((cb) => cb());
}

export function rememberThread(sessionId: string, threadId: string) {
  write(sessionId, threadId);
}

/**
 * Drop a session's thread — only if it is still `threadId` when given, so the
 * end of an old run cannot erase the thread of the question asked after it.
 */
export function forgetThread(sessionId: string, threadId?: string) {
  if (threadId !== undefined && read(sessionId) !== threadId) return;
  write(sessionId, null);
}

/** The stored thread for a session; null on the server and during hydration. */
export function useStoredThread(sessionId: string | null): string | null {
  const snapshot = useCallback(() => (sessionId ? read(sessionId) : null), [sessionId]);
  return useSyncExternalStore(subscribe, snapshot, () => null);
}
