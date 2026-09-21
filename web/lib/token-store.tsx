"use client";

import { createContext, useContext, useSyncExternalStore, type ReactNode } from "react";

const STORAGE_KEY = "workbooklm.token";

interface TokenCtx {
  token: string;
  // False during SSR and hydration, when localStorage cannot be read yet.
  // Data hooks wait for it: fetching with "" first would fire an
  // unauthenticated request that flashes a 401 before the real one lands.
  ready: boolean;
  setToken: (t: string) => void;
  clear: () => void;
}

const Ctx = createContext<TokenCtx>({ token: "", ready: false, setToken: () => {}, clear: () => {} });

// localStorage is an external store, so it is read with useSyncExternalStore
// rather than copied into state by an effect (which renders twice and trips
// react-hooks/set-state-in-effect).
const listeners = new Set<() => void>();

function subscribe(cb: () => void) {
  listeners.add(cb);
  window.addEventListener("storage", cb); // another tab changed the token
  return () => {
    listeners.delete(cb);
    window.removeEventListener("storage", cb);
  };
}

function read(): string {
  try {
    return localStorage.getItem(STORAGE_KEY) ?? "";
  } catch {
    return ""; // storage blocked (private mode): run tokenless
  }
}

function write(value: string | null) {
  try {
    if (value === null) localStorage.removeItem(STORAGE_KEY);
    else localStorage.setItem(STORAGE_KEY, value);
  } catch {
    // storage blocked: the change lives for this render only
  }
  listeners.forEach((cb) => cb());
}

const noopSubscribe = () => () => {};

export function TokenProvider({ children }: { children: ReactNode }) {
  const token = useSyncExternalStore(subscribe, read, () => "");
  const ready = useSyncExternalStore(noopSubscribe, () => true, () => false);
  return (
    <Ctx.Provider value={{ token, ready, setToken: (t) => write(t), clear: () => write(null) }}>
      {children}
    </Ctx.Provider>
  );
}

export function useToken(): TokenCtx {
  return useContext(Ctx);
}
