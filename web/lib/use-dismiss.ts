"use client";

import { useEffect, useEffectEvent, type RefObject } from "react";

// Close a popover on Escape or on a mousedown outside every ref given.
// Refs, not elements: the check reads .current at event time, after the
// popover has mounted.
export function useDismiss(open: boolean, refs: RefObject<HTMLElement | null>[], onDismiss: () => void) {
  const dismiss = useEffectEvent(onDismiss);
  const inside = useEffectEvent((t: Node) => refs.some((r) => r.current?.contains(t)));

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!inside(e.target as Node)) dismiss();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") dismiss();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
}
