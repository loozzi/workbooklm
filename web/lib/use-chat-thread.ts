"use client";

import { useCallback, useEffect, useRef, useState } from "react";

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

type Phase = "idle" | "streaming" | "done" | "error";

function parseFrames(buffer: string): { frames: { id: string; event: string; data: string }[]; rest: string } {
  const frames: { id: string; event: string; data: string }[] = [];
  const parts = buffer.split("\n\n");
  const rest = parts.pop() ?? "";
  for (const part of parts) {
    if (!part || part.startsWith(":")) continue; // keep-alive comment
    let id = "", event = "", data = "";
    for (const line of part.split("\n")) {
      if (line.startsWith("id:")) id = line.slice(3).trim();
      else if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data += line.slice(5).trim();
    }
    if (event) frames.push({ id, event, data });
  }
  return { frames, rest };
}

export function useChatThread(threadId: string | null, token: string) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [status, setStatus] = useState("");
  const [text, setText] = useState("");
  const [citations, setCitations] = useState<WireCitation[]>([]);
  const [done, setDone] = useState<DonePayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState(0);
  const abortRef = useRef<AbortController | null>(null);

  const retry = useCallback(() => setRetryKey((k) => k + 1), []);

  useEffect(() => {
    if (!threadId) return;
    setPhase("streaming");
    setStatus("");
    setText("");
    setCitations([]);
    setDone(null);
    setError(null);

    const abort = new AbortController();
    abortRef.current = abort;
    let lastId = "0";

    (async () => {
      try {
        const headers: Record<string, string> = { Accept: "text/event-stream" };
        if (token) headers["Authorization"] = `Bearer ${token}`;
        if (lastId !== "0") headers["Last-Event-ID"] = lastId;
        const res = await fetch(`/api/chat/threads/${threadId}/events`, { headers, signal: abort.signal });
        if (!res.ok || !res.body) {
          throw new Error(`stream failed with status ${res.status}`);
        }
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
            if (f.event === "status") setStatus(String(data.stage ?? ""));
            else if (f.event === "token") setText((t) => t + String(data.text ?? ""));
            else if (f.event === "citation") setCitations((c) => [...c, data as WireCitation]);
            else if (f.event === "done") {
              setDone(data as DonePayload);
              setPhase("done");
              return;
            } else if (f.event === "error") {
              setError(String(data.message ?? "unknown error"));
              setPhase("error");
              return;
            }
          }
        }
        // Stream closed without a terminal event — treat as error with reconnect hint.
        setError(`stream closed by server (last event ${lastId}); press Retry to resume from Last-Event-ID`);
        setPhase("error");
      } catch (e) {
        if (abort.signal.aborted) return; // Stop button or unmount, not an error
        setError(e instanceof Error ? e.message : "Unknown error");
        setPhase("error");
      }
    })();

    return () => abort.abort();
  }, [threadId, token, retryKey]);

  useEffect(() => () => abortRef.current?.abort(), []);

  return { phase, status, text, citations, done, error, retryKey, retry };
}
