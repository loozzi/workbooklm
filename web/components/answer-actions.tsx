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
  return (
    <span className="inline-flex items-center gap-1">
      <VariantSwitcher variantIndex={variantIndex} variants={variants} busy={busy} onSwitch={onSwitch} noun="answer" />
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

/**
 * `‹ 2 / 3 ›` over an answer's attempts or a question's edits (D41) — the same
 * control on both, since both switch the branch the conversation is on. Renders
 * nothing while there is only one.
 */
export function VariantSwitcher({
  variantIndex,
  variants,
  busy = false,
  onSwitch,
  noun,
}: {
  variantIndex: number | null | undefined;
  variants: AnswerVariant[] | undefined;
  busy?: boolean;
  onSwitch: (id: string) => void;
  noun: string; // "answer" / "version", for the buttons' labels
}) {
  const all = variants ?? [];
  const current = all.findIndex((v) => v.variant_index === variantIndex);
  if (all.length < 2 || current < 0) return null;

  return (
    <span className="inline-flex items-center gap-0.5">
      <Step
        label={`Previous ${noun}`}
        direction="previous"
        disabled={busy || current === 0}
        onClick={() => onSwitch(all[current - 1].id)}
      />
      <span className="px-0.5 tabular-nums">
        {current + 1} / {all.length}
      </span>
      <Step
        label={`Next ${noun}`}
        direction="next"
        disabled={busy || current === all.length - 1}
        onClick={() => onSwitch(all[current + 1].id)}
      />
    </span>
  );
}

function Step({
  label,
  direction,
  disabled,
  onClick,
}: {
  label: string;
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
      aria-label={label}
      className="inline-flex rounded p-0.5 transition hover:text-accent disabled:opacity-30"
    >
      <Icon className="size-3.5" />
    </button>
  );
}
