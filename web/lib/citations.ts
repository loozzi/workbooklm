import type { HistoryCitation } from "@/lib/types";
import type { WireCitation } from "@/lib/use-chat-thread";

// One shape for both places a citation comes from: the live SSE `citation`
// event and the persisted message history. They carry the same facts under
// different names (index/ordinal, parallel id arrays/nested chunks).
export interface CitationView {
  n: number;
  claim: string;
  confidence: number;
  verified: boolean;
  // Scored later: the chip shows "checking", not "unverified", until it is.
  pending: boolean;
  // source_id is null when the source has been deleted since the answer —
  // the citation outlives the document.
  chunks: { chunkId: string; sourceId: string | null }[];
}

export function fromWire(c: WireCitation): CitationView {
  return {
    n: c.index,
    claim: c.claim,
    confidence: c.confidence,
    verified: c.verified,
    pending: !!c.pending,
    chunks: c.source_chunk_ids.map((chunkId, i) => ({ chunkId, sourceId: c.source_ids[i] ?? null })),
  };
}

export function fromHistory(c: HistoryCitation): CitationView {
  return {
    n: c.ordinal,
    claim: c.claim,
    confidence: c.confidence,
    verified: c.verified,
    pending: false,
    chunks: c.chunks.map((k) => ({ chunkId: k.chunk_id, sourceId: k.source_id })),
  };
}

// `[3]` → a markdown link the renderer turns into a citation chip. The
// lookahead leaves real links (`[3](…)`) and footnote-ish `[3]:` alone; code
// spans are skipped so an array index in a snippet stays literal.
const MARKER = /\[(\d{1,3})\](?![(:])/g;

export function linkCitationMarkers(markdown: string): string {
  return markdown
    .split(/(```[\s\S]*?```|`[^`\n]*`)/g)
    .map((part, i) => (i % 2 === 1 ? part : part.replace(MARKER, "[$1](#cite-$1)")))
    .join("");
}

export const CITE_HREF = /^#cite-(\d+)$/;
