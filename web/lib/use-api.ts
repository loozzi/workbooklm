"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch, describeError } from "@/lib/api";
import { useToken } from "@/lib/token-store";

interface Snapshot<T> {
  key: string | null;
  path: string | null;
  data?: T;
  error?: string;
}

/**
 * GET `path` and keep the result. `path = null` means "nothing to load".
 *
 * State is only written from the promise callbacks — never synchronously in the
 * effect — and whether it is current is derived by comparing keys, so there is
 * no "reset to loading" setState to trip react-hooks/set-state-in-effect.
 * Data from an earlier load of the *same* path stays visible during a reload
 * (no flicker while polling); data from another path never does.
 */
export function useApi<T>(path: string | null, fetcher?: (path: string, token: string) => Promise<T>) {
  const { token, ready } = useToken();
  const [tick, setTick] = useState(0);
  const key = path && ready ? `${path}\n${token}\n${tick}` : null;
  const [snap, setSnap] = useState<Snapshot<T>>({ key: null, path: null });

  useEffect(() => {
    if (!key || !path) return;
    let live = true;
    (fetcher ?? ((p, t) => apiFetch<T>(p, { token: t })))(path, token).then(
      (data) => live && setSnap({ key, path, data }),
      (e) => live && setSnap((s) => ({ key, path, data: s.path === path ? s.data : undefined, error: describeError(e) })),
    );
    return () => {
      live = false;
    };
    // fetcher is expected to be a stable module-level function
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, path, token]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const mutate = useCallback((fn: (d: T) => T) => setSnap((s) => (s.data === undefined ? s : { ...s, data: fn(s.data) })), []);

  const samePath = snap.path === path;
  return {
    data: samePath ? snap.data : undefined,
    error: snap.key === key ? snap.error : undefined,
    loading: key !== null && snap.key !== key,
    reload,
    mutate,
  };
}
