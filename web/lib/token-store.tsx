"use client";

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

const STORAGE_KEY = "workbooklm.token";

interface TokenCtx {
  token: string;
  setToken: (t: string) => void;
  clear: () => void;
}

const Ctx = createContext<TokenCtx>({ token: "", setToken: () => {}, clear: () => {} });

export function TokenProvider({ children }: { children: ReactNode }) {
  const [token, setTokenState] = useState("");
  useEffect(() => {
    setTokenState(localStorage.getItem(STORAGE_KEY) ?? "");
  }, []);
  const setToken = (t: string) => {
    localStorage.setItem(STORAGE_KEY, t);
    setTokenState(t);
  };
  const clear = () => {
    localStorage.removeItem(STORAGE_KEY);
    setTokenState("");
  };
  return <Ctx.Provider value={{ token, setToken, clear }}>{children}</Ctx.Provider>;
}

export function useToken(): TokenCtx {
  return useContext(Ctx);
}
