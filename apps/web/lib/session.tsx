"use client";
// Sign-in session. The access token lives in this module's React state only (not in storage), so a reload signs in again
// through the realm's SSO session. Every API call sends it as a Bearer token.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { authorizeUrl, challengeFor, logoutUrl, randomToken, savePkce, takePkce, tokenRequest } from "./auth";
import type { AuthConfig, Me } from "./types";

export class ApiError extends Error {
  constructor(public url: string, public status: number) {
    super(`${url} ${status}`);
  }
}

type Session = {
  ready: boolean;
  configured: boolean;
  me: Me | null;
  error: string | null;
  signIn: () => Promise<void>;
  signOut: () => void;
  /** JSON request; a body makes it a POST. 401 drops the session. */
  api: <T>(url: string, body?: unknown, signal?: AbortSignal) => Promise<T>;
  /** An authenticated GET returned as a Blob (artifacts, layout images). */
  blob: (url: string, signal?: AbortSignal) => Promise<Blob>;
};

const Ctx = createContext<Session | null>(null);
export const useSession = (): Session => {
  const s = useContext(Ctx);
  if (!s) throw new Error("useSession outside SessionProvider");
  return s;
};

const redirectUri = (): string => location.origin + location.pathname;

export function SessionProvider({ children }: { children: ReactNode }) {
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const token = useRef<string | null>(null);
  const started = useRef(false);

  const drop = useCallback(() => {
    token.current = null;
    setMe(null);
  }, []);

  const raw = useCallback(
    async (url: string, init: RequestInit): Promise<Response> => {
      const headers = new Headers(init.headers);
      if (token.current) headers.set("Authorization", "Bearer " + token.current);
      const r = await fetch(url, { ...init, headers });
      if (r.status === 401) drop();
      if (!r.ok) throw new ApiError(url, r.status);
      return r;
    },
    [drop],
  );

  const api = useCallback(
    async <T,>(url: string, body?: unknown, signal?: AbortSignal): Promise<T> => {
      const r = await raw(url, {
        method: body === undefined ? "GET" : "POST",
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
      return (await r.json()) as T;
    },
    [raw],
  );
  const blob = useCallback(async (url: string, signal?: AbortSignal) => (await raw(url, { signal })).blob(), [raw]);

  useEffect(() => {
    if (started.current) return; // StrictMode runs effects twice; the code is single-use
    started.current = true;
    (async () => {
      let c: AuthConfig | null = null;
      try {
        const r = await fetch("/v1/auth/config");
        c = r.ok ? ((await r.json()) as AuthConfig) : null;
      } catch {
        c = null;
      }
      setCfg(c);
      const qs = new URLSearchParams(location.search);
      const code = qs.get("code");
      if (c && code) {
        try {
          const saved = takePkce();
          history.replaceState(null, "", location.pathname); // keep the single-use code out of the address bar
          if (!saved || saved.state !== qs.get("state")) throw new Error("sign-in state mismatch");
          const r = await fetch(c.token_endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: tokenRequest(c, code, redirectUri(), saved.verifier),
          });
          if (!r.ok) throw new Error("token endpoint " + r.status);
          token.current = ((await r.json()) as { access_token: string }).access_token;
          setMe(await api<Me>("/v1/me"));
        } catch (e) {
          drop();
          setError(String(e));
        }
      }
      setReady(true);
    })();
  }, [api, drop]);

  const signIn = useCallback(async () => {
    if (!cfg) return;
    const verifier = randomToken(), state = randomToken();
    savePkce(verifier, state);
    location.assign(authorizeUrl(cfg, redirectUri(), state, await challengeFor(verifier)));
  }, [cfg]);

  const signOut = useCallback(() => {
    drop();
    if (cfg) location.assign(logoutUrl(cfg, redirectUri()));
  }, [cfg, drop]);

  const value = useMemo<Session>(
    () => ({ ready, configured: cfg !== null, me, error, signIn, signOut, api, blob }),
    [ready, cfg, me, error, signIn, signOut, api, blob],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
