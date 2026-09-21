import type { ReactNode } from "react";

type Tone = "default" | "ok" | "warn" | "bad";

const TONES: Record<Tone, string> = {
  default: "bg-zinc-100 text-zinc-800",
  ok: "bg-green-100 text-green-800",
  warn: "bg-amber-100 text-amber-800",
  bad: "bg-red-100 text-red-800",
};

export function Badge({ children, tone = "default" }: { children: ReactNode; tone?: Tone }) {
  return (
    <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${TONES[tone]}`}>
      {children}
    </span>
  );
}
