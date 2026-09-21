"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Download, FileText, Globe, LoaderCircle, Quote, ShieldAlert, ShieldCheck, X } from "lucide-react";
import type { CitationView } from "@/lib/citations";
import type { ChunkView, Source } from "@/lib/types";
import { describeError, downloadSource } from "@/lib/api";
import { displayName } from "@/lib/format";
import { useToken } from "@/lib/token-store";
import { useApi } from "@/lib/use-api";
import { useDismiss } from "@/lib/use-dismiss";

const CARD_W = 400;
const GAP = 8;
const MARGIN = 12;

/**
 * The card a citation chip opens: the claim, the passages it rests on, whether
 * the verifier accepted it, and which sources they come from.
 *
 * The passages are fetched when the card opens (GET /notebooks/{id}/chunks):
 * citations carry chunk ids only, and the text lives in Qdrant. A chunk whose
 * source was deleted or re-ingested since is simply missing from the reply,
 * and the card falls back to naming the source.
 */
export function CitationCard({
  citation,
  n,
  anchor,
  notebookId,
  sources,
  onClose,
  onShowSource,
}: {
  citation: CitationView | undefined; // undefined while the event has not arrived yet
  n: number;
  anchor: HTMLElement;
  notebookId: string;
  sources: Map<string, Source>;
  onClose: () => void;
  onShowSource: (sourceId: string) => void;
}) {
  const cardRef = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<HTMLElement>(anchor);
  useDismiss(true, [cardRef, anchorRef], onClose);

  // Positioned by writing style directly on scroll/resize rather than through
  // state: it follows the chip while the chat scrolls without a re-render per
  // frame, and there is no setState-in-effect for the first placement.
  useLayoutEffect(() => {
    const card = cardRef.current;
    if (!card) return;
    const place = () => {
      const r = anchor.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const w = Math.min(CARD_W, vw - MARGIN * 2);
      card.style.width = `${w}px`;
      // The card's natural height — what it would take uncapped — read off the
      // scrolling body rather than by lifting the cap to measure: lifting it, even
      // for a moment, collapses the body's overflow and throws the reader's
      // scroll position back to the top.
      const body = card.querySelector<HTMLElement>("[data-card-body]");
      const h = card.offsetHeight + (body ? body.scrollHeight - body.clientHeight : 0);
      const left = Math.min(Math.max(r.left + r.width / 2 - w / 2, MARGIN), vw - w - MARGIN);
      const spaceBelow = vh - MARGIN - (r.bottom + GAP);
      const spaceAbove = r.top - GAP - MARGIN;
      // Below if it fits, else above if it fits, else whichever side is roomier —
      // capped to that side, so the body scrolls inside the card instead of the
      // card running off the screen (it used to be placed below regardless).
      const below = h <= spaceBelow || (h > spaceAbove && spaceBelow >= spaceAbove);
      const room = Math.max(below ? spaceBelow : spaceAbove, 120);
      const shown = Math.min(h, room);
      card.style.maxHeight = `${room}px`;
      card.style.left = `${left}px`;
      card.style.top = `${below ? r.bottom + GAP : r.top - GAP - shown}px`;
      card.style.visibility = "visible";
    };
    place();
    window.addEventListener("resize", place);
    // Capture: the chat scroller, not the window, scrolls. That also catches the
    // card's own body scrolling, which moves nothing the card is placed against.
    const onScroll = (e: Event) => {
      if (e.target instanceof Node && card.contains(e.target)) return;
      place();
    };
    window.addEventListener("scroll", onScroll, true);
    const ro = new ResizeObserver(place); // content height changes when the citation arrives
    ro.observe(card);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", onScroll, true);
      ro.disconnect();
    };
  }, [anchor]);

  // One group per source, however many of its chunks the claim rests on.
  const bySource = new Map<string | null, string[]>();
  for (const c of citation?.chunks ?? []) bySource.set(c.sourceId, [...(bySource.get(c.sourceId) ?? []), c.chunkId]);

  const ids = citation?.chunks.map((c) => c.chunkId) ?? [];
  const passages = useApi<{ items: ChunkView[] }>(
    ids.length ? `/notebooks/${notebookId}/chunks?${ids.map((id) => `ids=${id}`).join("&")}` : null,
  );
  const byChunk = new Map((passages.data?.items ?? []).map((c) => [c.chunk_id, c]));

  return createPortal(
    <div
      ref={cardRef}
      role="dialog"
      aria-label={`Citation ${n}`}
      style={{ position: "fixed", visibility: "hidden", top: 0, left: 0 }}
      className="z-50 flex flex-col overflow-hidden rounded-xl border border-line bg-surface text-text shadow-2xl shadow-black/15"
    >
      <div className="flex shrink-0 items-center gap-2 border-b border-line px-4 py-2.5">
        <span className="flex size-6 items-center justify-center rounded-full bg-accent text-xs font-semibold text-accent-fg">{n}</span>
        <span className="text-sm font-medium">Citation</span>
        {citation && <VerifiedBadge verified={citation.verified} pending={citation.pending} />}
        <button type="button" onClick={onClose} className="ml-auto rounded-md p-1 text-muted hover:bg-surface-2" aria-label="Close citation">
          <X className="size-4" />
        </button>
      </div>

      {!citation ? (
        <div className="flex items-center gap-2 px-4 py-4 text-sm text-muted">
          <LoaderCircle className="size-4 animate-spin" /> Matching this marker to its source…
        </div>
      ) : (
        <div data-card-body className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto overscroll-contain px-4 py-3">
          <figure className="relative rounded-lg bg-surface-2 px-3 py-2.5 pl-8 text-sm leading-relaxed">
            <Quote className="absolute top-2.5 left-2.5 size-3.5 text-muted" />
            {citation.claim}
          </figure>

          <div>
            <p className="mb-1.5 text-xs font-medium tracking-wide text-muted uppercase">
              {bySource.size === 1 ? "From the source" : `From ${bySource.size} sources`}
            </p>
            <ul className="flex flex-col gap-2">
              {[...bySource].map(([sourceId, chunkIds]) => (
                <SourceRow
                  key={sourceId ?? "deleted"}
                  source={sourceId ? sources.get(sourceId) : undefined}
                  sourceId={sourceId}
                  passages={chunkIds.map((id) => byChunk.get(id))}
                  loading={passages.loading && !passages.data}
                  answered={passages.data !== undefined}
                  onShow={() => {
                    if (sourceId) onShowSource(sourceId);
                    onClose();
                  }}
                />
              ))}
            </ul>
            {passages.error && <p className="mt-1.5 text-xs text-muted">Passages unavailable: {passages.error}</p>}
          </div>

          {citation.pending ? (
            <p className="flex items-center gap-1.5 text-xs text-muted">
              <LoaderCircle className="size-3.5 animate-spin" /> Checking this claim against the passage…
            </p>
          ) : (
            <Confidence value={citation.confidence} verified={citation.verified} />
          )}
        </div>
      )}
    </div>,
    document.body,
  );
}

function VerifiedBadge({ verified, pending }: { verified: boolean; pending: boolean }) {
  if (pending)
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-medium text-muted">
        <LoaderCircle className="size-3.5 animate-spin" /> Checking
      </span>
    );
  return verified ? (
    <span className="inline-flex items-center gap-1 rounded-full bg-ok-soft px-2 py-0.5 text-xs font-medium text-ok">
      <ShieldCheck className="size-3.5" /> Verified
    </span>
  ) : (
    <span
      className="inline-flex items-center gap-1 rounded-full bg-warn-soft px-2 py-0.5 text-xs font-medium text-warn"
      title="The claim's similarity to the cited passage is below the verification threshold."
    >
      <ShieldAlert className="size-3.5" /> Unverified
    </span>
  );
}

function Confidence({ value, verified }: { value: number; verified: boolean }) {
  // confidence is 0.0 until a verifier has run; `verified` tells the two apart.
  if (value <= 0 && !verified) return <p className="text-xs text-muted">Support score not computed for this claim.</p>;
  const pct = Math.round(Math.min(1, Math.max(0, value)) * 100);
  return (
    <div>
      <div className="flex items-center justify-between text-xs text-muted">
        <span>Support score</span>
        <span className="font-mono tabular-nums">{pct}%</span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-2">
        <div className={`h-full rounded-full ${verified ? "bg-ok" : "bg-warn"}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function SourceRow({
  source,
  sourceId,
  passages,
  loading,
  answered,
  onShow,
}: {
  source: Source | undefined;
  sourceId: string | null;
  passages: (ChunkView | undefined)[];
  loading: boolean;
  answered: boolean; // the chunks request succeeded, so a missing chunk is really gone
  onShow: () => void;
}) {
  const { token } = useToken();
  const [downloadError, setDownloadError] = useState<string | null>(null);
  if (!sourceId) {
    return <li className="rounded-lg border border-dashed border-line px-3 py-2 text-sm text-muted">Source deleted since this answer</li>;
  }
  const Icon = source?.source_type === "web" ? Globe : FileText;
  const found = passages.filter((p): p is ChunkView => p !== undefined);
  return (
    <li className="overflow-hidden rounded-lg border border-line">
      <div className="flex items-center gap-2 bg-surface-2/60 px-2.5 py-1.5">
        <button type="button" onClick={onShow} className="flex min-w-0 flex-1 items-center gap-2 text-left hover:text-accent" title="Show in sources">
          <Icon className="size-4 shrink-0 text-muted" />
          <span className="min-w-0 flex-1 truncate text-sm font-medium">
            {source ? displayName(source.filename, source.source_type) : "Unknown source"}
          </span>
        </button>
        {source && !(source.source_type === "web" && source.file_size_bytes === 0) && (
          <button
            type="button"
            onClick={() => {
              setDownloadError(null);
              downloadSource(source.id, token).catch((e) => setDownloadError(describeError(e)));
            }}
            className="rounded-md p-1 text-muted hover:bg-surface hover:text-text"
            title="Download original"
          >
            <Download className="size-4" />
          </button>
        )}
      </div>
      {downloadError && <p className="px-3 pt-2 text-xs text-bad">{downloadError}</p>}
      <div className="flex flex-col divide-y divide-line">
        {loading &&
          passages.map((_, i) => (
            <div key={i} className="flex flex-col gap-1.5 px-3 py-2.5">
              <div className="h-2.5 w-11/12 animate-pulse rounded bg-surface-2" />
              <div className="h-2.5 w-4/5 animate-pulse rounded bg-surface-2" />
              <div className="h-2.5 w-2/3 animate-pulse rounded bg-surface-2" />
            </div>
          ))}
        {!loading && found.map((p) => <Passage key={p.chunk_id} chunk={p} />)}
        {answered && found.length < passages.length && (
          <p className="px-3 py-2 text-xs text-muted">
            {passages.length - found.length === passages.length ? "The cited passage" : `${passages.length - found.length} cited passage(s)`} no
            longer exists — the source was re-ingested or changed since this answer.
          </p>
        )}
      </div>
    </li>
  );
}

function Passage({ chunk }: { chunk: ChunkView }) {
  const [expanded, setExpanded] = useState(false);
  const long = chunk.text.length > 420;
  const where = [chunk.page_number ? `p. ${chunk.page_number}` : null, chunk.section_path.join(" › ") || null]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="px-3 py-2.5">
      {where && <p className="mb-1 truncate text-xs font-medium text-muted" title={where}>{where}</p>}
      <p className={`text-[0.8125rem] leading-relaxed whitespace-pre-line ${expanded || !long ? "" : "line-clamp-6"}`}>{chunk.text}</p>
      {long && (
        <button type="button" onClick={() => setExpanded((e) => !e)} className="mt-1 text-xs font-medium text-accent hover:underline">
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}
