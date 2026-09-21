"use client";

import Link from "next/link";
import { useToken } from "@/lib/token-store";
import { apiFetch, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardBody } from "@/components/ui/card";

export function NotebookList({
  items,
  onDeleted,
  onError,
}: {
  items: { id: string; name: string; description: string | null }[];
  onDeleted: (id: string) => void;
  onError: (msg: string) => void;
}) {
  const { token } = useToken();

  async function remove(id: string) {
    if (!confirm("Delete this notebook and everything in it?")) return;
    try {
      await apiFetch<void>(`/notebooks/${id}`, { token, method: "DELETE" });
      onDeleted(id);
    } catch (e) {
      onError(e instanceof ApiError ? `${e.code}: ${e.message}` : "Unknown error");
    }
  }

  if (items.length === 0) return <p className="text-sm text-zinc-500">No notebooks yet — create one.</p>;
  return (
    <div className="flex flex-col gap-2">
      {items.map((nb) => (
        <Card key={nb.id}>
          <CardBody>
            <div className="flex items-center justify-between gap-4">
              <div>
                <Link className="font-medium underline" href={`/notebooks/${nb.id}`}>
                  {nb.name}
                </Link>
                {nb.description && <p className="text-sm text-zinc-500">{nb.description}</p>}
              </div>
              <Button variant="danger" onClick={() => remove(nb.id)}>Delete</Button>
            </div>
          </CardBody>
        </Card>
      ))}
    </div>
  );
}
