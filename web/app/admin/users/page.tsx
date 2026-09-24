"use client";

import { useState } from "react";
import { apiFetch, describeError } from "@/lib/api";
import { formatCost, formatDateTime, timeAgo } from "@/lib/format";
import { useToken } from "@/lib/token-store";
import { useApi } from "@/lib/use-api";
import { useMe } from "@/lib/use-me";
import type { AdminUser } from "@/lib/types";
import { AdminError } from "@/components/admin-error";
import { AdminTable, TD, TH } from "@/components/admin-table";
import { Badge } from "@/components/ui/badge";

/**
 * Every account (GET /admin/users) with the one write the admin area has:
 * role and active status (PATCH /admin/users/{id}). The backend refuses a change
 * to your own row and the removal of the last active admin; your own row is
 * disabled here too, but the 409 is the rule — this is only the courtesy.
 */
export default function AdminUsersPage() {
  const { token } = useToken();
  const { data: me } = useMe();
  const users = useApi<AdminUser[]>("/admin/users");
  const [busy, setBusy] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; text: string } | null>(null);

  async function change(user: AdminUser, body: Partial<Pick<AdminUser, "role" | "is_active">>) {
    setBusy(user.id);
    setRowError(null);
    try {
      const updated = await apiFetch<AdminUser>(`/admin/users/${user.id}`, { token, method: "PATCH", json: body });
      users.mutate((list) => list.map((u) => (u.id === updated.id ? updated : u)));
    } catch (e) {
      setRowError({ id: user.id, text: describeError(e) });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <AdminError error={users.error} />
      <AdminTable
        rows={users.data}
        empty="No accounts yet — a user exists after their first signed-in request."
        head={
          <>
            <th className={`${TH} w-full`}>Account</th>
            <th className={TH}>Role</th>
            <th className={TH}>Status</th>
            <th className={`${TH} text-right`}>Notebooks</th>
            <th className={`${TH} text-right`}>Spend</th>
            <th className={TH}>Last seen</th>
          </>
        }
      >
        {users.data?.map((u) => {
          const self = u.id === me?.id;
          const disabled = self || busy === u.id;
          return (
            <tr key={u.id} className={u.is_active ? "" : "opacity-60"}>
              <td className={`${TD} max-w-0`}>
                <p className="truncate font-medium">
                  {u.email} {self && <Badge tone="accent">you</Badge>}
                </p>
                {u.display_name && <p className="truncate text-xs text-muted">{u.display_name}</p>}
                {rowError?.id === u.id && <p className="mt-1 text-xs text-bad">{rowError.text}</p>}
              </td>
              <td className={TD}>
                <select
                  className="h-8 rounded-lg border border-line bg-surface px-2 text-xs disabled:opacity-45"
                  value={u.role}
                  disabled={disabled}
                  onChange={(e) => change(u, { role: e.target.value as AdminUser["role"] })}
                  aria-label={`Role of ${u.email}`}
                >
                  <option value="user">user</option>
                  <option value="admin">admin</option>
                </select>
              </td>
              <td className={TD}>
                <button
                  type="button"
                  role="switch"
                  aria-checked={u.is_active}
                  aria-label={`${u.email} is ${u.is_active ? "active" : "disabled"}`}
                  disabled={disabled}
                  onClick={() => change(u, { is_active: !u.is_active })}
                  className="disabled:opacity-45"
                >
                  <Badge tone={u.is_active ? "ok" : "bad"}>{u.is_active ? "Active" : "Disabled"}</Badge>
                </button>
              </td>
              <td className={`${TD} text-right tabular-nums`}>{u.notebook_count}</td>
              <td className={`${TD} text-right tabular-nums`}>{formatCost(u.cost_usd)}</td>
              <td className={`${TD} whitespace-nowrap text-muted`}>
                {u.last_seen_at ? <span title={formatDateTime(u.last_seen_at)}>{timeAgo(u.last_seen_at)}</span> : "—"}
              </td>
            </tr>
          );
        })}
      </AdminTable>
    </div>
  );
}
