"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";

export interface WireCitation {
  index: number;
  claim: string;
  source_chunk_ids: string[];
  source_ids: string[];
  source_id: string | null;
  confidence: number;
  verified: boolean;
}

export interface DonePayload {
  session_id: string;
  message_id: string;
  generation_time_ms: number;
  model_name: string;
  chunks_used_count: number;
  stopped: boolean;
}

export interface TitlePayload {
  session_id: string;
  title: string;
}

type Phase = "idle" | "streaming" | "done" | "error";

interface ThreadView {
  phase: Phase;
  stage: string;
  text: string;
  citations: WireCitation[];
  done: DonePayload | null;
  error: string | null;
}

const IDLE: ThreadView = { phase: "idle", stage: "", text: "", citations: [], done: null, error: null };
const STARTING: ThreadView = { ...IDLE, phase: "streaming" };

function parseFrames(buffer: string): { frames: { id: string; event: string; data: string }[]; rest: string } {
  const frames: { id: string; event: string; data: string }[] = [];
  // sse-starlette/Starlette may emit \r\n; normalise before splitting on blank lines.
  const parts = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = parts.pop() ?? "";
  for (const part of parts) {
    if (!part || part.startsWith(":")) continue; // keep-alive comment
    let id = "", event = "";
    const data: string[] = [];
    for (const line of part.split("\n")) {
      if (line.startsWith("id:")) id = line.slice(3).trim();
      else if (line.startsWith("event:")) event = line.slice(6).trim();
      // SSE joins multi-line data with "\n"; only one optional leading space is stripped.
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (event) frames.push({ id, event, data: data.join("\n") });
  }
  return { frames, rest };
}

/**
 * Read one answer thread over SSE (fetch, not EventSource: EventSource cannot
 * send the Authorization header).
 *
 * State is tagged with the run it belongs to (`thread:attempt`). A new thread,
 * a retry, or `threadId = null` makes the stored state stale, and a stale state
 * reads as STARTING/IDLE — derived, so nothing has to be reset synchronously in
 * the effect, and a finished run's "done" line can no longer leak into the next
 * session.
 */
export function useChatThread(
  threadId: string | null,
  token: string,
  onDone?: (done: DonePayload) => void,
  onTitle?: (title: TitlePayload) => void,
) {
  const [attempt, setAttempt] = useState(0);
  const runKey = threadId ? `${threadId}:${attempt}` : null;
  const [state, setState] = useState<ThreadView & { runKey: string | null }>({ ...IDLE, runKey: null });
  const fireDone = useEffectEvent((d: DonePayload) => onDone?.(d));
  const fireTitle = useEffectEvent((t: TitlePayload) => onTitle?.(t));

  useEffect(() => {
    if (!threadId || !runKey) return;
    const abort = new AbortController();
    const patch = (fn: (s: ThreadView) => Partial<ThreadView>) =>
      setState((prev) => {
        const base = prev.runKey === runKey ? prev : { ...STARTING, runKey };
        return { ...base, ...fn(base) };
      });

    (async () => {
      let lastId = "0";
      try {
        const headers: Record<string, string> = { Accept: "text/event-stream" };
        if (token) headers["Authorization"] = `Bearer ${token}`;
        const res = await fetch(`/api/chat/threads/${threadId}/events`, { headers, signal: abort.signal });
        if (!res.ok || !res.body) throw new Error(`stream failed with status ${res.status}`);
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = "";
        for (;;) {
          const { value, done: readerDone } = await reader.read();
          if (readerDone) break;
          buf += decoder.decode(value, { stream: true });
          const { frames, rest } = parseFrames(buf);
          buf = rest;
          for (const f of frames) {
            if (f.id) lastId = f.id;
            const data = f.data ? JSON.parse(f.data) : {};
            if (f.event === "status") patch(() => ({ stage: String(data.stage ?? "") }));
            else if (f.event === "token") patch((s) => ({ text: s.text + String(data.text ?? "") }));
            else if (f.event === "citation") {
              const c = data as WireCitation;
              // A replay after Retry re-sends citations; keep one per marker.
              patch((s) => ({ citations: [...s.citations.filter((x) => x.index !== c.index), c] }));
            } else if (f.event === "title") {
              // Once per session, just before `done` on its first question (D37).
              fireTitle(data as TitlePayload);
            } else if (f.event === "done") {
              patch(() => ({ done: data as DonePayload, phase: "done" }));
              fireDone(data as DonePayload);
              return;
            } else if (f.event === "error") {
              patch(() => ({ error: String(data.message ?? "unknown error"), phase: "error" }));
              return;
            }
          }
        }
        patch(() => ({ error: `Stream closed before the answer finished (last event ${lastId}).`, phase: "error" }));
      } catch (e) {
        if (abort.signal.aborted) return; // unmount or thread change, not an error
        patch(() => ({ error: e instanceof Error ? e.message : "Unknown error", phase: "error" }));
      }
    })();

    return () => abort.abort();
  }, [threadId, runKey, token]);

  // Retry replays the thread from the start (the backend's default without
  // Last-Event-ID), so the stale-run rule above clears the old text for free.
  const retry = useCallback(() => setAttempt((a) => a + 1), []);
  const view: ThreadView = !runKey ? IDLE : state.runKey === runKey ? state : STARTING;
  return { ...view, retry };
}
