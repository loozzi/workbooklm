"use client";

import { ChevronLeft, ChevronRight, RotateCw } from "lucide-react";

import type { AnswerVariant } from "@/lib/types";

/**
 * The controls on a finished answer: switch between attempts, or ask for another.
 *
 * Switching is a branch change, not a text swap — each attempt carries whatever was
 * asked after it (D40) — so the parent refetches the transcript rather than this
 * component holding any of it. That is also why a variant carries only its id and
 * number: there is nothing here to render from the other attempts.
 */
export function AnswerActions({
  variantIndex,
  variants,
  busy = false,
  onSwitch,
  onRetry,
}: {
  variantIndex: number | null | undefined;
  variants: AnswerVariant[] | undefined;
  busy?: boolean;
  onSwitch: (answerId: string) => void;
  onRetry: () => void;
}) {
  const all = variants ?? [];
  const current = all.findIndex((v) => v.variant_index === variantIndex);
  const hasSiblings = all.length > 1 && current >= 0;

  return (
    <span className="inline-flex items-center gap-1">
      {hasSiblings && (
        <span className="inline-flex items-center gap-0.5">
          <Step
            direction="previous"
            disabled={busy || current === 0}
            onClick={() => onSwitch(all[current - 1].id)}
          />
          <span className="px-0.5 tabular-nums">
            {current + 1} / {all.length}
          </span>
          <Step
            direction="next"
            disabled={busy || current === all.length - 1}
            onClick={() => onSwitch(all[current + 1].id)}
          />
        </span>
      )}
      <button
        type="button"
        onClick={onRetry}
        disabled={busy}
        title="Answer again"
        aria-label="Answer again"
        className="inline-flex items-center gap-1 rounded px-1 py-0.5 transition hover:text-accent disabled:opacity-50"
      >
        {/* Never a spinner: `busy` is true for every answer in the transcript while
            any one run is going, so a spinner here would set all of them turning.
            The answer being retried is not on screen anyway — it is cut away while
            its replacement streams, and the live bubble is what shows progress. */}
        <RotateCw className="size-3.5" />
      </button>
    </span>
  );
}

function Step({
  direction,
  disabled,
  onClick,
}: {
  direction: "previous" | "next";
  disabled: boolean;
  onClick: () => void;
}) {
  const Icon = direction === "previous" ? ChevronLeft : ChevronRight;
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={`${direction === "previous" ? "Previous" : "Next"} answer`}
      className="inline-flex rounded p-0.5 transition hover:text-accent disabled:opacity-30"
    >
      <Icon className="size-3.5" />
    </button>
  );
}
