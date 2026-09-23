"use client";

import { useEffect, useRef, useState } from "react";
import { Download, Eye, FileText, Globe, Link2, LoaderCircle, RotateCw, Trash, Upload } from "lucide-react";
import { useToken } from "@/lib/token-store";
import { apiFetch, describeError, downloadSource } from "@/lib/api";
import { displayName, formatBytes } from "@/lib/format";
import type { Source, SourceStatus } from "@/lib/types";
import type { SourceSelection } from "@/lib/source-selection";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Alert } from "@/components/ui/alert";
import { Badge, type Tone } from "@/components/ui/badge";
import { ConfirmPopover } from "@/components/ui/confirm-popover";
import { SourceViewer, usePreviewable } from "@/components/source-viewer";

// Mirrors EXTENSION_TO_SOURCE_TYPE in src/models/source.py. Only a hint for the
// file picker: the backend is what actually refuses an unsupported type.
const ACCEPT = ".pdf,.txt,.md,.markdown";

const STATUS: Record<SourceStatus, { tone: Tone; label: string }> = {
  pending: { tone: "warn", label: "Queued" },
  processing: { tone: "warn", label: "Processing" },
  processed: { tone: "ok", label: "Ready" },
  failed: { tone: "bad", label: "Failed" },
};

export function SourcesPanel({
  notebookId,
  sources,
  selection,
  loadError,
  inProgress,
  focus,
  onChanged,
}: {
  notebookId: string;
  sources: Source[] | undefined;
  selection: SourceSelection;
  loadError: string | undefined;
  inProgress: boolean;
  focus: { id: string; nonce: number } | null;
  onChanged: () => void;
}) {
  const { token } = useToken();
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState<string[]>([]);
  const [showUrl, setShowUrl] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [viewing, setViewing] = useState<Source | null>(null);
  const previewable = usePreviewable();
  const fileRef = useRef<HTMLInputElement>(null);

  async function upload(files: File[]) {
    if (files.length === 0) return;
    setError(null);
    setUploading(files.map((f) => f.name));
    const failures: string[] = [];
    // Sequential: each upload is a multipart stream through the proxy, and a
    // failure should name its file rather than fail the whole batch.
    for (const file of files) {
      const form = new FormData();
      form.append("file", file);
      try {
        await apiFetch(`/notebooks/${notebookId}/sources`, { token, method: "POST", form });
      } catch (e) {
        failures.push(`${file.name} — ${describeError(e)}`);
      }
      setUploading((u) => u.filter((n) => n !== file.name));
    }
    if (failures.length) setError(failures.join("\n"));
    onChanged();
  }

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(describeError(e));
    }
    onChanged();
  }

  const ready = sources?.filter((s) => s.status === "processed").length ?? 0;

  return (
    <div
      className="relative flex min-h-0 flex-1 flex-col"
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        upload([...e.dataTransfer.files]);
      }}
    >
      {/* One line, the same height as the chat's headers beside it, so the three
          columns share a single top edge. */}
      <div className="border-b border-line">
        <div className="flex h-12 items-center gap-1 pr-2 pl-4">
          <h2 className="text-sm font-semibold">Sources</h2>
          <span className="ml-1.5 flex-1 text-xs text-muted tabular-nums">
            {sources ? `${ready}/${sources.length} ready` : ""}
          </span>
          <Button variant="ghost" size="icon" onClick={() => fileRef.current?.click()} aria-label="Upload files" title="Upload PDF, TXT or Markdown">
            <Upload className="size-4" />
          </Button>
          <Button
            variant={showUrl ? "primary" : "ghost"}
            size="icon"
            onClick={() => setShowUrl((s) => !s)}
            aria-label="Add a web link"
            aria-pressed={showUrl}
            title="Add a web link"
          >
            <Link2 className="size-4" />
          </Button>
        </div>
        <input
          ref={fileRef}
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          onChange={(e) => {
            upload([...(e.target.files ?? [])]);
            e.target.value = ""; // picking the same file twice must fire again
          }}
        />
        {showUrl && (
          <div className="px-3 pb-3">
            <AddUrlForm notebookId={notebookId} onAdded={onChanged} />
          </div>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {(error || loadError) && (
          <div className="p-2">
            <Alert onClose={error ? () => setError(null) : undefined}>
              <span className="whitespace-pre-line">{error ?? loadError}</span>
            </Alert>
          </div>
        )}

        {uploading.map((name) => (
          <div key={name} className="flex items-center gap-3 rounded-lg px-2.5 py-2 text-sm text-muted">
            <LoaderCircle className="size-4 animate-spin" />
            <span className="truncate">Uploading {name}…</span>
          </div>
        ))}

        {!sources && !loadError && (
          <div className="flex flex-col gap-2 p-2">
            {[0, 1, 2].map((i) => (
              <div key={i} className="h-12 animate-pulse rounded-lg bg-surface-2" />
            ))}
          </div>
        )}

        {sources?.length === 0 && uploading.length === 0 && (
          <button
            type="button"
            onClick={() => fileRef.current?.click()}
            className="m-2 flex w-[calc(100%-1rem)] flex-col items-center gap-2 rounded-xl border border-dashed border-line px-4 py-10 text-center text-sm text-muted transition hover:border-accent hover:text-accent"
          >
            <Upload className="size-5" />
            <span>
              Drop PDF, TXT or Markdown files here
              <br />
              or click to browse
            </span>
          </button>
        )}

        {!!sources?.length && (
          <label className="flex cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-xs text-muted hover:bg-surface-2">
            <span className="flex-1">
              Use for answers
              <span className="ml-1.5 tabular-nums">
                {selection.selectedCount}/{selection.total}
              </span>
            </span>
            <Checkbox
              checked={selection.selectedCount === selection.total}
              indeterminate={selection.selectedCount > 0 && selection.selectedCount < selection.total}
              onChange={(on) => selection.setAll(on)}
              label="Select all sources"
            />
          </label>
        )}

        <ul className="flex flex-col gap-0.5">
          {sources?.map((s) => (
            <SourceItem
              key={s.id}
              source={s}
              selected={selection.isSelected(s.id)}
              onToggle={() => selection.toggle(s.id)}
              focusNonce={focus?.id === s.id ? focus.nonce : null}
              onView={previewable(s) ? () => setViewing(s) : undefined}
              onReingest={() => act(() => apiFetch(`/sources/${s.id}/reingest`, { token, method: "POST" }))}
              onDownload={() => downloadSource(s.id, token).catch((e) => setError(describeError(e)))}
              onDelete={() => act(() => apiFetch(`/sources/${s.id}`, { token, method: "DELETE" }))}
            />
          ))}
        </ul>

        {inProgress && (
          <p className="flex items-center gap-1.5 px-2.5 py-2 text-xs text-muted">
            <LoaderCircle className="size-3 animate-spin" /> Ingesting — refreshing every 2 s
          </p>
        )}
      </div>

      <SourceViewer source={viewing} onClose={() => setViewing(null)} />

      {dragging && (
        <div className="pointer-events-none absolute inset-2 flex items-center justify-center rounded-xl border-2 border-dashed border-accent bg-accent-soft/90 text-sm font-medium text-accent">
          Drop to upload
        </div>
      )}
    </div>
  );
}

function SourceItem({
  source: s,
  selected,
  onToggle,
  focusNonce,
  onView,
  onReingest,
  onDownload,
  onDelete,
}: {
  source: Source;
  selected: boolean;
  onToggle: () => void;
  focusNonce: number | null;
  onView: (() => void) | undefined; // undefined: not previewable, so the name downloads
  onReingest: () => void;
  onDownload: () => void;
  onDelete: () => void;
}) {
  const ref = useRef<HTMLLIElement>(null);
  const focused = focusNonce !== null;

  // A citation's "show in sources" lands here. The nonce re-triggers the
  // scroll when the same source is asked for twice.
  useEffect(() => {
    if (focusNonce !== null) ref.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [focusNonce]);

  const Icon = s.source_type === "web" ? Globe : FileText;
  const st = STATUS[s.status] ?? { tone: "default" as Tone, label: s.status };
  const busy = s.status === "pending" || s.status === "processing";
  // A web page has nothing to show or download until the worker has fetched it.
  const hasFile = !(s.source_type === "web" && s.file_size_bytes === 0);

  return (
    <li
      ref={ref}
      className={`group relative rounded-lg px-2.5 py-1.5 transition ${focused ? "bg-accent-soft ring-2 ring-accent" : "hover:bg-surface-2"}`}
    >
      <div className="flex items-start gap-2.5">
        <Icon className={`mt-0.5 size-4 shrink-0 ${focused ? "text-accent" : "text-muted"}`} />
        <div className="min-w-0 flex-1">
          {hasFile ? (
            <button
              type="button"
              onClick={onView ?? onDownload}
              className={`block max-w-full truncate text-left text-sm font-medium hover:text-accent hover:underline ${selected ? "" : "text-muted"}`}
              title={`${onView ? "Preview" : "Download"} ${s.filename}`}
            >
              {displayName(s)}
            </button>
          ) : (
            <p className={`truncate text-sm font-medium ${selected ? "" : "text-muted"}`} title={s.filename}>
              {displayName(s)}
            </p>
          )}
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
            <Badge tone={st.tone}>
              {busy && <LoaderCircle className="size-3 animate-spin" />}
              {st.label}
            </Badge>
            {s.status === "processed" && <span>{s.chunk_count} chunks</span>}
            {s.file_size_bytes > 0 && <span>{formatBytes(s.file_size_bytes)}</span>}
          </div>
          {s.error_message && <p className="mt-1 text-xs break-words text-bad">{s.error_message}</p>}
        </div>
        {/* Laid over the row's right end rather than beside the name: hidden but
            still in the flow, the actions kept ~90px of every row empty and pushed
            the size onto a third line. */}
        <div className="pointer-events-none absolute top-1 right-8 flex items-center rounded-md bg-surface-2 opacity-0 shadow-sm transition group-focus-within:pointer-events-auto group-focus-within:opacity-100 group-hover:pointer-events-auto group-hover:opacity-100">
          {onView && (
            <button type="button" onClick={onView} className="rounded-md p-1.5 text-muted hover:bg-surface hover:text-text" title="Preview">
              <Eye className="size-3.5" />
            </button>
          )}
          {hasFile && (
            <button type="button" onClick={onDownload} className="rounded-md p-1.5 text-muted hover:bg-surface hover:text-text" title="Download">
              <Download className="size-3.5" />
            </button>
          )}
          <button type="button" onClick={onReingest} disabled={busy} className="rounded-md p-1.5 text-muted hover:bg-surface hover:text-text disabled:opacity-40" title="Re-ingest">
            <RotateCw className="size-3.5" />
          </button>
          <ConfirmPopover message={`Delete "${displayName(s)}", its chunks and its file?`} onConfirm={onDelete}>
            {(open) => (
              <button type="button" onClick={open} className="rounded-md p-1.5 text-muted hover:bg-bad-soft hover:text-bad" title="Delete">
                <Trash className="size-3.5" />
              </button>
            )}
          </ConfirmPopover>
        </div>
        {/* Always visible, unlike the actions beside it: whether a source is in
            the answers is state to read at a glance, not an action to find. */}
        <Checkbox checked={selected} onChange={onToggle} label={`Use "${displayName(s)}" for answers`} className="mt-1" />
      </div>
    </li>
  );
}

function AddUrlForm({ notebookId, onAdded }: { notebookId: string; onAdded: () => void }) {
  const { token } = useToken();
  const [url, setUrl] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!url.trim() || busy) return;
    setMsg(null);
    setBusy(true);
    try {
      await apiFetch(`/notebooks/${notebookId}/add-url`, { token, method: "POST", json: { url: url.trim() } });
      setMsg({ ok: true, text: "Queued — the page is fetched in the background." });
      setUrl("");
      onAdded();
    } catch (e) {
      setMsg({ ok: false, text: describeError(e) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <div className="flex gap-2">
        <Input autoFocus type="url" className="min-w-0 flex-1" placeholder="https://example.com/article" value={url} onChange={(e) => setUrl(e.target.value)} />
        <Button type="submit" size="md" disabled={!url.trim() || busy}>
          Add
        </Button>
      </div>
      {msg && <p className={`text-xs break-words ${msg.ok ? "text-ok" : "text-bad"}`}>{msg.text}</p>}
    </form>
  );
}

// A native checkbox, so keyboard and screen-reader behaviour come for free;
// `accent-accent` tints it with the theme. `indeterminate` has no attribute and
// can only be set on the element, hence the ref.
function Checkbox({
  checked,
  indeterminate = false,
  onChange,
  label,
  className = "",
}: {
  checked: boolean;
  indeterminate?: boolean;
  onChange: (checked: boolean) => void;
  label: string;
  className?: string;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      onChange={(e) => onChange(e.target.checked)}
      aria-label={label}
      title={label}
      className={`size-4 shrink-0 cursor-pointer accent-accent ${className}`}
    />
  );
}
