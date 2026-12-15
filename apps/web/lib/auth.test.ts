import assert from "node:assert/strict";
import { test } from "node:test";
import { authorizeUrl, b64u, challengeFor, tokenRequest } from "./auth.ts";

const cfg = {
  client_id: "waferloop-web",
  authorization_endpoint: "http://kc/auth",
  token_endpoint: "http://kc/token",
  end_session_endpoint: "http://kc/logout",
};

test("S256 challenge matches the RFC 7636 appendix B vector", async () => {
  assert.equal(
    await challengeFor("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
    "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
  );
});

test("base64url has no padding or +/", () => {
  assert.equal(b64u(new Uint8Array([251, 255, 254])), "-__-");
});

test("authorize URL asks for code + S256 and carries state", () => {
  const u = new URL(authorizeUrl(cfg, "http://app/", "st", "ch"));
  assert.equal(u.searchParams.get("response_type"), "code");
  assert.equal(u.searchParams.get("code_challenge_method"), "S256");
  assert.equal(u.searchParams.get("state"), "st");
  assert.equal(u.searchParams.get("client_id"), "waferloop-web");
});

test("token request sends the verifier, never a secret", () => {
  const p = tokenRequest(cfg, "c", "http://app/", "v");
  assert.equal(p.get("code_verifier"), "v");
  assert.equal(p.has("client_secret"), false);
});
