"use client";

import { useState } from "react";
import { useApi } from "@/lib/use-api";
import type { AdminGroupBy, AdminUsageReport } from "@/lib/types";
import { AdminError } from "@/components/admin-error";
import { RangePicker, TotalsCards, UsageTable, WindowNote, operationRows, sinceFor, type Range, type UsageRow } from "@/components/usage";

const GROUPS: { value: AdminGroupBy; label: string; header: string }[] = [
  { value: "user", label: "By account", header: "Account" },
  { value: "model", label: "By model", header: "Model" },
  { value: "operation", label: "By step", header: "Step" },
];

/**
 * The whole ledger (GET /admin/usage). The `null` account group is real spend —
 * deleted accounts, eval and CLI runs — and is shown as its own row rather than
 * folded into someone else's.
 */
export default function AdminUsagePage() {
  const [range, setRange] = useState<Range>("30d");
  const [since, setSince] = useState<string | null>(() => sinceFor("30d"));
  const [groupBy, setGroupBy] = useState<AdminGroupBy>("user");
  const report = useApi<AdminUsageReport>(`/admin/usage?group_by=${groupBy}${since ? `&since=${encodeURIComponent(since)}` : ""}`);
  const data = report.data?.group_by === groupBy ? report.data : undefined;
  const group = GROUPS.find((g) => g.value === groupBy)!;

  let rows: UsageRow[] | undefined;
  if (data && groupBy === "operation") {
    rows = operationRows(data.groups.map((g) => ({ ...g, operation: g.key ?? "unknown" })));
  } else {
    rows = data?.groups.map((g) =>
      g.key === null
        ? { key: "other", label: "Other — deleted accounts, eval and CLI", other: true, figures: g }
        : { key: g.key, label: g.label ?? g.key, figures: g },
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex rounded-lg bg-surface-2 p-0.5" role="tablist" aria-label="Group by">
          {GROUPS.map((g) => (
            <button
              key={g.value}
              type="button"
              role="tab"
              aria-selected={groupBy === g.value}
              onClick={() => setGroupBy(g.value)}
              className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${groupBy === g.value ? "bg-surface text-text shadow-sm" : "text-muted hover:text-text"}`}
            >
              {g.label}
            </button>
          ))}
        </div>
        <RangePicker
          value={range}
          onChange={(r) => {
            setRange(r);
            setSince(sinceFor(r));
          }}
        />
      </div>
      <WindowNote since={data?.window.since} until={data?.window.until} />
      <AdminError error={report.error} />
      <TotalsCards totals={data?.totals} />
      <UsageTable title={group.label} nameHeader={group.header} rows={rows} total={data?.totals} empty="No LLM calls in this period." />
    </div>
  );
}
