"use client";

import { useState } from "react";
import { useToken } from "@/lib/token-store";
import { apiFetch } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";

export function TokenBar() {
  const { token, setToken, clear } = useToken();
  const [draft, setDraft] = useState("");
  const [me, setMe] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function test() {
    setError(null);
    setMe(null);
    try {
      const data = await apiFetch<{ email: string; role: string }>("/me", { token: draft || token });
      setMe(`${data.email} (${data.role})`);
    } catch (e) {
      setError(e instanceof Error ? `${(e as { code?: string }).code ?? "ERROR"}: ${e.message}` : "Unknown error");
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-zinc-200 bg-zinc-50 px-4 py-2">
      <span className="text-xs font-semibold text-zinc-600">TOKEN</span>
      <Input
        className="w-72"
        placeholder="dev:user@example.com (empty = local admin)"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
      />
      <Button onClick={() => setToken(draft)}>Save</Button>
      <Button variant="ghost" onClick={() => { clear(); setDraft(""); setMe(null); }}>Clear</Button>
      <Button variant="ghost" onClick={test}>Test via /me</Button>
      {token ? <Badge tone="ok">token saved</Badge> : <Badge>no token (local admin)</Badge>}
      {me && <Badge tone="ok">{me}</Badge>}
      {error && <Badge tone="bad">{error}</Badge>}
    </div>
  );
}
