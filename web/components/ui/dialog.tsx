"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

// Native <dialog>: focus trapping, Escape and the backdrop come from the
// browser instead of a dependency.
export function Dialog({
  open,
  onClose,
  title,
  size = "sm",
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  size?: "sm" | "lg"; // lg: a report rather than a form
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    else if (!open && el.open) el.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose(); // click on the backdrop
      }}
      className={`m-auto ${size === "lg" ? "w-[min(56rem,calc(100vw-2rem))]" : "w-[min(28rem,calc(100vw-2rem))]"} max-h-[calc(100dvh-2rem)] flex-col rounded-2xl border border-line bg-surface p-0 text-text shadow-2xl backdrop:bg-black/40 backdrop:backdrop-blur-[2px] open:flex`}
    >
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-line px-5 py-3.5">
        <h2 className="min-w-0 truncate text-base font-semibold">{title}</h2>
        <button type="button" onClick={onClose} className="rounded-md p-1 text-muted hover:bg-surface-2" aria-label="Close">
          <X className="size-4" />
        </button>
      </div>
      {/* The body scrolls, the title bar stays: a long report must not push Close away. */}
      <div className="min-h-0 overflow-y-auto overscroll-contain p-5">{children}</div>
    </dialog>
  );
}
