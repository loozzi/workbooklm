import type { ReactNode } from "react";

/** The frame every admin list shares: skeleton while loading, a line when empty. */
export function AdminTable({
  head,
  rows,
  empty,
  children,
}: {
  head: ReactNode;
  rows: unknown[] | undefined;
  empty: string;
  children: ReactNode;
}) {
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-surface">
      {!rows ? (
        <div className="flex flex-col gap-2 p-4">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-8 animate-pulse rounded bg-surface-2" />
          ))}
        </div>
      ) : rows.length === 0 ? (
        <p className="px-4 py-6 text-center text-sm text-muted">{empty}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-muted">{head}</tr>
            </thead>
            <tbody className="divide-y divide-line">{children}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export const TH = "px-4 py-2 font-medium whitespace-nowrap";
export const TD = "px-4 py-2.5";
