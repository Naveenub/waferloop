// Authorization code + PKCE (RFC 7636) against the realm's public client. Pure helpers; the session state is in session.tsx.
import type { AuthConfig } from "./types";

export const b64u = (buf: ArrayBuffer | Uint8Array): string =>
  btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

export const randomToken = (): string => b64u(crypto.getRandomValues(new Uint8Array(32)));

export const challengeFor = async (verifier: string): Promise<string> =>
  b64u(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));

export const authorizeUrl = (cfg: AuthConfig, redirectUri: string, state: string, challenge: string): string =>
  cfg.authorization_endpoint +
  "?" +
  new URLSearchParams({
    client_id: cfg.client_id,
    response_type: "code",
    scope: "openid",
    redirect_uri: redirectUri,
    state,
    code_challenge: challenge,
    code_challenge_method: "S256",
  });

export const tokenRequest = (cfg: AuthConfig, code: string, redirectUri: string, verifier: string): URLSearchParams =>
  new URLSearchParams({
    grant_type: "authorization_code",
    client_id: cfg.client_id,
    code,
    redirect_uri: redirectUri,
    code_verifier: verifier,
  });

export const logoutUrl = (cfg: AuthConfig, redirectUri: string): string =>
  cfg.end_session_endpoint +
  "?" +
  new URLSearchParams({ client_id: cfg.client_id, post_logout_redirect_uri: redirectUri });

const KEY = "wl_pkce";
// Only the one-time verifier and state survive the redirect (sessionStorage); the access token never leaves memory.
export const savePkce = (verifier: string, state: string): void => sessionStorage.setItem(KEY, JSON.stringify({ verifier, state }));
export const takePkce = (): { verifier: string; state: string } | null => {
  const raw = sessionStorage.getItem(KEY);
  sessionStorage.removeItem(KEY);
  return raw ? (JSON.parse(raw) as { verifier: string; state: string }) : null;
};
