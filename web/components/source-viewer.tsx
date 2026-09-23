"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { Download, ExternalLink, FileText, Globe, LoaderCircle } from "lucide-react";
import { useToken } from "@/lib/token-store";
import { describeError, downloadSource, sourceUrl } from "@/lib/api";
import { displayName, formatBytes } from "@/lib/format";
import type { Source } from "@/lib/types";
import { Dialog } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Alert } from "@/components/ui/alert";

// Above this a text source is downloaded rather than previewed: the viewer reads the
// whole file into one string and lays it out at once, which is fine for notes and
// articles and a frozen tab for a multi-megabyte log. PDFs have no cap — the
// browser's viewer pages through them itself.
const MAX_TEXT_PREVIEW_BYTES = 5 * 1024 * 1024;

// Whether this browser shows a PDF in a frame. False on most phones, where a PDF in
// an iframe downloads anyway or renders one blank page. `true` on the server and on
// browsers that predate the property: assume the common case, and let the viewer's
// own error fallback catch the rest.
const noSubscribe = () => () => {};
function pdfViewerEnabled(): boolean {
  return (navigator as Navigator & { pdfViewerEnabled?: boolean }).pdfViewerEnabled ?? true;
}

/**
 * Whether a source opens in the viewer. Everything that returns false is downloaded
 * instead — the caller hides the preview action — so a source the viewer cannot show
 * never opens a modal only to say so. A new source type is not previewable until
 * `Content` learns to draw it.
 */
export function usePreviewable(): (source: Source) => boolean {
  const pdf = useSyncExternalStore(noSubscribe, pdfViewerEnabled, () => true);
  return (source) => {
    if (source.source_type === "web" && source.file_size_bytes === 0) return false; // not fetched yet
    if (source.source_type === "pdf") return pdf;
    if (source.source_type === "text" || source.source_type === "web") return source.file_size_bytes <= MAX_TEXT_PREVIEW_BYTES;
    return false;
  };
}

type View =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "pdf"; url: string }
  | { kind: "html"; html: string }
  | { kind: "markdown"; text: string }
  | { kind: "text"; text: string };

// A link in a previewed document leaves the app rather than replacing it.
const MARKDOWN: Components = {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  a: ({ node, ...rest }) => <a {...rest} target="_blank" rel="noreferrer" />,
};

/**
 * A source, shown in a modal instead of downloaded.
 *
 * The bytes come straight from the object store through a URL signed to display
 * (`?inline=true`), as a download's do — the API never carries them. A PDF goes to
 * the browser's own viewer; anything else is fetched and drawn here by the type the
 * store answers with, because a web source may be archived as HTML or as Markdown.
 */
export function SourceViewer({ source, onClose }: { source: Source | null; onClose: () => void }) {
  const web = source?.source_type === "web";
  const Icon = web ? Globe : FileText;

  return (
    <Dialog
      open={source !== null}
      onClose={onClose}
      size="xl"
      bodyClassName="flex h-[min(80dvh,56rem)] flex-col"
      title={
        <span className="flex min-w-0 items-center gap-2">
          <Icon className="size-4 shrink-0 text-muted" />
          <span className="truncate">{source ? displayName(source) : ""}</span>
        </span>
      }
    >
      {/* Keyed by source, so opening another one starts from a fresh "loading"
          rather than flashing the previous document while the new one arrives. */}
      {source && <Content key={source.id} source={source} />}
    </Dialog>
  );
}

function Content({ source }: { source: Source }) {
  const { token } = useToken();
  const [view, setView] = useState<View>({ kind: "loading" });
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const web = source.source_type === "web";
  const download = () => downloadSource(source.id, token).catch((e) => setDownloadError(describeError(e)));

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const url = await sourceUrl(source.id, token, { inline: true });
        if (source.source_type === "pdf") {
          if (!cancelled) setView({ kind: "pdf", url });
          return;
        }
        const res = await fetch(url);
        if (!res.ok) throw new Error(`The file could not be read (status ${res.status}).`);
        const type = res.headers.get("content-type") ?? "";
        const text = await res.text();
        if (cancelled) return;
        if (type.startsWith("text/html")) setView({ kind: "html", html: withBase(text, source) });
        else if (type.startsWith("text/markdown")) setView({ kind: "markdown", text });
        else setView({ kind: "text", text });
      } catch (e) {
        if (!cancelled) setView({ kind: "error", message: describeError(e) });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [source, token]);

  return (
    <>
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line px-5 py-2 text-xs text-muted">
        <span className="min-w-0 flex-1 truncate" title={source.filename}>
          {web ? source.filename : `${source.filename} · ${formatBytes(source.file_size_bytes)}`}
        </span>
        {web && (
          <a
            href={source.filename}
            target="_blank"
            rel="noreferrer"
            className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 font-medium text-text hover:bg-surface-2"
          >
            <ExternalLink className="size-3.5" /> Open page
          </a>
        )}
        <Button
          size="sm"
          variant="secondary"
          onClick={download}
        >
          <Download className="size-3.5" /> Download
        </Button>
      </div>
      {downloadError && (
        <div className="px-5 pt-3">
          <Alert onClose={() => setDownloadError(null)}>{downloadError}</Alert>
        </div>
      )}
      <div className="min-h-0 flex-1">
        <Body view={view} title={displayName(source)} onDownload={download} />
      </div>
    </>
  );
}

function Body({ view, title, onDownload }: { view: View; title: string; onDownload: () => void }) {
  switch (view.kind) {
    case "loading":
      return (
        <div className="flex h-full items-center justify-center text-muted">
          <LoaderCircle className="size-5 animate-spin" />
        </div>
      );
    case "error":
      // Known only after trying (a store with no CORS rule, a file gone missing), so
      // it cannot be hidden up front like `usePreviewable`'s cases. Not an automatic
      // download: the click that opened this is spent by now, and a tab opened after
      // an await is what popup blockers exist to stop.
      return (
        <div className="flex h-full flex-col items-center justify-center gap-3 p-5 text-center">
          <p className="text-sm font-medium">This file can&apos;t be previewed here.</p>
          <p className="max-w-md text-xs break-words text-muted">{view.message}</p>
          <Button size="sm" onClick={onDownload}>
            <Download className="size-3.5" /> Download instead
          </Button>
        </div>
      );
    case "pdf":
      return <iframe src={view.url} title={title} className="size-full border-0" />;
    case "html":
      // Sandboxed with no `allow-scripts` and no `allow-same-origin`: an archived
      // page is someone else's markup, shown for reading, and must not run. Popups
      // are allowed only so its links (sent to a new tab by <base>) still open.
      return (
        <iframe
          srcDoc={view.html}
          title={title}
          sandbox="allow-popups allow-popups-to-escape-sandbox"
          className="size-full border-0 bg-white"
        />
      );
    case "markdown":
      return (
        <div className="h-full overflow-y-auto overscroll-contain px-6 py-5">
          <div className="answer mx-auto max-w-3xl text-[0.9375rem]">
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN}>
              {view.text}
            </ReactMarkdown>
          </div>
        </div>
      );
    case "text":
      return (
        <pre className="h-full overflow-auto overscroll-contain px-6 py-5 font-mono text-[0.8125rem] leading-relaxed whitespace-pre-wrap break-words">
          {view.text}
        </pre>
      );
  }
}

// An archived page's relative links, stylesheets and images point at its own site;
// with no base they would resolve against the viewer's about:srcdoc and all break.
// `target=_blank` sends a clicked link out of the sandbox into a tab of its own.
function withBase(html: string, source: Source): string {
  if (source.source_type !== "web") return html;
  const base = `<base href="${source.filename.replace(/"/g, "&quot;")}" target="_blank">`;
  return /<head[^>]*>/i.test(html) ? html.replace(/<head[^>]*>/i, (m) => m + base) : base + html;
}
