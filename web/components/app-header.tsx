"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { BookOpen, ChartColumn, KeyRound } from "lucide-react";
import { useToken } from "@/lib/token-store";
import { useDismiss } from "@/lib/use-dismiss";
import { apiFetch, describeError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";

export function AppHeader() {
  return (
    <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-line bg-surface/85 px-4 backdrop-blur sm:px-6">
      <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight">
        <span className="flex size-7 items-center justify-center rounded-lg bg-accent text-accent-fg">
          <BookOpen className="size-4" />
        </span>
        WorkbookLM
      </Link>
      <div className="flex items-center gap-2">
        <UsageLink />
        <AuthMenu />
      </div>
    </header>
  );
}

function UsageLink() {
  const active = usePathname().startsWith("/usage");
  return (
    <Link
      href="/usage"
      aria-current={active ? "page" : undefined}
      className={`inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium transition ${active ? "bg-accent-soft text-accent" : "text-muted hover:bg-surface-2 hover:text-text"}`}
    >
      <ChartColumn className="size-4" />
      <span className="hidden sm:inline">Usage</span>
    </Link>
  );
}

// The token lives behind a menu rather than in a bar across every page: it is
// set once per session, and the bar cost a row of screen on the chat view.
function AuthMenu() {
  const { token, setToken, clear } = useToken();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<string | null>(null); // null = mirror the saved token
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useDismiss(open, [ref], () => setOpen(false));

  const value = draft ?? token;

  async function test() {
    setTesting(true);
    setResult(null);
    try {
      const me = await apiFetch<{ email: string; role: string }>("/me", { token: value });
      setResult({ ok: true, text: `${me.email} · ${me.role}` });
    } catch (e) {
      setResult({ ok: false, text: describeError(e) });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div ref={ref} className="relative">
      <Button variant="secondary" size="sm" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <KeyRound className="size-3.5" />
        <span className="max-w-40 truncate">{token ? token : "Local admin"}</span>
      </Button>
      {open && (
        <div className="absolute right-0 mt-2 w-[min(22rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-4 shadow-xl">
          <p className="text-sm font-medium">Bearer token</p>
          <p className="mt-0.5 text-xs text-muted">
            <code className="font-mono">dev:you@example.com</code> for the dev verifier, or a Firebase ID token. Leave empty
            when the backend runs with auth disabled (local admin).
          </p>
          <Input
            className="mt-3 w-full font-mono text-xs"
            placeholder="empty = local admin"
            value={value}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                setToken(value.trim());
                setDraft(null);
              }
            }}
          />
          <div className="mt-3 flex flex-wrap gap-2">
            <Button size="sm" onClick={() => { setToken(value.trim()); setDraft(null); }} disabled={value.trim() === token}>
              Save
            </Button>
            <Button size="sm" variant="secondary" onClick={test} disabled={testing}>
              {testing ? "Testing…" : "Test /me"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => { clear(); setDraft(null); setResult(null); }} disabled={!token}>
              Clear
            </Button>
          </div>
          {result && (
            <div className="mt-3">
              <Badge tone={result.ok ? "ok" : "bad"} className="max-w-full whitespace-normal break-words">
                {result.text}
              </Badge>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
