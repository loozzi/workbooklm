"use client";

import { useCallback, useEffect, useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import type { AskResponse, ChatMessage, ChatSession, Page } from "@/lib/types";
import { useChatThread } from "@/lib/use-chat-thread";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Card, CardBody } from "@/components/ui/card";

export function ChatPanel({ notebookId }: { notebookId: string }) {
  const { token } = useToken();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const stream = useChatThread(threadId, token);

  const loadSessions = useCallback(async () => {
    try {
      const res = await apiFetch<Page<ChatSession>>(`/notebooks/${notebookId}/chat/sessions?page=1&page_size=20`, { token });
      setSessions(res.items);
      if (!sessionId && res.items.length > 0) setSessionId(res.items[0].id);
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }, [notebookId, token, sessionId]);

  const loadHistory = useCallback(async (sid: string) => {
    try {
      const res = await apiFetch<Page<ChatMessage>>(`/chat/sessions/${sid}/messages`, { token });
      setHistory(res.items);
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }, [token]);

  useEffect(() => {
    loadSessions();
  }, [loadSessions]);

  useEffect(() => {
    if (sessionId) loadHistory(sessionId);
  }, [sessionId, loadHistory]);

  // When the stream finishes, refresh history so the persisted answer (with
  // message id + DB citations) replaces the live bubble.
  useEffect(() => {
    if (stream.phase === "done" && sessionId) loadHistory(sessionId);
  }, [stream.phase, sessionId, loadHistory]);

  async function newSession() {
    try {
      const s = await apiFetch<ChatSession>(`/notebooks/${notebookId}/chat/sessions`, {
        token, method: "POST", json: { title: null },
      });
      setSessions((prev) => [s, ...prev]);
      setSessionId(s.id);
      setHistory([]);
      setThreadId(null);
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }

  async function ask() {
    if (!question.trim()) return;
    setError(null);
    setThreadId(null);
    try {
      const res = await apiFetch<AskResponse>(`/notebooks/${notebookId}/chat`, {
        token, method: "POST", json: { message: question.trim(), session_id: sessionId },
      });
      setSessionId(res.session_id);
      setThreadId(res.thread_id);
      setQuestion("");
      loadHistory(res.session_id); // show the question immediately (backend commits it first)
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }

  async function stop() {
    if (!threadId) return;
    try {
      await apiFetch<void>(`/chat/threads/${threadId}`, { token, method: "DELETE" });
    } catch (e) {
      if (e instanceof ApiError && e.code === "AUTH_TOKEN_EXPIRED") {
        setError(`${e.code}: ${e.message} — refresh your token in the token bar and retry.`);
      } else if (e instanceof ApiError && e.code === "AUTH_INVALID_TOKEN") {
        setError(`${e.code}: ${e.message} — paste a fresh token in the token bar.`);
      } else {
        setError(e instanceof Error ? (e as ApiError).code ? `${(e as ApiError).code}: ${e.message}` : e.message : "Unknown error");
      }
    }
  }

  return (
    <div className="grid grid-cols-3 gap-4">
      <div className="flex flex-col gap-2">
        <Button onClick={newSession}>New session</Button>
        {sessions.map((s) => (
          <button
            key={s.id}
            onClick={() => { setSessionId(s.id); setThreadId(null); }}
            className={`rounded-md border p-2 text-left text-sm ${s.id === sessionId ? "border-zinc-900" : "border-zinc-200"}`}
          >
            {s.title ?? "(untitled)"}
          </button>
        ))}
      </div>
      <div className="col-span-2 flex flex-col gap-2">
        {error && <Badge tone="bad">{error}</Badge>}
        <Card>
          <CardBody>
            <div className="flex max-h-96 flex-col gap-3 overflow-y-auto">
              {history.map((m) => (
                <div key={m.id} className={m.role === "user" ? "text-right" : "text-left"}>
                  <p className="text-sm"><strong>{m.role}:</strong> {m.content}</p>
                  {m.citations.map((c) => (
                    <p key={c.ordinal} className="text-xs text-zinc-500">
                      [{c.ordinal}] {c.claim} {c.verified ? "✓" : "unverified"} ({c.confidence})
                    </p>
                  ))}
                  {m.stopped && <Badge tone="warn">stopped early</Badge>}
                </div>
              ))}
              {stream.phase === "streaming" && (
                <div className="text-left">
                  <p className="text-xs text-zinc-500">{stream.status || "answering…"} <Button variant="ghost" onClick={stop}>Stop</Button></p>
                  <p className="whitespace-pre-wrap text-sm">{stream.text}</p>
                  {stream.citations.map((c) => (
                    <p key={c.index} className="text-xs text-zinc-500">
                      [{c.index}] {c.claim} {c.verified ? "✓" : "unverified"}
                    </p>
                  ))}
                </div>
              )}
              {stream.phase === "error" && (
                <div className="flex items-center gap-2">
                  <Badge tone="bad">{stream.error}</Badge>
                  <Button variant="ghost" onClick={stream.retry}>Retry</Button>
                </div>
              )}
              {stream.done && (
                <p className="text-xs text-zinc-500">
                  done in {stream.done.generation_time_ms} ms · {stream.done.chunks_used_count} chunks · {stream.done.model_name}
                  {stream.done.stopped ? " · stopped" : ""}
                </p>
              )}
            </div>
          </CardBody>
        </Card>
        <div className="flex gap-2">
          <Input
            placeholder="Ask a question…"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") ask(); }}
          />
          <Button onClick={ask} disabled={!question.trim() || stream.phase === "streaming"}>Ask</Button>
        </div>
      </div>
    </div>
  );
}
