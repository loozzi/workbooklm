"use client";

import { useState } from "react";
import { formatDateTime, timeAgo } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import type { AdminAction, AuditLog, AuditTarget } from "@/lib/types";
import { AdminError } from "@/components/admin-error";
import { AdminTable, TD, TH } from "@/components/admin-table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const PAGE = 50;

const TARGETS: { value: AuditTarget | ""; label: string }[] = [
  { value: "", label: "All targets" },
  { value: "user", label: "Users" },
  { value: "notebook", label: "Notebooks" },
  { value: "source", label: "Sources" },
  { value: "chat_session", label: "Chats" },
];

function describe(a: AdminAction): string {
  const d = a.detail ?? {};
  if (a.action === "change_role" && d.from && d.to) return `role ${String(d.from)} → ${String(d.to)}`;
  if (typeof d.notebook_name === "string") return d.notebook_name;
  return a.target_id;
}

/**
 * The admin_actions trail (GET /admin/audit), newest first. Read-only: there is
 * no route that deletes a row. "Load more" asks for a larger page rather than an
 * offset, since the API pages by `limit` alone (max 500).
 */
export default function AdminAuditPage() {
  const [target, setTarget] = useState<AuditTarget | "">("");
  const [limit, setLimit] = useState(PAGE);
  const log = useApi<AuditLog>(`/admin/audit?limit=${limit}${target ? `&target_type=${target}` : ""}`);
  const actions = log.data?.actions;
  const total = log.data?.total ?? 0;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <select
          className="h-8 rounded-lg border border-line bg-surface px-2 text-xs"
          value={target}
          onChange={(e) => {
            setTarget(e.target.value as AuditTarget | "");
            setLimit(PAGE);
          }}
          aria-label="Target type"
        >
          {TARGETS.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </select>
        {log.data && (
          <p className="text-xs text-muted">
            {actions?.length} of {total} action{total === 1 ? "" : "s"}
          </p>
        )}
      </div>
      <AdminError error={log.error} />
      <AdminTable
        rows={actions}
        empty="No admin has acted on another account's data yet."
        head={
          <>
            <th className={TH}>When</th>
            <th className={TH}>Admin</th>
            <th className={TH}>Action</th>
            <th className={`${TH} w-full`}>Target</th>
            <th className={TH}>Owner</th>
          </>
        }
      >
        {actions?.map((a) => (
          <tr key={a.id}>
            <td className={`${TD} whitespace-nowrap text-muted`}>
              <span title={formatDateTime(a.created_at)}>{timeAgo(a.created_at)}</span>
            </td>
            <td className={`${TD} whitespace-nowrap`}>{a.admin.email}</td>
            <td className={TD}>
              <Badge tone={a.action.startsWith("delete") || a.action === "deactivate_user" ? "bad" : a.action.startsWith("read") ? "default" : "accent"}>
                {a.action.replaceAll("_", " ")}
              </Badge>
            </td>
            <td className={`${TD} max-w-0`}>
              <p className="truncate">
                <span className="text-muted">{a.target_type.replace("_", " ")} · </span>
                <span className={a.detail ? "" : "font-mono text-xs"}>{describe(a)}</span>
              </p>
            </td>
            <td className={`${TD} whitespace-nowrap text-muted`}>{a.target_owner?.email ?? "—"}</td>
          </tr>
        ))}
      </AdminTable>
      {actions && actions.length < total && limit < 500 && (
        <Button variant="secondary" size="sm" className="self-center" onClick={() => setLimit((l) => Math.min(l + PAGE, 500))} disabled={log.loading}>
          {log.loading ? "Loading…" : "Load more"}
        </Button>
      )}
    </div>
  );
}
