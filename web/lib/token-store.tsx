"use client";

import { createContext, useContext, useSyncExternalStore, type ReactNode } from "react";

const STORAGE_KEY = "workbooklm.token";

// The two identities the header switch flips between, until real sign-in exists.
// `dev:` tokens only mean something to a backend running AUTH__ENABLED=true with
// PROVIDER=dev; the admin one is an admin because its email is listed in
// AUTH__BOOTSTRAP_ADMIN_EMAILS. Editable in the key menu, so a second user or a
// different admin is one field away rather than a code change.
export type Identity = "user" | "admin";

export const DEFAULT_PRESETS: Record<Identity, string> = {
  user: "dev:user@local.dev",
  admin: "dev:admin@local.dev",
};

const PRESET_KEY: Record<Identity, string> = {
  user: "workbooklm.preset.user",
  admin: "workbooklm.preset.admin",
};

interface TokenCtx {
  token: string;
  // False during SSR and hydration, when localStorage cannot be read yet.
  // Data hooks wait for it: fetching with "" first would fire an
  // unauthenticated request that flashes a 401 before the real one lands.
  ready: boolean;
  setToken: (t: string) => void;
  clear: () => void;
  presets: Record<Identity, string>;
  setPreset: (id: Identity, value: string) => void;
  // Which preset the current token is — derived, not stored, so a token pasted by
  // hand simply matches neither and the switch shows no side selected.
  identity: Identity | null;
}

const Ctx = createContext<TokenCtx>({
  token: "",
  ready: false,
  setToken: () => {},
  clear: () => {},
  presets: DEFAULT_PRESETS,
  setPreset: () => {},
  identity: null,
});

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

function read(key: string, fallback = ""): string {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback; // storage blocked (private mode): run tokenless
  }
}

function write(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // storage blocked: the change lives for this render only
  }
  listeners.forEach((cb) => cb());
}

const noopSubscribe = () => () => {};

export function TokenProvider({ children }: { children: ReactNode }) {
  const token = useSyncExternalStore(subscribe, () => read(STORAGE_KEY), () => "");
  const ready = useSyncExternalStore(noopSubscribe, () => true, () => false);
  const user = useSyncExternalStore(subscribe, () => read(PRESET_KEY.user, DEFAULT_PRESETS.user), () => DEFAULT_PRESETS.user);
  const admin = useSyncExternalStore(subscribe, () => read(PRESET_KEY.admin, DEFAULT_PRESETS.admin), () => DEFAULT_PRESETS.admin);
  const presets = { user, admin };
  const identity: Identity | null = token && token === admin ? "admin" : token && token === user ? "user" : null;

  function setPreset(id: Identity, value: string) {
    const wasActive = identity === id;
    // An emptied field falls back to the default rather than storing "" — an empty
    // preset would switch to "no token", which is a different thing (local admin).
    write(PRESET_KEY[id], value.trim() || null);
    // Editing the preset you are signed in as re-signs you in as the edited one.
    if (wasActive) write(STORAGE_KEY, value.trim() || DEFAULT_PRESETS[id]);
  }

  return (
    <Ctx.Provider
      value={{
        token,
        ready,
        setToken: (t) => write(STORAGE_KEY, t),
        clear: () => write(STORAGE_KEY, null),
        presets,
        setPreset,
        identity,
      }}
    >
      {children}
    </Ctx.Provider>
  );
}

export function useToken(): TokenCtx {
  return useContext(Ctx);
}
