"use client";

import { useLayoutEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { Download, FileText, Globe, LoaderCircle, Quote, ShieldAlert, ShieldCheck, X } from "lucide-react";
import type { CitationView } from "@/lib/citations";
import type { Source } from "@/lib/types";
import { displayName } from "@/lib/format";
import { useDismiss } from "@/lib/use-dismiss";

const CARD_W = 360;
const GAP = 8;
const MARGIN = 12;

/**
 * The card a citation chip opens: the claim, whether the verifier accepted it,
 * and which sources back it.
 *
 * No chunk text: the API returns chunk ids only (the text lives in Qdrant and
 * no route serves it), so the card names the source and lets the reader jump
 * to it in the sources panel or download the original.
 */
export function CitationCard({
  citation,
  n,
  anchor,
  sources,
  onClose,
  onShowSource,
}: {
  citation: CitationView | undefined; // undefined while the event has not arrived yet
  n: number;
  anchor: HTMLElement;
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
      const h = card.offsetHeight;
      const left = Math.min(Math.max(r.left + r.width / 2 - w / 2, MARGIN), vw - w - MARGIN);
      const below = r.bottom + GAP;
      const fitsBelow = below + h <= vh - MARGIN;
      const top = fitsBelow || r.top - GAP - h < MARGIN ? below : r.top - GAP - h;
      card.style.width = `${w}px`;
      card.style.left = `${left}px`;
      card.style.top = `${top}px`;
      card.style.visibility = "visible";
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true); // capture: the chat scroller, not the window, scrolls
    const ro = new ResizeObserver(place); // content height changes when the citation arrives
    ro.observe(card);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
      ro.disconnect();
    };
  }, [anchor]);

  // One row per source, however many of its chunks the claim rests on.
  const bySource = new Map<string | null, number>();
  for (const c of citation?.chunks ?? []) bySource.set(c.sourceId, (bySource.get(c.sourceId) ?? 0) + 1);

  return createPortal(
    <div
      ref={cardRef}
      role="dialog"
      aria-label={`Citation ${n}`}
      style={{ position: "fixed", visibility: "hidden", top: 0, left: 0 }}
      className="z-50 rounded-xl border border-line bg-surface text-text shadow-2xl shadow-black/15"
    >
      <div className="flex items-center gap-2 border-b border-line px-4 py-2.5">
        <span className="flex size-6 items-center justify-center rounded-full bg-accent text-xs font-semibold text-accent-fg">{n}</span>
        <span className="text-sm font-medium">Citation</span>
        {citation && <VerifiedBadge verified={citation.verified} />}
        <button type="button" onClick={onClose} className="ml-auto rounded-md p-1 text-muted hover:bg-surface-2" aria-label="Close citation">
          <X className="size-4" />
        </button>
      </div>

      {!citation ? (
        <div className="flex items-center gap-2 px-4 py-4 text-sm text-muted">
          <LoaderCircle className="size-4 animate-spin" /> Matching this marker to its source…
        </div>
      ) : (
        <div className="flex max-h-[60vh] flex-col gap-3 overflow-y-auto px-4 py-3">
          <figure className="relative rounded-lg bg-surface-2 px-3 py-2.5 pl-8 text-sm leading-relaxed">
            <Quote className="absolute top-2.5 left-2.5 size-3.5 text-muted" />
            {citation.claim}
          </figure>

          <Confidence value={citation.confidence} verified={citation.verified} />

          <div>
            <p className="mb-1.5 text-xs font-medium tracking-wide text-muted uppercase">
              {bySource.size === 1 ? "Source" : `Sources (${bySource.size})`}
            </p>
            <ul className="flex flex-col gap-1.5">
              {[...bySource].map(([sourceId, passages]) => (
                <SourceRow
                  key={sourceId ?? "deleted"}
                  source={sourceId ? sources.get(sourceId) : undefined}
                  sourceId={sourceId}
                  passages={passages}
                  onShow={() => {
                    if (sourceId) onShowSource(sourceId);
                    onClose();
                  }}
                />
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>,
    document.body,
  );
}

function VerifiedBadge({ verified }: { verified: boolean }) {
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
  onShow,
}: {
  source: Source | undefined;
  sourceId: string | null;
  passages: number;
  onShow: () => void;
}) {
  if (!sourceId) {
    return <li className="rounded-lg border border-dashed border-line px-3 py-2 text-sm text-muted">Source deleted since this answer</li>;
  }
  const Icon = source?.source_type === "web" ? Globe : FileText;
  return (
    <li className="flex items-center gap-2 rounded-lg border border-line px-2.5 py-2">
      <button type="button" onClick={onShow} className="flex min-w-0 flex-1 items-center gap-2 text-left hover:text-accent" title="Show in sources">
        <Icon className="size-4 shrink-0 text-muted" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">
            {source ? displayName(source.filename, source.source_type) : "Unknown source"}
          </span>
          <span className="block text-xs text-muted">
            {passages} passage{passages === 1 ? "" : "s"} cited{source ? ` · ${source.source_type.toUpperCase()}` : ""}
          </span>
        </span>
      </button>
      {source && (
        <a href={`/api/sources/${source.id}/download`} className="rounded-md p-1.5 text-muted hover:bg-surface-2 hover:text-text" title="Download original">
          <Download className="size-4" />
        </a>
      )}
    </li>
  );
}
