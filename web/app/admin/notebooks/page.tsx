"use client";

import Link from "next/link";
import { formatDateTime, timeAgo } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import type { AdminNotebook } from "@/lib/types";
import { AdminError } from "@/components/admin-error";
import { AdminTable, TD, TH } from "@/components/admin-table";

/**
 * Every notebook, whoever owns it (GET /admin/notebooks). Listing writes no audit
 * row; opening one you do not own does — `owned_notebook` records the read.
 */
export default function AdminNotebooksPage() {
  const notebooks = useApi<AdminNotebook[]>("/admin/notebooks");
  return (
    <div className="flex flex-col gap-4">
      <AdminError error={notebooks.error} />
      <AdminTable
        rows={notebooks.data}
        empty="No notebooks yet."
        head={
          <>
            <th className={`${TH} w-full`}>Notebook</th>
            <th className={TH}>Owner</th>
            <th className={`${TH} text-right`}>Sources</th>
            <th className={TH}>Updated</th>
          </>
        }
      >
        {notebooks.data?.map((n) => (
          <tr key={n.id} className="hover:bg-surface-2/60">
            <td className={`${TD} max-w-0`}>
              <Link href={`/notebooks/${n.id}`} className="block truncate font-medium hover:text-accent" title="Opening another account's notebook is audited">
                {n.name}
              </Link>
              {n.description && <p className="truncate text-xs text-muted">{n.description}</p>}
            </td>
            <td className={`${TD} whitespace-nowrap text-muted`}>{n.owner.email}</td>
            <td className={`${TD} text-right tabular-nums`}>{n.source_count}</td>
            <td className={`${TD} whitespace-nowrap text-muted`}>
              <span title={formatDateTime(n.updated_at)}>{timeAgo(n.updated_at)}</span>
            </td>
          </tr>
        ))}
      </AdminTable>
    </div>
  );
}
