"use client";

import Link from "next/link";
import { use, useEffect, useState, type ReactNode } from "react";
import { ArrowLeft, Library, MessageSquare, Pencil } from "lucide-react";
import { useApi } from "@/lib/use-api";
import { useSourceSelection } from "@/lib/source-selection";
import type { IngestStatusPayload, Notebook, Page, Source } from "@/lib/types";
import { SourcesPanel } from "@/components/sources-panel";
import { ChatPanel } from "@/components/chat-panel";
import { NotebookDialog } from "@/components/notebook-dialog";

type Pane = "sources" | "chat";

export default function NotebookDetail({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ session?: string | string[] }>;
}) {
  const { id } = use(params);
  const { session } = use(searchParams);
  const notebook = useApi<Notebook>(`/notebooks/${id}`);
  const sources = useApi<Page<Source>>(`/notebooks/${id}/sources?page=1&page_size=100`);
  const status = useApi<IngestStatusPayload>(`/notebooks/${id}/sources/status`);
  // Ticked in the sources panel, sent with each question from the chat.
  const selection = useSourceSelection(id, sources.data?.items);
  // Below lg the chat and the sources share the screen as tabs; at lg all three columns show.
  const [pane, setPane] = useState<Pane>("chat");
  const [focus, setFocus] = useState<{ id: string; nonce: number } | null>(null);
  const [editing, setEditing] = useState(false);

  const inProgress = status.data?.in_progress ?? false;
  const { reload: reloadSources } = sources;
  const { reload: reloadStatus } = status;

  // Poll while anything is pending/processing; the interval callback is the
  // only place this re-fetches, so it stops by itself once ingestion settles.
  useEffect(() => {
    if (!inProgress) return;
    const t = setInterval(() => {
      reloadSources();
      reloadStatus();
    }, 2000);
    return () => clearInterval(t);
  }, [inProgress, reloadSources, reloadStatus]);

  // The highlight a citation puts on a source fades after a few seconds.
  useEffect(() => {
    if (!focus) return;
    const t = setTimeout(() => setFocus(null), 4000);
    return () => clearTimeout(t);
  }, [focus]);

  function showSource(sourceId: string) {
    setFocus({ id: sourceId, nonce: Date.now() });
    setPane("sources");
  }

  const count = sources.data?.items.length;

  // One heading, two homes: the top of the chat sidebar from lg up — so the three
  // columns start at one shared header line instead of under a full-width bar —
  // and its own row below lg, where it also carries the sources/chat tabs.
  const heading = (
    <NotebookHeading
      name={notebook.data?.name ?? (notebook.error ? "Notebook unavailable" : " ")}
      subtitle={notebook.error ?? notebook.data?.description ?? undefined}
      failed={!!notebook.error}
      onEdit={notebook.data ? () => setEditing(true) : undefined}
    />
  );

  return (
    <main className="flex h-[calc(100dvh-3rem)] flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-surface px-2 sm:px-3 lg:hidden">
        {heading}
        <div className="flex rounded-lg bg-surface-2 p-0.5" role="tablist">
          <PaneTab active={pane === "sources"} onClick={() => setPane("sources")} icon={<Library className="size-3.5" />}>
            Sources{count !== undefined ? ` ${count}` : ""}
          </PaneTab>
          <PaneTab active={pane === "chat"} onClick={() => setPane("chat")} icon={<MessageSquare className="size-3.5" />}>
            Chat
          </PaneTab>
        </div>
      </div>

      {/* Chats · conversation · sources from lg up; below that, the chat and the
          sources are tabs and the chat list is the dropdown in the chat header.
          ChatPanel renders the first two cells (see there for why). The one-column
          track is declared rather than implicit: an implicit track sizes to its
          content, so a long chat name widened the page instead of truncating. */}
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)] lg:grid-cols-[220px_minmax(0,1fr)_280px] xl:grid-cols-[240px_minmax(0,1fr)_300px]">
        <ChatPanel
          notebookId={id}
          sources={sources.data?.items}
          selection={selection}
          visible={pane === "chat"}
          initialSessionId={typeof session === "string" ? session : undefined}
          onShowSource={showSource}
          sidebarHeader={heading}
        />
        <aside className={`${pane === "sources" ? "flex" : "hidden"} min-h-0 flex-col border-line bg-surface lg:flex lg:border-l`}>
          <SourcesPanel
            notebookId={id}
            sources={sources.data?.items}
            selection={selection}
            loadError={sources.error}
            inProgress={inProgress}
            focus={focus}
            onChanged={() => {
              reloadSources();
              reloadStatus();
            }}
          />
        </aside>
      </div>
      {notebook.data && (
        <NotebookDialog
          open={editing}
          notebook={notebook.data}
          onClose={() => setEditing(false)}
          onSaved={(nb) => {
            setEditing(false);
            notebook.mutate(() => nb);
          }}
        />
      )}
    </main>
  );
}

function NotebookHeading({
  name,
  subtitle,
  failed,
  onEdit,
}: {
  name: string;
  subtitle: string | undefined;
  failed: boolean;
  onEdit: (() => void) | undefined;
}) {
  return (
    <div className="flex min-w-0 flex-1 items-center gap-1">
      <Link href="/" className="shrink-0 rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-text" aria-label="All notebooks">
        <ArrowLeft className="size-4" />
      </Link>
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-sm leading-tight font-semibold" title={name}>
          {name}
        </h1>
        {subtitle && (
          <p className={`truncate text-xs leading-tight ${failed ? "text-bad" : "text-muted"}`} title={subtitle}>
            {subtitle}
          </p>
        )}
      </div>
      {onEdit && (
        <button
          type="button"
          onClick={onEdit}
          className="shrink-0 rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-text"
          aria-label="Edit notebook"
          title="Edit name and description"
        >
          <Pencil className="size-3.5" />
        </button>
      )}
    </div>
  );
}

function PaneTab({ active, onClick, icon, children }: { active: boolean; onClick: () => void; icon: ReactNode; children: ReactNode }) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${active ? "bg-surface text-text shadow-sm" : "text-muted"}`}
    >
      {icon}
      {children}
    </button>
  );
}
