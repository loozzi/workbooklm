"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowUp, ChartColumn, Check, ChevronDown, CircleAlert, Copy, Library, LoaderCircle, MessageSquare, Pencil, Plus, RotateCw, Sparkles, Square, Trash } from "lucide-react";
import { useToken } from "@/lib/token-store";
import { AnswerActions, VariantSwitcher } from "@/components/answer-actions";
import { apiFetch, describeError } from "@/lib/api";
import { useApi } from "@/lib/use-api";
import { useChatThread, type ToolCall } from "@/lib/use-chat-thread";
import { useFollowups } from "@/lib/use-followups";
import { forgetThread, rememberThread, useStoredThread } from "@/lib/thread-store";
import { useDismiss } from "@/lib/use-dismiss";
import { fromHistory, fromWire, type CitationView } from "@/lib/citations";
import { displayName, formatDateTime, timeAgo } from "@/lib/format";
import type { AskResponse, ChatMessage, ChatSession, Page, Source, StarterQuestions } from "@/lib/types";
import type { SourceSelection } from "@/lib/source-selection";
import { AnswerMarkdown } from "@/components/answer-markdown";
import { NotebookUsageReportView } from "@/components/usage";
import { Dialog } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { ConfirmPopover } from "@/components/ui/confirm-popover";

const STAGE_LABEL: Record<string, string> = {
  retrieving: "Searching your sources…",
  searching: "Searching your sources…",
  delegating: "Handing off to a helper…",
  generating: "Writing the answer…",
  verifying: "Checking citations…",
};

// `searching`/`delegating` name when a tool started, not when it ended: once every
// call is back, the model is reading the results until `generating` arrives.
function liveStage(stage: string, tools: ToolCall[]): string {
  const toolStage = stage === "searching" || stage === "delegating";
  if (toolStage && tools.length > 0 && tools.every((t) => t.state !== "running")) {
    return "Reading the results…";
  }
  return STAGE_LABEL[stage] ?? "Thinking…";
}

const NO_MESSAGES: ChatMessage[] = [];

/**
 * The chat list and the conversation, as two cells of the notebook page's grid:
 * the list is a sidebar from `lg` up, and below that the header's dropdown is the
 * only way in. Both render from here because they share one piece of state —
 * which session is open — and selecting one also has to drop the thread and the
 * pending question of the one being left.
 */
export function ChatPanel({
  notebookId,
  sources,
  selection,
  visible,
  initialSessionId,
  onShowSource,
  sidebarHeader,
}: {
  notebookId: string;
  sources: Source[] | undefined;
  selection: SourceSelection;
  visible: boolean; // below lg the chat shares the screen with sources as a tab
  initialSessionId?: string; // `?session=` — a link straight to one chat (the usage page)
  onShowSource: (sourceId: string) => void;
  sidebarHeader: ReactNode; // the notebook's name, on the sidebar's header line from lg up
}) {
  const { token } = useToken();
  const sessions = useApi<Page<ChatSession>>(`/notebooks/${notebookId}/chat/sessions?page=1&page_size=50`);
  // undefined = nothing picked yet (follow the newest session); null = a new, unsaved chat.
  const [picked, setPicked] = useState<string | null | undefined>(initialSessionId);
  // Until the session list arrives there is no answer to "which chat?" yet —
  // not "a new chat", which is what treating it as null used to render.
  const listLoaded = sessions.data !== undefined;
  // A `?session=` that is not one of this notebook's chats (deleted since, or
  // another notebook's) falls back to the newest instead of opening a chat that
  // could be read but not asked in. Only the id the page opened with is checked:
  // a chat just created by asking is legitimately missing until the list reloads.
  const staleLink =
    picked !== undefined &&
    picked === initialSessionId &&
    listLoaded &&
    !sessions.data!.has_next &&
    !sessions.data!.items.some((s) => s.id === picked);
  const activeId = picked === undefined || staleLink ? (sessions.data?.items[0]?.id ?? null) : picked;
  const resolving = picked === undefined && !listLoaded;
  // A linked chat waits for the list that vouches for it: fetched at once, a stale
  // link's history 404s and flashes an error before the fallback above kicks in.
  const unverified = picked !== undefined && picked === initialSessionId && !listLoaded;
  // The active branch, in order: `depth` is no sort key, since two branches share it.
  const history = useApi<ChatMessage[]>(
    activeId && !unverified ? `/chat/sessions/${activeId}/messages` : null,
  );
  const all = activeId ? history.data : NO_MESSAGES;

  // The open chat mirrors into `?session=`, so a reload or a shared link lands on
  // it. replaceState rather than a router push: switching chats is not a
  // navigation worth a Back step, and Next's router picks the change up anyway.
  useEffect(() => {
    if (resolving) return;
    const url = new URL(window.location.href);
    if (activeId) url.searchParams.set("session", activeId);
    else url.searchParams.delete("session");
    if (url.href !== window.location.href) window.history.replaceState(null, "", url);
  }, [activeId, resolving]);

  const [usageOpen, setUsageOpen] = useState(false);
  // The thread this tab asked for, else the one the session was left waiting on:
  // a reload, or a switch back to a chat mid-answer, reopens the running answer
  // (the thread replays from its start) instead of reading the question as failed.
  const [askedThread, setThreadId] = useState<string | null>(null);
  const storedThread = useStoredThread(activeId);
  const threadId = askedThread ?? storedThread;
  const [pending, setPending] = useState<{ text: string; afterCount: number } | null>(null);
  // Where the transcript is cut while a retry or an edit runs. Either one part-way
  // up the conversation is about to replace everything after that point, so it is
  // cut there and the new attempt streams in its place — otherwise the old turns sit
  // on screen above a second answer being written at the bottom. A retry keeps its
  // question (`keep`); an edit cuts the question too, and its new text shows as the
  // pending bubble in its place.
  const [cut, setCut] = useState<{ at: string; keep: boolean } | null>(null);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const stream = useChatThread(
    threadId,
    token,
    () => {
      history.reload();
      sessions.reload();
    },
    // Rename in place the moment the event lands, rather than waiting for the
    // session-list refetch that follows `done`.
    ({ session_id, title }) =>
      sessions.mutate((d) => ({ ...d, items: d.items.map((s) => (s.id === session_id ? { ...s, title } : s)) })),
    // A failed or expired thread is not reopened after a reload: the question
    // then reads as "No answer" with Ask again, which is the truth.
    () => {
      if (activeId && threadId) forgetThread(activeId, threadId);
    },
  );

  // Keep the live answer on screen until history has the persisted copy — hiding it
  // on `done` left a blank beat before the reload landed. Read from `all` rather than
  // from the cut list below: the new attempt lands past the cut, so looking for it
  // there would never find it.
  const persisted = !!stream.answerId && !!all?.some((m) => m.id === stream.answerId);

  // Everything after the cut belongs to a branch being left; it comes back from the
  // server as soon as the new attempt lands. Derived rather than
  // cleared in an effect: the cut ends exactly when `persisted` turns true, which is
  // the same render `showLive` stops on, so the live bubble and the saved answer
  // swap with no blank beat in between. An `error` ends it too — nothing is going to
  // replace that branch, and hiding it would only lose what the user already had.
  // An edit's cut also ends by itself once history reloads: the server moved the
  // branch to the edit at once, so the edited question is no longer in `all`.
  const cutting = !!cut && !persisted && stream.phase !== "error";
  const messages = useMemo(() => {
    if (!cutting || !all || !cut) return all;
    const at = all.findIndex((m) => m.id === cut.at);
    return at < 0 ? all : all.slice(0, cut.keep ? at + 1 : at);
  }, [all, cutting, cut]);

  const sourceMap = useMemo(() => new Map((sources ?? []).map((s) => [s.id, s])), [sources]);
  const readyCount = sources?.filter((s) => s.status === "processed").length ?? 0;
  const noneSelected = selection.total > 0 && selection.selectedCount === 0;
  // Only while text is still arriving. Once `answered` lands ("finishing") the
  // answer is saved and only citation scores are outstanding, so the composer is
  // free: a follow-up asked now finds this answer in its history.
  const streaming = stream.phase === "streaming";
  const finishing = stream.phase === "finishing";

  const showLive = stream.phase !== "idle" && !persisted;
  const last = messages?.at(-1);

  // Finished and in history: nothing left to reopen. Not at `answered` — the
  // citation scores still arrive on the thread, and `done` is what reloads them.
  useEffect(() => {
    if (persisted && stream.phase === "done" && activeId && threadId) forgetThread(activeId, threadId);
  }, [persisted, stream.phase, activeId, threadId]);

  const showPending = !!pending && (asking || (messages?.length ?? 0) <= pending.afterCount);

  const liveCitations = useMemo(() => stream.citations.map(fromWire), [stream.citations]);

  function selectSession(id: string | null | undefined) {
    setPicked(id);
    setThreadId(null);
    setPending(null);
    setCut(null);
    setError(null);
  }

  async function ask(question: string) {
    const q = question.trim();
    if (!q || asking || streaming) return false;
    // The composer is disabled too; this also covers the empty state's suggestions.
    if (noneSelected) {
      setError("Tick at least one source to ask about.");
      return false;
    }
    setError(null);
    setAsking(true);
    setPending({ text: q, afterCount: messages?.length ?? 0 });
    setThreadId(null);
    // A new question ends any retry framing: what is on screen is the branch this
    // question was asked from.
    setCut(null);
    try {
      const res = await apiFetch<AskResponse>(`/notebooks/${notebookId}/chat`, {
        token,
        method: "POST",
        // Omitted when every source is ticked: the API reads that as "all".
        json: { message: q, session_id: activeId, ...(selection.sourceIds && { source_ids: selection.sourceIds }) },
      });
      rememberThread(res.session_id, res.thread_id);
      setPicked(res.session_id);
      setThreadId(res.thread_id);
      history.reload();
      // Every question, not only a new chat's first: the question bumps the
      // session's "last active", which moves it to the top of the list.
      sessions.reload();
      return true;
    } catch (e) {
      setError(describeError(e));
      setPending(null);
      return false;
    } finally {
      setAsking(false);
    }
  }

  /** Answer a question again. The new attempt becomes the one on screen. */
  async function retry(messageId: string) {
    if (asking || streaming) return;
    setError(null);
    setAsking(true);
    setThreadId(null);
    setCut({ at: messageId, keep: true });
    try {
      const res = await apiFetch<AskResponse>(`/chat/messages/${messageId}/retry`, {
        token,
        method: "POST",
        json: { ...(selection.sourceIds && { source_ids: selection.sourceIds }) },
      });
      rememberThread(res.session_id, res.thread_id);
      setThreadId(res.thread_id);
      history.reload();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setAsking(false);
    }
  }

  /**
   * Ask a question again with new text (D41). The old question is not rewritten: the
   * edit is a sibling of it, and the `‹ 1 / 2 ›` on the bubble switches back.
   */
  async function editQuestion(messageId: string, text: string) {
    const q = text.trim();
    if (!q || asking || streaming) return false;
    if (noneSelected) {
      setError("Tick at least one source to ask about.");
      return false;
    }
    const at = messages?.findIndex((m) => m.id === messageId) ?? -1;
    if (at < 0) return false;
    setError(null);
    setAsking(true);
    setThreadId(null);
    setCut({ at: messageId, keep: false });
    setPending({ text: q, afterCount: at });
    try {
      const res = await apiFetch<AskResponse>(`/chat/messages/${messageId}/edit`, {
        token,
        method: "POST",
        json: { message: q, ...(selection.sourceIds && { source_ids: selection.sourceIds }) },
      });
      rememberThread(res.session_id, res.thread_id);
      setThreadId(res.thread_id);
      history.reload();
      sessions.reload();
      return true;
    } catch (e) {
      setError(describeError(e));
      setCut(null);
      setPending(null);
      return false;
    } finally {
      setAsking(false);
    }
  }

  /** Continue from another answer attempt, or another edit of a question. Everything
   *  after it changes too, so refetch. */
  async function switchBranch(path: "active-answer" | "active-question", json: Record<string, string>) {
    if (!activeId || asking || streaming) return;
    setError(null);
    try {
      await apiFetch<ChatSession>(`/chat/sessions/${activeId}/${path}`, { token, method: "PATCH", json });
      // Let go of the run that just finished. Its answer is on the branch being
      // left, so once the transcript comes back `persisted` would read false again
      // — which is how `cutting` used to switch itself back on and hide the very
      // answer the user had just switched to, bringing the live bubble back with
      // it. What is on screen after this is history, nothing live.
      setCut(null);
      setPending(null);
      setThreadId(null);
      // The stored thread too, or `threadId` falls back to it and the run keeps
      // streaming a branch nobody is looking at any more.
      if (threadId) forgetThread(activeId, threadId);
      history.reload();
    } catch (e) {
      setError(describeError(e));
    }
  }

  async function stop() {
    if (!threadId) return;
    try {
      await apiFetch<void>(`/chat/threads/${threadId}`, { token, method: "DELETE" });
    } catch (e) {
      setError(describeError(e));
    }
  }

  // Optimistic: the new name shows at once and is rolled back if the PATCH fails.
  // An empty name clears the title (PATCH null), which the list shows as
  // "Untitled chat" — and which a later question will not overwrite (D37).
  async function renameSession(s: ChatSession, next: string) {
    const title = next.trim() || null;
    if (title === s.title) return;
    const setTitle = (value: string | null) =>
      sessions.mutate((d) => ({ ...d, items: d.items.map((x) => (x.id === s.id ? { ...x, title: value } : x)) }));
    setTitle(title);
    try {
      await apiFetch<ChatSession>(`/chat/sessions/${s.id}`, { token, method: "PATCH", json: { title } });
    } catch (e) {
      setTitle(s.title);
      setError(describeError(e));
    }
  }

  async function deleteSession(s: ChatSession) {
    try {
      await apiFetch<void>(`/chat/sessions/${s.id}`, { token, method: "DELETE" });
      forgetThread(s.id);
      if (s.id === activeId) selectSession(undefined);
      sessions.mutate((d) => ({ ...d, items: d.items.filter((x) => x.id !== s.id) }));
      sessions.reload();
    } catch (e) {
      setError(describeError(e));
    }
  }

  // Follow the conversation while the reader is at the bottom; leave them be
  // once they scroll up to read something.
  const scrollRef = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    const el = scrollRef.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [messages, stream.text, stream.stage, showPending, activeId]);

  const activeSession = sessions.data?.items.find((s) => s.id === activeId);
  const empty = !resolving && messages !== undefined && messages.length === 0 && !showPending && !showLive;

  const label = resolving ? "Loading chats…" : activeId ? (activeSession?.title ?? "Untitled chat") : "New chat";

  return (
    <>
      <aside className="hidden min-h-0 flex-col border-r border-line bg-surface lg:flex">
        <SessionSidebar
          header={sidebarHeader}
          sessions={sessions.data?.items}
          loadError={sessions.error}
          activeId={activeId}
          canStartNew={!resolving && activeId !== null}
          onNew={() => selectSession(null)}
          onSelect={selectSession}
          onRename={renameSession}
          onDelete={deleteSession}
          onShowUsage={() => setUsageOpen(true)}
        />
      </aside>
      <section className={`${visible ? "flex" : "hidden"} min-h-0 flex-col lg:flex`}>
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-surface px-2 sm:px-3">
          <div className="flex min-w-0 lg:hidden">
            <SessionMenu
              sessions={sessions.data?.items}
              activeId={activeId}
              label={label}
              onSelect={selectSession}
              onRename={renameSession}
              onDelete={deleteSession}
            />
          </div>
          <div className="hidden min-w-0 lg:flex">
            <ChatTitle session={activeSession} label={label} onRename={renameSession} />
          </div>
          <div className="ml-auto flex shrink-0 items-center gap-1 lg:hidden">
            {/* The sidebar's Usage button, for the screens that have no sidebar. */}
            <Button variant="ghost" size="icon" onClick={() => setUsageOpen(true)} aria-label="Notebook usage" title="Usage">
              <ChartColumn className="size-4" />
            </Button>
            <Button variant="ghost" size="sm" onClick={() => selectSession(null)} disabled={resolving || activeId === null}>
              <Plus className="size-3.5" /> New chat
            </Button>
          </div>
        </div>

        <div
          ref={scrollRef}
          onScroll={(e) => {
            const el = e.currentTarget;
            pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
          className="min-h-0 flex-1 overflow-y-auto"
        >
          <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 px-3 py-4 sm:px-5">
            {history.error && <Alert>{history.error}</Alert>}
            {/* From lg up the sidebar shows this one. */}
            {sessions.error && (
              <div className="lg:hidden">
                <Alert>{sessions.error}</Alert>
              </div>
            )}

            {(resolving || (activeId && messages === undefined)) && !history.error && !sessions.error && (
              <div className="flex justify-center py-10 text-muted">
                <LoaderCircle className="size-5 animate-spin" />
              </div>
            )}

            {empty && <EmptyState notebookId={notebookId} readyCount={readyCount} total={sources?.length} onAsk={ask} />}

            {messages?.map((m, i) =>
              m.role === "user" ? (
                <UserBubble
                  key={m.id}
                  text={m.content}
                  createdAt={m.created_at}
                  onRetry={() => retry(m.id)}
                  variantIndex={m.variant_index}
                  variants={m.variants}
                  onSwitch={(id) => switchBranch("active-question", { message_id: id })}
                  onEdit={(text) => editQuestion(m.id, text)}
                  canSend={!noneSelected}
                  // The question is committed before its run starts, so a run that
                  // failed leaves it with no answer after it. The newest question is
                  // exempt while this tab holds its thread: that run is still going,
                  // or its own error is already on screen below.
                  onAskAgain={
                    messages[i + 1]?.role !== "assistant" && !(threadId && i === messages.length - 1)
                      ? () => ask(m.content)
                      : undefined
                  }
                  busy={asking || streaming}
                />
              ) : (
                <AssistantTurn
                  notebookId={notebookId}
                  key={m.id}
                  text={m.content}
                  tools={m.tool_calls}
                  citations={m.citations.map(fromHistory)}
                  sources={sourceMap}
                  meta={
                    <>
                      {m.model_name && <span>{m.model_name}</span>}
                      <span>{timeAgo(m.created_at)}</span>
                      {m.stopped && <Badge tone="warn">stopped early</Badge>}
                      <AnswerActions
                        variantIndex={m.variant_index}
                        variants={m.variants}
                        busy={asking || streaming}
                        onSwitch={(id) => switchBranch("active-answer", { answer_id: id })}
                        // The question this answer replies to — the turn above it.
                        onRetry={() => retry(messages[i - 1].id)}
                      />
                    </>
                  }
                  onShowSource={onShowSource}
                />
              ),
            )}

            {showPending && pending && <UserBubble text={pending.text} />}

            {showLive && (
              <AssistantTurn
                notebookId={notebookId}
                text={stream.text}
                tools={stream.tools}
                citations={liveCitations}
                sources={sourceMap}
                streaming={streaming}
                status={streaming && !stream.text ? liveStage(stream.stage, stream.tools) : undefined}
                meta={
                  stream.done ? (
                    <>
                      <span>{stream.done.model_name}</span>
                      <span>{(stream.done.generation_time_ms / 1000).toFixed(1)} s</span>
                      <span>{stream.done.chunks_used_count} chunks</span>
                      {stream.done.stopped && <Badge tone="warn">stopped early</Badge>}
                    </>
                  ) : streaming && stream.text ? (
                    <span className="flex items-center gap-1">
                      <LoaderCircle className="size-3 animate-spin" /> {STAGE_LABEL[stream.stage] ?? "Streaming…"}
                    </span>
                  ) : finishing ? (
                    <span className="flex items-center gap-1">
                      <LoaderCircle className="size-3 animate-spin" /> {STAGE_LABEL.verifying}
                    </span>
                  ) : null
                }
                onShowSource={onShowSource}
              />
            )}

            {stream.phase === "error" && (
              <Alert>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="flex-1">{stream.error}</span>
                  <Button size="sm" variant="secondary" onClick={stream.retry}>
                    <RotateCw className="size-3.5" /> Retry
                  </Button>
                </div>
              </Alert>
            )}
          </div>
        </div>

        {/* No band of its own: the composer's border already sets it apart, and
            the strip around it was a second frame costing a row of height. */}
        <div className="shrink-0 px-3 pt-1 pb-3 sm:px-5">
          <div className="mx-auto w-full max-w-4xl">
            {error && (
              <div className="mb-1.5">
                <Alert onClose={() => setError(null)}>{error}</Alert>
              </div>
            )}
            {selection.sourceIds && (
              <p className={`mb-1.5 flex items-center gap-1.5 px-1 text-xs ${noneSelected ? "text-bad" : "text-muted"}`}>
                <Library className="size-3.5" />
                {noneSelected
                  ? "No sources ticked — tick at least one in Sources to ask."
                  : `Answering from ${selection.selectedCount} of ${selection.total} sources`}
                {!noneSelected && (
                  <button type="button" onClick={() => selection.setAll(true)} className="font-medium text-accent hover:underline">
                    Use all
                  </button>
                )}
              </p>
            )}
            {/* For the newest answer only, and only while nothing newer is on its way:
                a follow-up to an answer that is being replaced would ask about the
                wrong one. */}
            <Followups
              answer={!showPending && !showLive && !asking && last?.role === "assistant" ? last : null}
              token={token}
              disabled={noneSelected}
              onAsk={ask}
            />
            <Composer busy={asking} streaming={streaming} disabled={noneSelected} onAsk={ask} onStop={stop} readyCount={readyCount} />
          </div>
        </div>
      </section>
      <Dialog open={usageOpen} onClose={() => setUsageOpen(false)} title="Notebook usage" size="lg">
        {/* Mounted only while open: fetched when asked for, and fresh each time. */}
        {usageOpen && (
          <NotebookUsageReportView
            notebookId={notebookId}
            chatRow={(sessionId) => ({
              onSelect: () => {
                selectSession(sessionId);
                setUsageOpen(false);
              },
            })}
          />
        )}
      </Dialog>
    </>
  );
}

function UserBubble({
  text,
  createdAt,
  onRetry,
  onAskAgain,
  busy = false,
  variantIndex,
  variants,
  onSwitch,
  onEdit,
  canSend = true,
}: {
  text: string;
  onAskAgain?: () => void;
  busy?: boolean;
  // The rest is for a saved question; the pending bubble has none of it.
  createdAt?: string;
  onRetry?: () => void;
  variantIndex?: number | null;
  variants?: ChatMessage["variants"];
  onSwitch?: (messageId: string) => void;
  onEdit?: (text: string) => Promise<boolean>;
  canSend?: boolean; // no source ticked: the edit would have nothing to search
}) {
  const [editing, setEditing] = useState(false);

  if (editing && onEdit) {
    return (
      <QuestionEditor
        initial={text}
        busy={busy}
        canSend={canSend}
        onCancel={() => setEditing(false)}
        onSave={async (next) => {
          if (await onEdit(next)) setEditing(false);
        }}
      />
    );
  }

  const saved = !!(createdAt && onRetry && onEdit);

  return (
    <div className="group flex flex-col items-end gap-1">
      <div className="max-w-[85%] rounded-2xl rounded-br-md bg-accent-soft px-3.5 py-2 text-[0.9375rem] whitespace-pre-wrap text-text">
        {text}
      </div>
      {saved && (
        <div className="flex items-center gap-1 text-xs text-muted">
          {/* The actions show on hover — a transcript of questions each carrying four
              controls reads as a toolbar, not a conversation. The switcher stays:
              which version is showing is state, not an action. On a touch screen
              there is no hover, so everything shows. */}
          <span className="flex items-center gap-0.5 opacity-0 transition group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100">
            <span className="mr-1 cursor-default" title={formatDateTime(createdAt)}>
              {timeAgo(createdAt)}
            </span>
            <IconAction label="Answer again" onClick={onRetry} disabled={busy}>
              <RotateCw className="size-3.5" />
            </IconAction>
            <IconAction label="Edit question" onClick={() => setEditing(true)} disabled={busy}>
              <Pencil className="size-3.5" />
            </IconAction>
            <CopyAction text={text} />
          </span>
          {onSwitch && <VariantSwitcher variantIndex={variantIndex} variants={variants} busy={busy} onSwitch={onSwitch} noun="version" />}
        </div>
      )}
      {onAskAgain && (
        <div className="flex items-center gap-2 text-xs text-muted">
          <CircleAlert className="size-3.5 text-warn" />
          <span>No answer — this run failed.</span>
          <button type="button" onClick={onAskAgain} disabled={busy} className="font-medium text-accent hover:underline disabled:opacity-40 disabled:hover:no-underline">
            Ask again
          </button>
        </div>
      )}
    </div>
  );
}

function IconAction({
  label,
  onClick,
  disabled = false,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
      className="rounded-md p-1.5 transition hover:bg-surface-2 hover:text-text disabled:opacity-40 disabled:hover:bg-transparent"
    >
      {children}
    </button>
  );
}

// Copies the question as typed. The tick is the only confirmation: a toast for a
// clipboard write would be louder than the action.
function CopyAction({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(t);
  }, [copied]);
  return (
    <IconAction
      label={copied ? "Copied" : "Copy"}
      onClick={() => {
        navigator.clipboard.writeText(text).then(
          () => setCopied(true),
          () => {}, // no clipboard permission: nothing useful to say about it
        );
      }}
    >
      {copied ? <Check className="size-3.5 text-ok" /> : <Copy className="size-3.5" />}
    </IconAction>
  );
}

// The question's bubble, turned into a text field where it stands: the caret lands
// at the end of the text rather than in the composer below. Enter sends, Shift+Enter
// breaks the line, Escape cancels.
function QuestionEditor({
  initial,
  busy,
  canSend,
  onSave,
  onCancel,
}: {
  initial: string;
  busy: boolean;
  canSend: boolean;
  onSave: (text: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(initial);
  const ref = useRef<HTMLTextAreaElement>(null);
  const rows = Math.min(8, Math.max(2, value.split("\n").length));
  const changed = value.trim() !== "" && value.trim() !== initial.trim();

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, []);

  const save = () => {
    if (changed && canSend && !busy) onSave(value);
  };

  return (
    <div className="ml-auto flex w-full max-w-[85%] flex-col gap-2 rounded-2xl border border-accent bg-surface p-2 ring-2 ring-accent/20">
      <textarea
        ref={ref}
        rows={rows}
        value={value}
        aria-label="Edit question"
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            save();
          } else if (e.key === "Escape") {
            e.preventDefault();
            onCancel();
          }
        }}
        className="max-h-48 min-h-0 w-full resize-none bg-transparent px-1.5 py-1 text-[0.9375rem] text-text outline-none"
      />
      <div className="flex items-center justify-end gap-2">
        {!canSend && <span className="mr-auto px-1.5 text-xs text-bad">Tick at least one source.</span>}
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button size="sm" onClick={save} disabled={!changed || !canSend || busy}>
          {busy ? <LoaderCircle className="size-3.5 animate-spin" /> : null} Send
        </Button>
      </div>
    </div>
  );
}

const TOOL_LABEL: Record<string, string> = {
  search_notebook: "Search",
  task: "Helper",
};

/** The agent's tool calls, one expandable row each: what it ran, how it went, what came back. */
function ToolLog({ tools, sources }: { tools: ToolCall[]; sources: Map<string, Source> }) {
  return (
    <div className="mb-2 space-y-1">
      {tools.map((t) => {
        const query = typeof t.input?.query === "string" ? t.input.query : null;
        return (
          <details key={t.id} className="group rounded-md border border-line bg-surface text-xs">
            <summary className="flex cursor-pointer list-none items-center gap-2 px-2 py-1 text-muted">
              {t.state === "running" ? (
                <LoaderCircle className="size-3.5 shrink-0 animate-spin" />
              ) : t.state === "error" ? (
                <CircleAlert className="size-3.5 shrink-0 text-bad" />
              ) : t.state === "stopped" ? (
                <Square className="size-3.5 shrink-0" />
              ) : (
                <Check className="size-3.5 shrink-0 text-ok" />
              )}
              <span className="font-medium text-text">{TOOL_LABEL[t.name] ?? t.name}</span>
              {query && <span className="min-w-0 truncate">“{query}”</span>}
              {t.output?.hits !== undefined && <span className="shrink-0">· {t.output.hits} passages</span>}
              <ChevronDown className="ml-auto size-3.5 shrink-0 transition group-open:rotate-180" />
            </summary>
            <div className="space-y-1.5 border-t border-line px-2 py-1.5 text-muted">
              {t.state === "running" && <p>Running…</p>}
              {t.state === "stopped" && <p>Stopped before it finished.</p>}
              {t.output?.sources?.map((s) => (
                <p key={s.chunk_id}>
                  <span className="font-medium text-text">
                    [{s.index}]{" "}
                    {(() => {
                      const src = sources.get(s.source_id);
                      return src ? displayName(src) : "";
                    })()}
                  </span>{" "}
                  {s.text}
                </p>
              ))}
              {t.output?.text && <p className="whitespace-pre-wrap">{t.output.text}</p>}
            </div>
          </details>
        );
      })}
    </div>
  );
}

function AssistantTurn({
  notebookId,
  text,
  tools = [],
  citations,
  sources,
  streaming = false,
  status,
  meta,
  onShowSource,
}: {
  notebookId: string;
  text: string;
  tools?: ToolCall[];
  citations: CitationView[];
  sources: Map<string, Source>;
  streaming?: boolean;
  status?: string;
  meta?: ReactNode;
  onShowSource: (sourceId: string) => void;
}) {
  // Distinct sources behind this answer, in first-cited order.
  const cited = useMemo(() => {
    const seen = new Map<string, number[]>();
    for (const c of [...citations].sort((a, b) => a.n - b.n)) {
      for (const k of c.chunks) {
        if (!k.sourceId) continue;
        const ns = seen.get(k.sourceId) ?? [];
        if (!ns.includes(c.n)) ns.push(c.n);
        seen.set(k.sourceId, ns);
      }
    }
    return [...seen];
  }, [citations]);

  return (
    <div className="flex gap-2.5">
      <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-accent text-accent-fg">
        <Sparkles className="size-3" />
      </span>
      <div className="min-w-0 flex-1">
        {tools.length > 0 && <ToolLog tools={tools} sources={sources} />}
        {status ? (
          <p className="flex items-center gap-2 pt-1 text-sm text-muted">
            <LoaderCircle className="size-4 animate-spin" /> {status}
          </p>
        ) : (
          <AnswerMarkdown
            text={text}
            notebookId={notebookId}
            citations={citations}
            sources={sources}
            streaming={streaming}
            onShowSource={onShowSource}
          />
        )}

        {/* The cited sources and the answer's details share one row: they were two,
            and between them most of an answer's footprint below its text. */}
        {(cited.length > 0 || meta) && (
          <div className="mt-2 flex flex-wrap items-center gap-x-1.5 gap-y-1">
            {cited.map(([sid, ns]) => {
              const s = sources.get(sid);
              return (
                <button
                  key={sid}
                  type="button"
                  onClick={() => onShowSource(sid)}
                  className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-line bg-surface px-2 py-0.5 text-xs text-muted transition hover:border-accent hover:text-accent"
                  title="Show in sources"
                >
                  <span className="shrink-0 font-mono text-[0.65rem]">{ns.map((n) => `[${n}]`).join("")}</span>
                  <span className="min-w-0 max-w-56 truncate">{s ? displayName(s) : "Deleted source"}</span>
                </button>
              );
            })}
            {meta && <div className={`flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted ${cited.length ? "ml-1" : ""}`}>{meta}</div>}
          </div>
        )}
      </div>
    </div>
  );
}

// Shown when the notebook has no starters yet: the worker has not run, or the chat
// model is not configured. Generic, but never about a document that is not there.
const GENERIC_STARTERS = ["Summarise the key points of these sources", "What are the main concepts and how do they relate?"];
// How often, and how many times, an empty chat re-reads starters the worker is
// still regenerating. The job is deferred ~15 s after an ingest and takes a few
// more, so a minute covers it; past that the generic chips stay.
const STARTER_POLL_MS = 4000;
const STARTER_POLL_TRIES = 15;

function EmptyState({
  notebookId,
  readyCount,
  total,
  onAsk,
}: {
  notebookId: string;
  readyCount: number;
  total: number | undefined;
  onAsk: (q: string) => void;
}) {
  const starters = useApi<StarterQuestions>(readyCount > 0 ? `/notebooks/${notebookId}/starter-questions` : null);
  const pending = starters.data?.status === "pending";
  const [polls, setPolls] = useState(0);
  const { reload } = starters;
  useEffect(() => {
    if (!pending || polls >= STARTER_POLL_TRIES) return;
    const timer = setTimeout(() => {
      setPolls((n) => n + 1);
      reload();
    }, STARTER_POLL_MS);
    return () => clearTimeout(timer);
  }, [pending, polls, reload]);
  // A source finishing changes what the notebook can answer; read again — on a
  // change only, since the first read is the fetch above.
  const seenReady = useRef(readyCount);
  useEffect(() => {
    if (seenReady.current === readyCount) return;
    seenReady.current = readyCount;
    setPolls(0);
    if (readyCount > 0) reload();
  }, [readyCount, reload]);

  const generated = starters.data?.questions ?? [];
  const suggestions = generated.length > 0 ? generated : starters.data || starters.error ? GENERIC_STARTERS : [];
  return (
    <div className="flex flex-col items-center gap-4 py-10 text-center">
      <span className="flex size-12 items-center justify-center rounded-2xl bg-accent-soft text-accent">
        <MessageSquare className="size-6" />
      </span>
      <div>
        <p className="text-lg font-semibold">Ask your sources</p>
        <p className="mt-1 max-w-md text-sm text-muted">
          {total === undefined
            ? "Answers are grounded only in this notebook's sources."
            : total === 0
            ? "Add a source in Sources first — answers are grounded only in what you upload."
            : readyCount === 0
              ? "Your sources are still being processed. You can ask once one is ready."
              : `Answers cite the ${readyCount} ready source${readyCount === 1 ? "" : "s"} with numbered markers — click one to see where a claim comes from.`}
        </p>
      </div>
      {readyCount > 0 && (
        <>
          <SuggestionChips questions={suggestions} onAsk={onAsk} />
          {pending && generated.length === 0 && polls < STARTER_POLL_TRIES && (
            <p className="flex items-center gap-1.5 text-xs text-muted">
              <LoaderCircle className="size-3 animate-spin" /> Suggesting questions from your sources…
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** Starter questions on an empty chat, asked with one click. */
function SuggestionChips({ questions, onAsk }: { questions: string[]; onAsk: (q: string) => void }) {
  if (questions.length === 0) return null;
  return (
    <div className="flex flex-wrap justify-center gap-2">
      {questions.map((q) => (
        <button
          key={q}
          type="button"
          onClick={() => onAsk(q)}
          className="rounded-full border border-line bg-surface px-3 py-1.5 text-left text-sm text-muted transition hover:border-accent hover:text-accent"
        >
          {q}
        </button>
      ))}
    </div>
  );
}

/** Follow-up questions for the newest answer, as a list just above the composer. */
function Followups({
  answer,
  token,
  disabled,
  onAsk,
}: {
  answer: ChatMessage | null;
  token: string;
  disabled: boolean;
  onAsk: (q: string) => void;
}) {
  const { questions, loading } = useFollowups(answer?.id ?? null, answer?.suggested_questions, token);
  if (!answer || (!loading && questions.length === 0)) return null;
  return (
    <div className="mb-1.5 px-1">
      <p className="mb-1 flex items-center gap-1 text-xs text-muted">
        {loading ? <LoaderCircle className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
        {loading ? "Suggesting follow-ups…" : "Ask next"}
      </p>
      <ul className="space-y-1">
        {questions.map((q) => (
          <li key={q}>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onAsk(q)}
              className="group flex w-full items-center gap-2 rounded-lg border border-line bg-surface px-3 py-1.5 text-left text-sm text-muted transition hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50"
            >
              <span className="min-w-0 flex-1">{q}</span>
              <ArrowUp className="size-3.5 shrink-0 opacity-0 transition group-hover:opacity-100" />
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Composer({
  busy,
  streaming,
  disabled,
  readyCount,
  onAsk,
  onStop,
}: {
  busy: boolean;
  streaming: boolean;
  disabled: boolean; // no source ticked: the question would have nothing to search
  readyCount: number;
  onAsk: (q: string) => Promise<boolean>;
  onStop: () => void;
}) {
  const [value, setValue] = useState("");
  const rows = Math.min(6, Math.max(1, value.split("\n").length));

  async function send() {
    if (disabled) return; // the hint above the composer already says why
    if (await onAsk(value)) setValue("");
  }

  return (
    <div className="flex items-end gap-2 rounded-2xl border border-line bg-surface p-1.5 shadow-sm transition focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
      {/* A bare textarea, not <Textarea>: the wrapper draws the border and focus
          ring, and the field's own focus styles would stack a second one inside. */}
      <textarea
        rows={rows}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          // Enter sends, Shift+Enter breaks the line; ignore Enter while an IME
          // (Vietnamese Telex/VNI) is still composing a character.
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
        placeholder={readyCount > 0 ? "Ask a question about your sources…" : "Ask a question…"}
        className="max-h-40 min-h-0 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-text outline-none placeholder:text-muted"
      />
      {streaming ? (
        <Button variant="secondary" size="icon" onClick={onStop} aria-label="Stop generating" title="Stop">
          <Square className="size-3.5 fill-current" />
        </Button>
      ) : (
        <Button size="icon" onClick={send} disabled={!value.trim() || busy || disabled} aria-label="Send" title="Send (Enter)">
          {busy ? <LoaderCircle className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
        </Button>
      )}
    </div>
  );
}

// Replaces the text it edits in place. Enter or blur saves, Escape cancels;
// the parent decides what an empty value means.
function TitleEditor({
  initial,
  onSave,
  onCancel,
  className = "",
}: {
  initial: string;
  onSave: (value: string) => void;
  onCancel: () => void;
  className?: string;
}) {
  const [value, setValue] = useState(initial);
  // Escape both cancels and blurs; without this flag the blur would then save.
  const done = useRef(false);
  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    if (save) onSave(value);
    else onCancel();
  };
  return (
    <input
      autoFocus
      value={value}
      maxLength={255}
      placeholder="Untitled chat"
      aria-label="Chat name"
      onChange={(e) => setValue(e.target.value)}
      onFocus={(e) => e.currentTarget.select()}
      onBlur={() => finish(true)}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.nativeEvent.isComposing) {
          e.preventDefault();
          finish(true);
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation(); // keep the menu open: Escape here means "stop editing"
          finish(false);
        }
      }}
      onClick={(e) => e.stopPropagation()}
      className={`h-8 min-w-0 rounded-md border border-accent bg-surface px-2 text-sm text-text outline-none ring-2 ring-accent/20 ${className}`}
    />
  );
}

// The rows of the chat list, shared by the sidebar and the small-screen menu.
// Renaming happens in the row itself; `onEditingChange` lets the menu know, so an
// outside click saves the name instead of closing the menu under the input.
function SessionList({
  sessions,
  activeId,
  onSelect,
  onRename,
  onDelete,
  onEditingChange,
}: {
  sessions: ChatSession[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onRename: (s: ChatSession, title: string) => void;
  onDelete: (s: ChatSession) => void;
  onEditingChange?: (editing: boolean) => void;
}) {
  const [editingId, setEditingId] = useState<string | null>(null);
  const edit = (id: string | null) => {
    setEditingId(id);
    onEditingChange?.(id !== null);
  };

  return (
    <ul className="flex flex-col gap-0.5">
      {sessions.map((s) =>
        editingId === s.id ? (
          <li key={s.id} className="flex items-center rounded-lg bg-surface-2 px-1.5 py-1">
            <TitleEditor
              initial={s.title ?? ""}
              className="flex-1"
              onSave={(value) => {
                edit(null);
                onRename(s, value);
              }}
              onCancel={() => edit(null)}
            />
          </li>
        ) : (
          <li key={s.id} className={`group flex items-center rounded-lg ${s.id === activeId ? "bg-accent-soft" : "hover:bg-surface-2"}`}>
            <button
              type="button"
              onClick={() => onSelect(s.id)}
              aria-current={s.id === activeId ? "page" : undefined}
              className="min-w-0 flex-1 px-2.5 py-1.5 text-left"
            >
              <span className={`block truncate text-sm ${s.id === activeId ? "font-medium text-accent" : ""}`}>{s.title ?? "Untitled chat"}</span>
              <span className="block text-xs text-muted">{timeAgo(s.updated_at)}</span>
            </button>
            <button
              type="button"
              onClick={() => edit(s.id)}
              className="rounded-md p-1.5 text-muted opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 hover:bg-surface hover:text-text"
              aria-label={`Rename ${s.title ?? "chat"}`}
              title="Rename"
            >
              <Pencil className="size-3.5" />
            </button>
            <ConfirmPopover message={`Delete the chat "${s.title ?? "Untitled"}"?`} onConfirm={() => onDelete(s)}>
              {(open) => (
                <button
                  type="button"
                  onClick={open}
                  className="mr-1 rounded-md p-1.5 text-muted opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 hover:bg-bad-soft hover:text-bad"
                  aria-label={`Delete ${s.title ?? "chat"}`}
                  title="Delete"
                >
                  <Trash className="size-3.5" />
                </button>
              )}
            </ConfirmPopover>
          </li>
        ),
      )}
    </ul>
  );
}

function SessionSidebar({
  header,
  sessions,
  loadError,
  activeId,
  canStartNew,
  onNew,
  onSelect,
  onRename,
  onDelete,
  onShowUsage,
}: {
  header: ReactNode;
  sessions: ChatSession[] | undefined;
  loadError: string | undefined;
  activeId: string | null;
  canStartNew: boolean;
  onNew: () => void;
  onSelect: (id: string) => void;
  onRename: (s: ChatSession, title: string) => void;
  onDelete: (s: ChatSession) => void;
  onShowUsage: () => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-12 shrink-0 items-center border-b border-line px-2">{header}</div>
      {/* Usage sits beside New chat rather than in a footer of its own. */}
      <div className="flex shrink-0 items-center gap-1 px-2 pt-2">
        <Button variant="secondary" size="sm" className="flex-1 justify-center" onClick={onNew} disabled={!canStartNew}>
          <Plus className="size-3.5" /> New chat
        </Button>
        <Button variant="ghost" size="icon" onClick={onShowUsage} aria-label="Notebook usage" title="Usage">
          <ChartColumn className="size-4" />
        </Button>
      </div>
      <div className="flex items-center justify-between px-4 pt-3 pb-1 text-xs font-medium text-muted">
        <span>Chats</span>
        <span className="tabular-nums">{sessions ? sessions.length : ""}</span>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {loadError && <Alert>{loadError}</Alert>}
        {!sessions && !loadError && (
          <div className="flex flex-col gap-2">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-11 animate-pulse rounded-lg bg-surface-2" />
            ))}
          </div>
        )}
        {sessions?.length === 0 && <p className="px-2.5 py-2 text-sm text-muted">No chats yet — ask a question to start one.</p>}
        {sessions && sessions.length > 0 && (
          <SessionList sessions={sessions} activeId={activeId} onSelect={onSelect} onRename={onRename} onDelete={onDelete} />
        )}
      </div>
    </div>
  );
}

// The open chat's name in the header, renamable in place. From lg up the
// sidebar is the chat list, so the header needs no dropdown.
function ChatTitle({
  session,
  label,
  onRename,
}: {
  session: ChatSession | undefined;
  label: string;
  onRename: (s: ChatSession, title: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  if (editing && session) {
    return (
      <TitleEditor
        initial={session.title ?? ""}
        className="w-[min(22rem,40vw)]"
        onSave={(value) => {
          setEditing(false);
          onRename(session, value);
        }}
        onCancel={() => setEditing(false)}
      />
    );
  }
  return (
    <div className="flex min-w-0 items-center gap-0.5">
      <MessageSquare className="mx-1.5 size-4 shrink-0 text-muted" />
      <h2 className="truncate text-sm font-medium">{label}</h2>
      {session && (
        <button
          type="button"
          onClick={() => setEditing(true)}
          className="shrink-0 rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-text"
          aria-label="Rename this chat"
          title="Rename"
        >
          <Pencil className="size-3.5" />
        </button>
      )}
    </div>
  );
}

// Below lg: the chat list as a dropdown on the open chat's name.
function SessionMenu({
  sessions,
  activeId,
  label,
  onSelect,
  onRename,
  onDelete,
}: {
  sessions: ChatSession[] | undefined;
  activeId: string | null;
  label: string;
  onSelect: (id: string) => void;
  onRename: (s: ChatSession, title: string) => void;
  onDelete: (s: ChatSession) => void;
}) {
  const [open, setOpen] = useState(false);
  const [editingHeader, setEditingHeader] = useState(false);
  const [editingRow, setEditingRow] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  // Not while a row is being renamed: the outside click would unmount the menu —
  // and the input with it — before the input's blur could save what was typed.
  // That click blurs the input instead, which saves; the next one closes the menu.
  useDismiss(open && !editingRow, [ref], () => setOpen(false));
  const active = sessions?.find((s) => s.id === activeId);

  return (
    <div ref={ref} className="relative flex min-w-0 items-center gap-0.5">
      {editingHeader && active ? (
        <TitleEditor
          initial={active.title ?? ""}
          className="w-[min(22rem,60vw)]"
          onSave={(value) => {
            setEditingHeader(false);
            onRename(active, value);
          }}
          onCancel={() => setEditingHeader(false)}
        />
      ) : (
        <>
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            className="flex min-w-0 max-w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm font-medium hover:bg-surface-2"
          >
            <MessageSquare className="size-4 shrink-0 text-muted" />
            <span className="truncate">{label}</span>
            <ChevronDown className="size-3.5 shrink-0 text-muted" />
          </button>
          {active && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setEditingHeader(true);
              }}
              className="shrink-0 rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-text"
              aria-label="Rename this chat"
              title="Rename"
            >
              <Pencil className="size-3.5" />
            </button>
          )}
        </>
      )}
      {open && (
        <div className="absolute top-full left-0 z-20 mt-1 w-[min(20rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-1 shadow-xl">
          <p className="px-2.5 pt-1.5 pb-1 text-xs font-medium text-muted">Chats</p>
          {!sessions?.length && <p className="px-2.5 py-2 text-sm text-muted">No chats yet.</p>}
          {!!sessions?.length && (
            <div className="max-h-80 overflow-y-auto">
              <SessionList
                sessions={sessions}
                activeId={activeId}
                onSelect={(id) => {
                  onSelect(id);
                  setOpen(false);
                }}
                onRename={onRename}
                onDelete={onDelete}
                onEditingChange={setEditingRow}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
