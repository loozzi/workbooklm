"use client";

import { createContext, memo, useContext, useMemo, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { CITE_HREF, linkCitationMarkers, type CitationView } from "@/lib/citations";
import type { Source } from "@/lib/types";
import { CitationCard } from "@/components/citation-card";

interface ChipCtx {
  byN: Map<number, CitationView>;
  openN: number | null;
  toggle: (n: number, el: HTMLElement) => void;
}

const Ctx = createContext<ChipCtx>({ byN: new Map(), openN: null, toggle: () => {} });

// Module-level and therefore identity-stable. If this override were rebuilt
// whenever a citation arrived, React would see a new component type and
// remount every chip — detaching the element an open card is anchored to.
// The changing data comes through context instead.
const COMPONENTS: Components = {
  // `node` is pulled out so the hast node is not spread onto <a> as an attribute.
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  a({ href, children, node, ...rest }) {
    const m = href ? CITE_HREF.exec(href) : null;
    if (!m) {
      return (
        <a href={href} target="_blank" rel="noreferrer" {...rest}>
          {children}
        </a>
      );
    }
    return <CitationChip n={Number(m[1])} />;
  },
};

/**
 * An assistant answer: markdown, with every `[n]` marker turned into a chip
 * that opens the citation card.
 */
export function AnswerMarkdown({
  text,
  citations,
  notebookId,
  sources,
  streaming = false,
  onShowSource,
}: {
  text: string;
  notebookId: string;
  citations: CitationView[];
  sources: Map<string, Source>;
  streaming?: boolean;
  onShowSource: (sourceId: string) => void;
}) {
  const [open, setOpen] = useState<{ n: number; anchor: HTMLElement } | null>(null);
  const byN = useMemo(() => new Map(citations.map((c) => [c.n, c])), [citations]);
  const ctx = useMemo<ChipCtx>(
    () => ({
      byN,
      openN: open?.n ?? null,
      toggle: (n, el) => setOpen((o) => (o?.n === n ? null : { n, anchor: el })),
    }),
    [byN, open?.n],
  );

  return (
    <Ctx.Provider value={ctx}>
      <MarkdownBody text={text} streaming={streaming} />
      {open && (
        <CitationCard
          n={open.n}
          citation={byN.get(open.n)}
          anchor={open.anchor}
          notebookId={notebookId}
          sources={sources}
          onClose={() => setOpen(null)}
          onShowSource={onShowSource}
        />
      )}
    </Ctx.Provider>
  );
}

// Memoised on the text: opening a card re-renders chips through context
// without re-parsing the markdown.
const MarkdownBody = memo(function MarkdownBody({ text, streaming }: { text: string; streaming: boolean }) {
  const md = useMemo(() => linkCitationMarkers(text), [text]);
  return (
    <div className={`answer text-[0.9375rem] ${streaming ? "streaming" : ""}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
        {md}
      </ReactMarkdown>
    </div>
  );
});

const CHIP: Record<"verified" | "unverified" | "pending", string> = {
  verified: "bg-accent-soft text-accent hover:bg-accent hover:text-accent-fg",
  // Dimmed, not hidden: a claim below the verification threshold is still shown (D6).
  unverified: "bg-surface-2 text-muted ring-1 ring-inset ring-line hover:text-text",
  // The marker streamed in before its `citation` event, or its score has not landed.
  pending: "bg-surface-2 text-muted opacity-70",
};

function CitationChip({ n }: { n: number }): ReactNode {
  const { byN, openN, toggle } = useContext(Ctx);
  const c = byN.get(n);
  const state = !c || c.pending ? "pending" : c.verified ? "verified" : "unverified";
  const active = openN === n;
  return (
    <button
      type="button"
      onClick={(e) => toggle(n, e.currentTarget)}
      aria-label={`Citation ${n}${state === "unverified" ? " (unverified)" : ""}`}
      aria-expanded={active}
      title={c ? c.claim : undefined}
      className={`mx-[1px] inline-flex h-[1.2rem] min-w-[1.2rem] -translate-y-[0.1em] cursor-pointer items-center justify-center rounded-full px-1 align-middle font-mono text-[0.7rem] leading-none font-semibold transition ${
        active ? "bg-accent text-accent-fg" : CHIP[state]
      }`}
    >
      {n}
    </button>
  );
}
