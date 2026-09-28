"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";

export interface WireCitation {
  index: number;
  claim: string;
  source_chunk_ids: string[];
  source_ids: string[];
  confidence: number;
  verified: boolean;
  // True until a scored `citation` with the same `index` arrives: `verified: false`
  // then means "not scored yet", not "below the threshold".
  pending: boolean;
}

// One agent tool call, merged from its `tool` events by `id`: `running` first
// (possibly twice — the second adds `input`), then `done` or `error` with `output`.
export interface ToolCall {
  id: string;
  name: string;
  state: "running" | "done" | "error";
  input?: Record<string, unknown>;
  output?: {
    hits?: number;
    sources?: { index: number; source_id: string; chunk_id: string; text: string }[];
    text?: string;
  };
}

export interface AnsweredPayload {
  session_id: string;
  answer_id: string;
}

export interface DonePayload {
  session_id: string;
  answer_id: string;
  generation_time_ms: number;
  model_name: string;
  chunks_used_count: number;
  stopped: boolean;
}

export interface TitlePayload {
  session_id: string;
  title: string;
}

// "finishing": the text is final and saved (`answered`), only citation scores are
// still coming. The answer reads as finished and the composer is free; the thread
// is still open so the scores can land on the chips.
type Phase = "idle" | "streaming" | "finishing" | "done" | "error";

interface ThreadView {
  phase: Phase;
  stage: string;
  text: string;
  citations: WireCitation[];
  tools: ToolCall[];
  // The saved answer, known from `answered` — before `done`. An answer, not a
  // message: a retry writes another attempt at the same question, and this names
  // the attempt.
  answerId: string | null;
  done: DonePayload | null;
  error: string | null;
}

const IDLE: ThreadView = { phase: "idle", stage: "", text: "", citations: [], tools: [], answerId: null, done: null, error: null };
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
  // The thread will never produce an answer: the run reported `error`, or the
  // thread is gone (404 — expired from Redis, or never existed). Not called for a
  // dropped connection: that thread is still running and worth reopening.
  onFailed?: () => void,
) {
  const [attempt, setAttempt] = useState(0);
  const runKey = threadId ? `${threadId}:${attempt}` : null;
  const [state, setState] = useState<ThreadView & { runKey: string | null }>({ ...IDLE, runKey: null });
  const fireDone = useEffectEvent((d: DonePayload) => onDone?.(d));
  const fireTitle = useEffectEvent((t: TitlePayload) => onTitle?.(t));
  const fireFailed = useEffectEvent(() => onFailed?.());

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
        if (res.status === 404) {
          patch(() => ({ error: "This answer is no longer available.", phase: "error" }));
          fireFailed();
          return;
        }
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
            else if (f.event === "tool") {
              const t = data as ToolCall;
              patch((s) => {
                const i = s.tools.findIndex((x) => x.id === t.id);
                if (i < 0) return { tools: [...s.tools, t] };
                // A late `running` must not undo a finished call.
                const merged = { ...s.tools[i], ...t, state: s.tools[i].state !== "running" ? s.tools[i].state : t.state };
                return { tools: s.tools.map((x, j) => (j === i ? merged : x)) };
              });
            } else if (f.event === "token") patch((s) => ({ text: s.text + String(data.text ?? "") }));
            else if (f.event === "citation") {
              // One per marker: the scored copy replaces the pending one, and a
              // replay after Retry re-sends both.
              const c = data as WireCitation;
              patch((s) => ({ citations: [...s.citations.filter((x) => x.index !== c.index), c] }));
            } else if (f.event === "answered") {
              patch(() => ({ phase: "finishing", answerId: (data as AnsweredPayload).answer_id }));
            } else if (f.event === "title") {
              // Once per session, just before `done` on its first question (D37).
              fireTitle(data as TitlePayload);
            } else if (f.event === "done") {
              patch(() => ({ done: data as DonePayload, answerId: (data as DonePayload).answer_id, phase: "done" }));
              fireDone(data as DonePayload);
              return;
            } else if (f.event === "error") {
              patch(() => ({ error: String(data.message ?? "unknown error"), phase: "error" }));
              fireFailed();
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
