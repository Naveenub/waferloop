"""Configure a production OpenBao after `operator init` (idempotent; every step is read back).

    python -m tools.openbao.bootstrap platform [--revoke-token]
    python -m tools.openbao.bootstrap tenant <slug>

Environment: BAO_ADDR (https URL), BAO_CACERT (CA file), BAO_TOKEN (an operator token with sys/* and auth/* rights; the
initial root token for the first run). Nothing is stored: the token is read from the environment and, with --revoke-token,
revoked at the end so the root token stops existing after the ceremony (generate a new one with the recovery keys if needed).

`platform` mounts kv-v2 `secret` and `transit`, turns on the stdout audit device and Kubernetes auth, writes the
policies in infra/openbao/policies and the roles `external-secrets` and `wl-snapshot`. `tenant` writes one tenant's policy and
role and merges the tenant's S3 identity (from secret/wl/tenants/<slug>/s3, written by tenant creation) into
secret/wl/platform/s3 field s3_json, with check-and-set so two runs cannot overwrite each other.
Refuses to run against a sealed or uninitialised OpenBao or a non-https address. Not run against a real OpenBao.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from tools.openbao import policy as tenant_policy
from tools.tenancy import provision as p

POLICY_DIR = Path(__file__).parents[2] / "infra/openbao/policies"
# file -> policy name. tenant-template is rendered per tenant; autounseal is loaded on the unsealer, not here.
POLICIES = {
    "external-secrets.hcl": "wl-external-secrets",
    "platform-admin.hcl": "wl-platform-admin",
    "snapshot.hcl": "wl-snapshot",
}
AUDIENCE = tenant_policy.AUDIENCE
ROLES = {
    "external-secrets": {
        "bound_service_account_names": ["external-secrets"],
        "bound_service_account_namespaces": ["external-secrets"],
        "audience": AUDIENCE,
        "policies": ["wl-external-secrets"],
        "token_ttl": "15m",
        "token_max_ttl": "1h",
    },
    "wl-snapshot": {
        "bound_service_account_names": ["openbao-snapshot"],
        "bound_service_account_namespaces": ["wl-identity"],
        "audience": AUDIENCE,
        "policies": ["wl-snapshot"],
        "token_ttl": "10m",
        "token_max_ttl": "20m",
    },
}
S3_PLATFORM = "secret/data/wl/platform/s3"

Http = Callable[[str, str, str, "dict | None"], "tuple[int, object]"]


def _urllib_http(cafile: str | None) -> Http:
    ctx = ssl.create_default_context(cafile=cafile)

    def call(method: str, url: str, token: str, body: dict | None):
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"X-Vault-Token": token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()[:300]

    return call


class Bao:
    def __init__(self, url: str, token: str, http: Http):
        if not url.startswith("https://"):
            raise ValueError("BAO_ADDR must be an https:// URL")
        if not token:
            raise ValueError("BAO_TOKEN is empty")
        self.url, self.token, self._http = url.rstrip("/"), token, http

    def call(self, method: str, path: str, body: dict | None = None, ok=(200, 204)):
        status, data = self._http(method, f"{self.url}/v1/{path}", self.token, body)
        if status not in ok:
            raise RuntimeError(f"openbao {method} {path}: HTTP {status} {data}")
        return data


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise RuntimeError(msg)


def check_ready(bao: Bao) -> None:
    st = bao.call("GET", "sys/seal-status")
    _need(st.get("initialized") is True, "openbao is not initialised")
    _need(st.get("sealed") is False, "openbao is sealed")


def ensure_mount(bao: Bao, path: str, body: dict) -> None:
    mounts = bao.call("GET", "sys/mounts").get("data", {})
    if f"{path}/" not in mounts:
        bao.call("POST", f"sys/mounts/{path}", body)
    got = bao.call("GET", "sys/mounts").get("data", {}).get(f"{path}/", {})
    _need(
        got.get("type") == body["type"],
        f"mount {path} is {got.get('type')!r}, expected {body['type']!r}",
    )
    if body["type"] == "kv":
        _need(
            str(got.get("options", {}).get("version")) == "2", f"mount {path} is not kv version 2"
        )


def ensure_auth(bao: Bao, path: str, kind: str) -> None:
    auths = bao.call("GET", "sys/auth").get("data", {})
    if f"{path}/" not in auths:
        bao.call("POST", f"sys/auth/{path}", {"type": kind})
    _need(
        bao.call("GET", "sys/auth").get("data", {}).get(f"{path}/", {}).get("type") == kind,
        f"auth method {path} is not {kind}",
    )


def ensure_audit(bao: Bao) -> None:
    """Audit to stdout: the pod's log stream carries it to the cluster's log pipeline; no writable path on the pod."""
    if "stdout/" not in bao.call("GET", "sys/audit").get("data", {}):
        bao.call("PUT", "sys/audit/stdout", {"type": "file", "options": {"file_path": "stdout"}})
    _need(
        "stdout/" in bao.call("GET", "sys/audit").get("data", {}),
        "audit device stdout is not enabled",
    )


def write_policy(bao: Bao, name: str, hcl: str) -> None:
    bao.call("PUT", f"sys/policies/acl/{name}", {"policy": hcl})
    got = bao.call("GET", f"sys/policies/acl/{name}")["data"]["policy"]
    _need(got.strip() == hcl.strip(), f"policy {name} did not read back as written")


def write_role(bao: Bao, name: str, body: dict) -> None:
    bao.call("POST", f"auth/kubernetes/role/{name}", body)
    got = bao.call("GET", f"auth/kubernetes/role/{name}")["data"]
    for k in ("bound_service_account_names", "bound_service_account_namespaces", "policies"):
        _need(
            sorted(got.get(k, [])) == sorted(body[k]), f"role {name}: {k} read back as {got.get(k)}"
        )
    _need(
        got.get("audience") == AUDIENCE,
        f"role {name}: audience read back as {got.get('audience')!r}",
    )


def platform(bao: Bao, kube_host: str = "https://kubernetes.default.svc:443") -> None:
    check_ready(bao)
    ensure_mount(bao, "secret", {"type": "kv", "options": {"version": "2"}})
    ensure_mount(bao, "transit", {"type": "transit"})
    ensure_audit(bao)
    ensure_auth(bao, "kubernetes", "kubernetes")
    # No reviewer JWT or CA here: OpenBao reads its own pod's projected token and the cluster CA (infra/openbao/openbao.yaml).
    bao.call("POST", "auth/kubernetes/config", {"kubernetes_host": kube_host})
    for fname, name in POLICIES.items():
        write_policy(bao, name, (POLICY_DIR / fname).read_text())
    for name, body in ROLES.items():
        write_role(bao, name, body)


def merge_s3_json(bao: Bao, slug: str) -> None:
    """Add the tenant's S3 identity to the platform identity list. Check-and-set: a concurrent change fails, it is not lost."""
    refs = p.key_refs(slug)
    creds = bao.call("GET", refs["s3_credentials"])["data"]["data"]
    _need(
        bool(creds.get("access_key") and creds.get("secret_key")),
        f"no S3 credentials at {refs['s3_credentials']}: create the tenant first",
    )
    sec = p.TenantSecrets(creds["access_key"], creds["secret_key"], "")
    identity = p.s3_identity(slug, sec)
    cur = bao.call("GET", S3_PLATFORM, ok=(200, 404))
    data = dict(cur["data"]["data"]) if isinstance(cur, dict) and "data" in cur else {}
    version = cur["data"]["metadata"]["version"] if data else 0
    _need(
        "access_key" in data and "secret_key" in data,
        f"seed {S3_PLATFORM} (access_key, secret_key, s3_json) first",
    )
    data["s3_json"] = p.merge_s3_config(data.get("s3_json", ""), identity)
    bao.call("POST", S3_PLATFORM, {"options": {"cas": version}, "data": data})
    back = bao.call("GET", S3_PLATFORM)["data"]["data"]["s3_json"]
    _need(
        any(i["name"] == identity["name"] for i in json.loads(back)["identities"]),
        "tenant identity not in s3_json",
    )


def tenant(bao: Bao, slug: str) -> None:
    p.validate_slug(slug)
    check_ready(bao)
    write_policy(bao, tenant_policy.role_name(slug), tenant_policy.render(slug))
    write_role(bao, tenant_policy.role_name(slug), tenant_policy.role_body(slug))
    merge_s3_json(bao, slug)


def main(argv: list[str] | None = None, http: Http | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("platform")
    pl.add_argument(
        "--revoke-token",
        action="store_true",
        help="revoke BAO_TOKEN when done (the root token, after the ceremony)",
    )
    sub.add_parser("tenant").add_argument("slug")
    a = ap.parse_args(argv)
    env = os.environ
    bao = Bao(
        env.get("BAO_ADDR", ""),
        env.get("BAO_TOKEN", ""),
        http or _urllib_http(env.get("BAO_CACERT")),
    )
    try:
        if a.cmd == "platform":
            platform(bao)
            if a.revoke_token:
                bao.call("POST", "auth/token/revoke-self")
        else:
            tenant(bao, a.slug)
    except (RuntimeError, ValueError) as e:
        print("FAIL", e, file=sys.stderr)
        return 1
    print(f"openbao {a.cmd}: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
