// /web/components/ui/confirm-popover.tsx
"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useDismiss } from "@/lib/use-dismiss";
import { Button } from "@/components/ui/button";

const WIDTH = 256; // matches w-64 below — needed before the node has laid out
const MARGIN = 8; // clearance kept from every viewport edge

/**
 * A destructive-action confirmation anchored to its trigger, in place of a
 * blocking native confirm(): it opens right next to the button that raised
 * it instead of jumping the whole screen to a centered modal. Portaled to
 * <body> with viewport-fixed coordinates rather than absolutely positioned
 * in place — a source/session row scrolls inside an `overflow-y-auto` list,
 * which also clips `overflow-x`, so a locally-positioned popover gets its
 * long URL/title text cut off (see the notebook/source delete confirms).
 */
export function ConfirmPopover({
  message,
  confirmLabel = "Delete",
  onConfirm,
  children,
}: {
  message: ReactNode;
  confirmLabel?: string;
  onConfirm: () => void;
  children: (open: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  // Computed from the trigger's actual on-screen position once mounted, not
  // guessed up front — flipped or clamped so it never runs off the viewport.
  const [pos, setPos] = useState<{ top: number; left: number; above: boolean } | null>(null);
  const triggerRef = useRef<HTMLDivElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  useDismiss(open, [triggerRef, popoverRef], () => setOpen(false));

  useLayoutEffect(() => {
    if (!open) return;
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const height = popoverRef.current?.getBoundingClientRect().height ?? 0;
    const above = rect.bottom + height + MARGIN > window.innerHeight;
    setPos({
      top: above ? rect.top - height - 6 : rect.bottom + 6,
      left: Math.min(Math.max(rect.right - WIDTH, MARGIN), window.innerWidth - WIDTH - MARGIN),
      above,
    });
    // `popoverRef` is already mounted here: this effect and the portal's own
    // commit land in the same pass, so the height read above is the real one.
  }, [open]);

  return (
    <div ref={triggerRef} className="inline-flex">
      {children(() => setOpen(true))}
      {open &&
        createPortal(
          <div
            ref={popoverRef}
            role="alertdialog"
            aria-modal="true"
            style={{ top: pos?.top ?? -9999, left: pos?.left ?? -9999 }}
            className="fixed z-50 w-64 rounded-xl border border-line bg-surface p-3 text-left shadow-xl"
          >
            <p className="text-sm text-text">{message}</p>
            <div className="mt-3 flex justify-end gap-2">
              <Button variant="secondary" size="sm" onClick={() => setOpen(false)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                size="sm"
                onClick={() => {
                  setOpen(false);
                  onConfirm();
                }}
              >
                {confirmLabel}
              </Button>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
