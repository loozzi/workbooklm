"use client";

import { useState } from "react";
import { useApi } from "@/lib/use-api";
import type { AccountUsageReport } from "@/lib/types";
import { Alert } from "@/components/ui/alert";
import { RangePicker, TotalsCards, UsageTable, WindowNote, operationRows, sinceFor, withSince, type Range } from "@/components/usage";

/**
 * The caller's LLM spend across notebooks (GET /me/usage). A deleted notebook's
 * spend is still on the bill — the ledger keeps it with the notebook link nulled —
 * so it shows as one "Other" row rather than vanishing.
 */
export default function UsagePage() {
  const [range, setRange] = useState<Range>("30d");
  const [since, setSince] = useState<string | null>(() => sinceFor("30d"));
  const report = useApi<AccountUsageReport>(withSince("/me/usage", since));
  const data = report.data;

  const notebooks = data?.by_notebook.map((n) =>
    n.notebook_id
      ? { key: n.notebook_id, label: n.name ?? "Untitled notebook", href: `/usage/${n.notebook_id}`, figures: n }
      : { key: "other", label: "Other — deleted notebooks", other: true, figures: n },
  );

  return (
    <main className="mx-auto flex w-full max-w-5xl flex-col gap-6 px-4 py-8 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Usage</h1>
          <p className="mt-1 text-sm text-muted">What your questions cost in LLM calls, by notebook.</p>
          <WindowNote since={data?.window.since} until={data?.window.until} />
        </div>
        <RangePicker
          value={range}
          onChange={(r) => {
            setRange(r);
            setSince(sinceFor(r));
          }}
        />
      </div>

      {report.error && <Alert>{report.error}</Alert>}

      <TotalsCards totals={data?.totals} />

      <UsageTable
        title="By notebook"
        nameHeader="Notebook"
        rows={notebooks}
        total={data?.totals}
        empty="No LLM calls in this period."
      />
      <UsageTable
        title="By pipeline step"
        nameHeader="Step"
        rows={operationRows(data?.by_operation)}
        total={data?.totals}
        empty="No LLM calls in this period."
      />
    </main>
  );
}
