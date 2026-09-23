"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/admin/users", label: "Users" },
  { href: "/admin/notebooks", label: "Notebooks" },
  { href: "/admin/usage", label: "Usage" },
  { href: "/admin/audit", label: "Audit" },
];

export default function AdminLayout({ children }: { children: ReactNode }) {
  const path = usePathname();
  return (
    <main className="mx-auto flex w-full max-w-6xl flex-col gap-6 px-4 py-8 sm:px-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Admin</h1>
        <p className="mt-1 text-sm text-muted">Every account, notebook and LLM dollar, and the trail of what admins did.</p>
      </div>
      <nav className="flex gap-1 overflow-x-auto border-b border-line" aria-label="Admin sections">
        {TABS.map((t) => {
          const active = path.startsWith(t.href);
          return (
            <Link
              key={t.href}
              href={t.href}
              aria-current={active ? "page" : undefined}
              className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium whitespace-nowrap transition ${active ? "border-accent text-accent" : "border-transparent text-muted hover:text-text"}`}
            >
              {t.label}
            </Link>
          );
        })}
      </nav>
      {children}
    </main>
  );
}
