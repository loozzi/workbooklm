"use client";

import Link from "next/link";
import { useRef, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { BookOpen, ChartColumn, KeyRound, ShieldCheck } from "lucide-react";
import { DEFAULT_PRESETS, useToken, type Identity } from "@/lib/token-store";
import { useMe } from "@/lib/use-me";
import { useDismiss } from "@/lib/use-dismiss";
import { apiFetch, describeError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";

export function AppHeader() {
  return (
    <header className="sticky top-0 z-30 flex h-12 items-center justify-between border-b border-line bg-surface/85 px-4 backdrop-blur sm:px-6">
      <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight">
        <span className="flex size-7 items-center justify-center rounded-lg bg-accent text-accent-fg">
          <BookOpen className="size-4" />
        </span>
        WorkbookLM
      </Link>
      <div className="flex items-center gap-2">
        <AdminLink />
        <UsageLink />
        <IdentitySwitch />
        <AuthMenu />
      </div>
    </header>
  );
}

function NavLink({ href, icon, label }: { href: string; icon: ReactNode; label: string }) {
  const active = usePathname().startsWith(href);
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={`inline-flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium transition ${active ? "bg-accent-soft text-accent" : "text-muted hover:bg-surface-2 hover:text-text"}`}
    >
      {icon}
      <span className="hidden sm:inline">{label}</span>
    </Link>
  );
}

function UsageLink() {
  return <NavLink href="/usage" icon={<ChartColumn className="size-4" />} label="Usage" />;
}

// Shown from what /me says, not from which side the switch is on: the backend's
// `users.role` is the authority (D17), and with auth disabled every request is
// the local admin whatever the switch shows.
function AdminLink() {
  const { data: me } = useMe();
  if (me?.role !== "admin") return null;
  return <NavLink href="/admin" icon={<ShieldCheck className="size-4" />} label="Admin" />;
}

const IDENTITIES: { id: Identity; label: string }[] = [
  { id: "user", label: "User" },
  { id: "admin", label: "Admin" },
];

/**
 * Flip between the two preset dev identities — a stand-in for signing in as
 * someone else until real sign-in exists. It only swaps the bearer token; what
 * that token may do is still decided by the backend.
 */
function IdentitySwitch() {
  const { presets, identity, setToken } = useToken();
  return (
    <div className="flex rounded-lg bg-surface-2 p-0.5" role="radiogroup" aria-label="Identity">
      {IDENTITIES.map(({ id, label }) => (
        <button
          key={id}
          type="button"
          role="radio"
          aria-checked={identity === id}
          title={presets[id]}
          onClick={() => setToken(presets[id])}
          className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${identity === id ? "bg-surface text-text shadow-sm" : "text-muted hover:text-text"}`}
        >
          {label}
        </button>
      ))}
    </div>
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
          <PresetFields />
        </div>
      )}
    </div>
  );
}

// The tokens behind the User | Admin switch. Saved on blur/Enter rather than per
// keystroke: editing the active preset re-signs in as it, and every keystroke
// would refetch every open view.
function PresetFields() {
  const { presets, setPreset } = useToken();
  return (
    <div className="mt-4 border-t border-line pt-3">
      <p className="text-sm font-medium">Switch presets</p>
      <p className="mt-0.5 text-xs text-muted">
        Needs the backend on <code className="font-mono">AUTH__PROVIDER=dev</code> with the admin email in{" "}
        <code className="font-mono">AUTH__BOOTSTRAP_ADMIN_EMAILS</code>.
      </p>
      {IDENTITIES.map(({ id, label }) => (
        <label key={`${id}:${presets[id]}`} className="mt-2 flex items-center gap-2 text-xs">
          <span className="w-12 shrink-0 text-muted">{label}</span>
          <Input
            className="h-8 w-full font-mono text-xs"
            defaultValue={presets[id]}
            placeholder={DEFAULT_PRESETS[id]}
            onBlur={(e) => e.target.value.trim() !== presets[id] && setPreset(id, e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          />
        </label>
      ))}
    </div>
  );
}
