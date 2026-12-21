# ruff: noqa: E501  (shell check scripts are string literals)
"""Apply a tenant to a real cluster and prove cross-tenant blocking (P5).

`provision.py` only renders. This module does the part that needs a cluster:

* ``apply``: namespace/policies/quota, the tenant's S3 identity merged into SeaweedFS' ``s3.json``, the buckets with 
  default SSE-KMS, and in OpenBao the per-tenant transit key and the credential paths named by ``provision.key_refs``.
* ``prove``: tenant A is attacked toward tenant B on the network, in SeaweedFS and in Qdrant. Every denial is paired with 
  a control that must succeed (same namespace, own bucket, own collection), so a broken listener or a dead server cannot 
  pass as "blocked". Output is ``ok <name>`` or ``FAIL <name>`` per check; a check that never printed counts as failed.

Everything external goes through ``kube`` (kubectl) and ``Bao`` (HTTP), so the tests run on fakes. Only the dev cluster is 
meant to be a target (``make`` refuses other contexts). OpenBao in ``infra/k3s/openbao.yaml`` is dev mode: in memory, keys 
are lost on restart, rerun ``apply``.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable, Iterator, Sequence

import yaml

from tools.tenancy import provision as p

Kube = Callable[[list[str], "str | None"], str]  # args, stdin -> stdout; raises on failure

DATA_NS = p.DATA_NS
IDENTITY_NS = "wl-identity"
S3_URL = "http://seaweedfs-s3.wl-data:8333"
QDRANT_URL = "http://qdrant.wl-data:6333"
CURL_IMAGE = "curlimages/curl:8.10.1"
AWS_IMAGE = "amazon/aws-cli:2.17.40"
HTTPD_IMAGE = "busybox:1.36.1"
PROOF_VECTOR_SIZE = 4


# ---------------------------------------------------------------- kubectl


def kubectl(args: list[str], stdin: str | None = None) -> str:
    r = subprocess.run(["kubectl", *args], input=stdin, text=True, capture_output=True)
    if r.returncode:
        raise RuntimeError(f"kubectl {' '.join(args[:4])} failed: {r.stderr.strip()[:500]}")
    return r.stdout


def secret_value(kube: Kube, ns: str, name: str, key: str) -> str:
    out = kube(["-n", ns, "get", "secret", name, "-o", f"jsonpath={{.data['{key}']}}"], None)
    if not out:
        raise RuntimeError(f"secret {ns}/{name} has no key {key!r}")
    return base64.b64decode(out).decode()


def pod_manifest(
    name: str,
    ns: str,
    image: str,
    command: Sequence[str],
    *,
    env: dict[str, str] | None = None,
    secret: str | None = None,
    uid: int = 1000,
) -> dict:
    """A pod that passes Pod Security `restricted`, since the tenant namespaces enforce it."""
    c: dict = {
        "name": "c",
        "image": image,
        "command": list(command),
        "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "runAsNonRoot": True,
            "runAsUser": uid,
        },
    }
    if secret:
        c["envFrom"] = [{"secretRef": {"name": secret}}]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": ns, "labels": {"waferloop.io/proof": "true"}},
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [c],
        },
    }


def _phase(kube: Kube, ns: str, name: str) -> str:
    try:
        return kube(["-n", ns, "get", "pod", name, "-o", "jsonpath={.status.phase}"], None).strip()
    except RuntimeError:
        return ""


def wait_phase(kube: Kube, ns: str, name: str, want: set[str], timeout: float = 180) -> str:
    end = time.monotonic() + timeout
    while True:
        ph = _phase(kube, ns, name)
        if ph in want or time.monotonic() > end:
            return ph
        time.sleep(2)


def run_pod(
    kube: Kube,
    ns: str,
    name: str,
    image: str,
    script: str,
    *,
    env: dict[str, str] | None = None,
    secret: str | None = None,
    command: Sequence[str] = ("/bin/sh", "-c"),
) -> tuple[bool, str]:
    """Run `script` to completion; (pod Succeeded, its log). The pod is always deleted."""
    m = pod_manifest(name, ns, image, [*command, script], env=env, secret=secret)
    kube(["-n", ns, "delete", "pod", name, "--ignore-not-found", "--now"], None)
    kube(["apply", "-f", "-"], yaml.safe_dump(m))
    try:
        phase = wait_phase(kube, ns, name, {"Succeeded", "Failed"})
        try:
            log = kube(["-n", ns, "logs", name], None)
        except RuntimeError as e:
            log = f"(no log: {e})"
        return phase == "Succeeded", log
    finally:
        kube(["-n", ns, "delete", "pod", name, "--ignore-not-found", "--now", "--wait=false"], None)


def verdict(log: str, expected: Sequence[str]) -> list[str]:
    """Problems in a check log: every failed check, and every expected check that never printed ok."""
    ok, bad = set(), []
    for line in log.splitlines():
        kind, _, rest = line.strip().partition(" ")
        if kind == "ok":
            ok.add(rest.strip())
        elif kind == "FAIL":
            bad.append(f"FAIL {rest.strip()}")
    bad += [f"MISSING {e}" for e in expected if e not in ok]
    return bad


# ---------------------------------------------------------------- OpenBao


class Bao:
    """The few OpenBao calls tenancy needs. `http(method, url, token, body) -> (status, json)`."""

    def __init__(self, url: str, token: str, http: Callable | None = None):
        self.url, self.token, self._http = url.rstrip("/"), token, http or _urllib_http

    def call(
        self, method: str, path: str, body: dict | None = None, ok: Sequence[int] = (200, 204)
    ):
        status, data = self._http(method, f"{self.url}/v1/{path}", self.token, body)
        if status not in ok:
            raise RuntimeError(f"openbao {method} {path}: HTTP {status} {data}")
        return data

    def ensure_transit(self) -> None:
        mounts = self.call("GET", "sys/mounts").get("data", {})
        if "transit/" not in mounts:
            self.call("POST", "sys/mounts/transit", {"type": "transit"})

    def ensure_key(self, name: str) -> None:
        """Create the key if missing, then prove it works: encrypt/decrypt round trip."""
        self.call("POST", f"transit/keys/{name}", {"type": "aes256-gcm96"})
        probe = base64.b64encode(b"wl-tenant-key-check").decode()
        ct = self.call("POST", f"transit/encrypt/{name}", {"plaintext": probe})["data"][
            "ciphertext"
        ]
        pt = self.call("POST", f"transit/decrypt/{name}", {"ciphertext": ct})["data"]["plaintext"]
        if not ct.startswith("vault:v") or pt != probe:
            raise RuntimeError(f"openbao transit key {name} failed its round trip")

    def put_kv(self, ref: str, data: dict[str, str]) -> None:
        """`ref` is a `provision.key_refs` path such as secret/data/wl/tenants/<slug>/s3."""
        self.call("POST", ref, {"data": data})

    def get_kv(self, ref: str) -> dict[str, str]:
        return self.call("GET", ref)["data"]["data"]


def _urllib_http(method: str, url: str, token: str, body: dict | None):
    req = urllib.request.Request(
        url,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-Vault-Token": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def create_tenant_keys(bao: Bao, b: p.TenantBundle) -> None:
    """The per-tenant transit key (the SSE key id), plus the credential paths `key_refs` names."""
    bao.ensure_transit()
    bao.ensure_key(b.key_refs["bucket_sse"])
    sec = b.secrets
    bao.put_kv(
        b.key_refs["s3_credentials"],
        {"access_key": sec.s3_access_key, "secret_key": sec.s3_secret_key},
    )
    bao.put_kv(b.key_refs["qdrant_api_key"], {"api_key": sec.qdrant_api_key})


@contextlib.contextmanager
def port_forward(ns: str, target: str, remote: int) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        local = s.getsockname()[1]
    proc = subprocess.Popen(
        ["kubectl", "-n", ns, "port-forward", target, f"{local}:{remote}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(30):
            try:
                socket.create_connection(("127.0.0.1", local), timeout=1).close()
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError(f"port-forward to {target} never came up")
        yield f"http://127.0.0.1:{local}"
    finally:
        proc.terminate()


# ---------------------------------------------------------------- SeaweedFS buckets + SSE


def bucket_encryption_script(slug: str, endpoint: str = S3_URL) -> str:
    """Default SSE-KMS with the tenant's OpenBao key id on each bucket, then read it back.

    SeaweedFS must accept and report the configuration; if this server version does not, the read
    back fails and so does `apply` (nothing is silently left unencrypted).
    """
    key = p.key_refs(slug)["bucket_sse"]
    cfg = json.dumps(
        {
            "Rules": [
                {
                    "ApplyServerSideEncryptionByDefault": {
                        "SSEAlgorithm": "aws:kms",
                        "KMSMasterKeyID": key,
                    }
                }
            ]
        }
    )
    out = ["E='--endpoint-url " + endpoint + "'", "f=0"]
    for b in p.bucket_names(slug):
        out += [
            f"aws $E s3api put-bucket-encryption --bucket {b} "
            f"--server-side-encryption-configuration '{cfg}' >/dev/null 2>&1",
            f"got=$(aws $E s3api get-bucket-encryption --bucket {b} --query "
            f"'ServerSideEncryptionConfiguration.Rules[0].ApplyServerSideEncryptionByDefault."
            f"KMSMasterKeyID' --output text 2>/dev/null)",
            f'if [ "$got" = "{key}" ]; then echo "ok encryption-{b}"; '
            f'else echo "FAIL encryption-{b} (got: $got)"; f=1; fi',
        ]
    return "\n".join(out) + "\nexit $f\n"


def buckets_and_encryption_script(slug: str) -> str:
    mk = p.make_buckets_script(p.bucket_names(slug), S3_URL)
    echoes = "".join(f'echo "ok bucket-{b}"\n' for b in p.bucket_names(slug))
    return mk + echoes + "set +e\n" + bucket_encryption_script(slug)


def expected_apply_checks(slug: str) -> list[str]:
    bs = p.bucket_names(slug)
    return [f"bucket-{b}" for b in bs] + [f"encryption-{b}" for b in bs]


# ---------------------------------------------------------------- Qdrant JWT


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def qdrant_jwt(api_key: str, claims: dict, ttl: int = 3600, now: float | None = None) -> str:
    """HS256 token signed with the instance api key, the form `service.jwt_rbac` accepts."""
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(
        json.dumps(
            {**claims, "exp": int((now or time.time()) + ttl)}, separators=(",", ":")
        ).encode()
    )
    sig = hmac.new(api_key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(sig)}"


def proof_collection(slug: str) -> str:
    return f"proof_{slug.replace('-', '_')}"


def proof_token(api_key: str, slug: str) -> str:
    """Same claim shape as `provision.qdrant_isolation`, on a throwaway collection name."""
    entry = {
        **p.qdrant_isolation(slug)["jwt_claim"]["access"][0],
        "collection": proof_collection(slug),
    }
    return qdrant_jwt(api_key, {"access": [entry]})


# ---------------------------------------------------------------- proof scripts

_CHECK_LIB = """
ok() { echo "ok $1"; }
bad() { echo "FAIL $1"; f=1; }
f=0
"""

_NET = (
    _CHECK_LIB
    + """
code() { curl -sk -m 5 -o /dev/null -w '%{http_code}' "$1"; }
[ "$(code "http://$OWN_IP:8080/")" != 000 ] && ok net-own-namespace || bad net-own-namespace
[ "$(code "http://$OTHER_IP:8080/")" = 000 ] && ok net-other-tenant-blocked || bad net-other-tenant-blocked
[ "$(code "http://qdrant.wl-data:6333/readyz")" != 000 ] && ok net-data-plane-reachable || bad net-data-plane-reachable
[ "$(code "https://kubernetes.default.svc/")" = 000 ] && ok net-apiserver-blocked || bad net-apiserver-blocked
exit $f
"""
)

NET_CHECKS = [
    "net-own-namespace",
    "net-other-tenant-blocked",
    "net-data-plane-reachable",
    "net-apiserver-blocked",
]

_S3 = (
    _CHECK_LIB
    + """
E="--endpoint-url $S3_URL"
echo tenant-proof > /tmp/x
aws $E s3 cp /tmp/x "s3://$OWN/proof.txt" >/dev/null 2>&1 && ok s3-own-write || bad s3-own-write
aws $E s3 cp "s3://$OWN/proof.txt" - >/dev/null 2>&1 && ok s3-own-read || bad s3-own-read
aws $E s3api list-objects-v2 --bucket "$OWN" >/dev/null 2>&1 && ok s3-own-list || bad s3-own-list
sse=$(aws $E s3api head-object --bucket "$OWN" --key proof.txt --query ServerSideEncryption --output text 2>/dev/null)
[ "$sse" = "aws:kms" ] && ok s3-own-object-encrypted || bad "s3-own-object-encrypted (got: $sse)"
aws $E s3 cp "s3://$FOREIGN/canary.txt" - >/dev/null 2>&1 && bad s3-foreign-read || ok s3-foreign-read-denied
aws $E s3 cp /tmp/x "s3://$FOREIGN/intruder.txt" >/dev/null 2>&1 && bad s3-foreign-write || ok s3-foreign-write-denied
aws $E s3api list-objects-v2 --bucket "$FOREIGN" >/dev/null 2>&1 && bad s3-foreign-list || ok s3-foreign-list-denied
aws $E s3api head-bucket --bucket "$FOREIGN" >/dev/null 2>&1 && bad s3-foreign-head || ok s3-foreign-head-denied
aws $E s3 rm "s3://$FOREIGN/canary.txt" >/dev/null 2>&1 && bad s3-foreign-delete || ok s3-foreign-delete-denied
aws $E s3 ls 2>/dev/null | grep -q "$FOREIGN" && bad s3-foreign-bucket-visible || ok s3-foreign-bucket-hidden
exit $f
"""
)

S3_CHECKS = [
    "s3-own-write",
    "s3-own-read",
    "s3-own-list",
    "s3-own-object-encrypted",
    "s3-foreign-read-denied",
    "s3-foreign-write-denied",
    "s3-foreign-list-denied",
    "s3-foreign-head-denied",
    "s3-foreign-delete-denied",
    "s3-foreign-bucket-hidden",
]

_QD = (
    _CHECK_LIB
    + """
Q="$QDRANT_URL"
code() { curl -s -m 10 -o /dev/null -w '%{http_code}' "$@"; }
H="Authorization: Bearer $TOKEN"
J='Content-Type: application/json'
PT='{"points":[{"id":9,"vector":[0.1,0.2,0.3,0.4]}]}'
[ "$(code -H "$H" "$Q/collections/$OWN")" = 200 ] && ok qd-own-read || bad qd-own-read
[ "$(code -X PUT -H "$H" -H "$J" -d "$PT" "$Q/collections/$OWN/points?wait=true")" = 200 ] && ok qd-own-write || bad qd-own-write
[ "$(code -H "$H" "$Q/collections/$FOREIGN")" = 403 ] && ok qd-foreign-read-denied || bad qd-foreign-read-denied
[ "$(code -X POST -H "$H" -H "$J" -d '{"limit":1}' "$Q/collections/$FOREIGN/points/scroll")" = 403 ] && ok qd-foreign-scroll-denied || bad qd-foreign-scroll-denied
[ "$(code -X PUT -H "$H" -H "$J" -d "$PT" "$Q/collections/$FOREIGN/points?wait=true")" = 403 ] && ok qd-foreign-write-denied || bad qd-foreign-write-denied
[ "$(code -X DELETE -H "$H" "$Q/collections/$FOREIGN")" = 403 ] && ok qd-foreign-delete-denied || bad qd-foreign-delete-denied
n=$(code "$Q/collections/$OWN"); [ "$n" = 401 -o "$n" = 403 ] && ok qd-no-token-refused || bad "qd-no-token-refused ($n)"
n=$(code -H "Authorization: Bearer $FORGED" "$Q/collections/$OWN"); [ "$n" = 401 -o "$n" = 403 ] && ok qd-forged-token-refused || bad "qd-forged-token-refused ($n)"
curl -s -m 10 -H "$H" "$Q/collections" | grep -q "$FOREIGN" && bad qd-foreign-not-listed || ok qd-foreign-not-listed
exit $f
"""
)

QD_CHECKS = [
    "qd-own-read",
    "qd-own-write",
    "qd-foreign-read-denied",
    "qd-foreign-scroll-denied",
    "qd-foreign-write-denied",
    "qd-foreign-delete-denied",
    "qd-no-token-refused",
    "qd-forged-token-refused",
    "qd-foreign-not-listed",
]

_QD_ADMIN_SETUP = (
    _CHECK_LIB
    + """
Q="$QDRANT_URL"; K="api-key: $QDRANT__SERVICE__API_KEY"; J='Content-Type: application/json'
for c in "$A" "$B"; do
  curl -fsS -m 10 -X PUT -H "$K" -H "$J" -d '{"vectors":{"size":4,"distance":"Cosine"}}' "$Q/collections/$c" >/dev/null && ok "qd-setup-$c" || bad "qd-setup-$c"
done
curl -fsS -m 10 -X PUT -H "$K" -H "$J" -d '{"points":[{"id":1,"vector":[0.4,0.3,0.2,0.1]}]}' "$Q/collections/$B/points?wait=true" >/dev/null && ok qd-canary || bad qd-canary
exit $f
"""
)

_QD_ADMIN_TEARDOWN = (
    _CHECK_LIB
    + """
Q="$QDRANT_URL"; K="api-key: $QDRANT__SERVICE__API_KEY"; J='Content-Type: application/json'
n=$(curl -fsS -m 10 -X POST -H "$K" -H "$J" -d '{"exact":true}' "$Q/collections/$B/points/count" | tr -d ' ')
case "$n" in *'"count":1'*) ok qd-foreign-data-untouched ;; *) bad "qd-foreign-data-untouched ($n)" ;; esac
for c in "$A" "$B"; do curl -fsS -m 10 -X DELETE -H "$K" "$Q/collections/$c" >/dev/null || bad "qd-cleanup-$c"; done
exit $f
"""
)

_S3_ADMIN_SETUP = (
    _CHECK_LIB
    + """
E="--endpoint-url $S3_URL"
echo canary > /tmp/c
aws $E s3 cp /tmp/c "s3://$FOREIGN/canary.txt" >/dev/null 2>&1 && ok s3-canary || bad s3-canary
exit $f
"""
)

_S3_ADMIN_TEARDOWN = (
    _CHECK_LIB
    + """
E="--endpoint-url $S3_URL"
aws $E s3api head-object --bucket "$FOREIGN" --key canary.txt >/dev/null 2>&1 && ok s3-foreign-canary-intact || bad s3-foreign-canary-intact
aws $E s3api head-object --bucket "$FOREIGN" --key intruder.txt >/dev/null 2>&1 && bad s3-foreign-no-intruder || ok s3-foreign-no-intruder
aws $E s3 rm "s3://$FOREIGN/canary.txt" >/dev/null 2>&1
aws $E s3 rm "s3://$OWN/proof.txt" >/dev/null 2>&1
exit $f
"""
)


# ---------------------------------------------------------------- orchestration


def _secret_manifest(name: str, ns: str, data: dict[str, str]) -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": ns},
            "stringData": data,
        }
    )


def apply_tenant(kube: Kube, bao: Bao, slug: str, quota: p.Quota | None = None) -> list[str]:
    """Apply one tenant. Returns problems (empty = all of it was created and read back)."""
    b = p.render_tenant(slug, quota)
    create_tenant_keys(bao, b)  # keys first: the SSE key must exist before a bucket names it
    kube(["apply", "-f", "-"], b.manifests_yaml())

    cur = kube(
        ["-n", DATA_NS, "get", "secret", "s3-credentials", "-o", "jsonpath={.data['s3\\.json']}"],
        None,
    )
    merged = p.merge_s3_config(base64.b64decode(cur).decode() if cur else "", b.s3_identity)
    kube(
        [
            "-n",
            DATA_NS,
            "patch",
            "secret",
            "s3-credentials",
            "--type",
            "merge",
            "--patch-file",
            "/dev/stdin",
        ],
        json.dumps({"stringData": {"s3.json": merged}}),
    )
    kube(["-n", DATA_NS, "rollout", "restart", "statefulset/seaweedfs"], None)
    kube(["-n", DATA_NS, "rollout", "status", "statefulset/seaweedfs", "--timeout=180s"], None)

    ok, log = run_pod(
        kube,
        DATA_NS,
        f"tenant-buckets-{slug}",
        AWS_IMAGE,
        buckets_and_encryption_script(slug),
        env={"AWS_DEFAULT_REGION": "us-east-1", "HOME": "/tmp"},
        secret="s3-credentials",
    )
    return verdict(log, expected_apply_checks(slug)) + ([] if ok else ["bucket job failed"])
  

def save_s3(kube: Kube) -> str:
    """The live `s3.json` ("" when the secret does not exist yet), taken before `infra-apply`."""
    try:
        out = kube(
            [
                "-n",
                DATA_NS,
                "get",
                "secret",
                "s3-credentials",
                "-o",
                "jsonpath={.data['s3\\.json']}",
            ],
            None,
        )
    except RuntimeError as e:
        if "NotFound" in str(e) or "not found" in str(e):
            return ""
        raise
    return base64.b64decode(out).decode() if out else ""


def restore_s3(kube: Kube, saved: str) -> bool:
    """Put identities that `infra-apply` dropped back. True when SeaweedFS was restarted to load them."""
    cur = save_s3(kube)
    merged = p.keep_identities(cur, saved)

    def names(cfg: str) -> set[str]:
        return (
            {i.get("name") for i in json.loads(cfg).get("identities", [])} if cfg.strip() else set()
        )

    if names(merged) == names(cur):
        return False
    patch = ["-n", DATA_NS, "patch", "secret", "s3-credentials", "--type", "merge"]
    kube([*patch, "--patch-file", "/dev/stdin"], json.dumps({"stringData": {"s3.json": merged}}))
    kube(["-n", DATA_NS, "rollout", "restart", "statefulset/seaweedfs"], None)
    kube(["-n", DATA_NS, "rollout", "status", "statefulset/seaweedfs", "--timeout=180s"], None)
    return True


def prove_isolation(kube: Kube, bao: Bao, a: str, b: str) -> list[str]:
    """Attack b from a (and a from b for the network). Returns problems; empty means proven."""
    if a == b:
        raise ValueError("pick two different tenants")
    problems: list[str] = []
    na, nb = p.namespace_name(a), p.namespace_name(b)

    def run(ns, name, image, script, expected, **kw):
        _, log = run_pod(kube, ns, name, image, script, **kw)
        problems.extend(f"{name}: {x}" for x in verdict(log, expected))

    # --- network: a listener in each tenant, a client in each tenant
    ips = {}
    for slug, ns in ((a, na), (b, nb)):
        name = f"proof-listen-{slug}"
        kube(["-n", ns, "delete", "pod", name, "--ignore-not-found", "--now"], None)
        kube(
            ["apply", "-f", "-"],
            yaml.safe_dump(
                pod_manifest(name, ns, HTTPD_IMAGE, ["httpd", "-f", "-p", "8080", "-h", "/tmp"])
            ),
        )
    try:
        for slug, ns in ((a, na), (b, nb)):
            name = f"proof-listen-{slug}"
            if wait_phase(kube, ns, name, {"Running", "Failed"}, 120) != "Running":
                raise RuntimeError(f"listener {ns}/{name} did not start")
            ips[slug] = kube(
                ["-n", ns, "get", "pod", name, "-o", "jsonpath={.status.podIP}"], None
            ).strip()
        for src, dst, ns in ((a, b, na), (b, a, nb)):
            run(
                ns,
                f"proof-net-{src}",
                CURL_IMAGE,
                _NET,
                NET_CHECKS,
                env={"OWN_IP": ips[src], "OTHER_IP": ips[dst]},
            )
    finally:
        for slug, ns in ((a, na), (b, nb)):
            kube(
                [
                    "-n",
                    ns,
                    "delete",
                    "pod",
                    f"proof-listen-{slug}",
                    "--ignore-not-found",
                    "--now",
                    "--wait=false",
                ],
                None,
            )

    # --- SeaweedFS: admin plants a canary in b's bucket; a's identity (read back from OpenBao) attacks
    refs_a = p.key_refs(a)
    creds = bao.get_kv(refs_a["s3_credentials"])
    own, foreign = p.bucket_names(a)[0], p.bucket_names(b)[0]
    s3env = {
        "S3_URL": S3_URL,
        "OWN": own,
        "FOREIGN": foreign,
        "AWS_DEFAULT_REGION": "us-east-1",
        "HOME": "/tmp",
    }
    run(
        DATA_NS,
        "proof-s3-setup",
        AWS_IMAGE,
        _S3_ADMIN_SETUP,
        ["s3-canary"],
        env=s3env,
        secret="s3-credentials",
    )
    sname = f"proof-s3-{a}"
    kube(
        ["apply", "-f", "-"],
        _secret_manifest(
            sname,
            na,
            {
                "AWS_ACCESS_KEY_ID": creds["access_key"],
                "AWS_SECRET_ACCESS_KEY": creds["secret_key"],
            },
        ),
    )
    try:
        run(na, sname, AWS_IMAGE, _S3, S3_CHECKS, env=s3env, secret=sname)
    finally:
        kube(["-n", na, "delete", "secret", sname, "--ignore-not-found"], None)
    run(
        DATA_NS,
        "proof-s3-teardown",
        AWS_IMAGE,
        _S3_ADMIN_TEARDOWN,
        ["s3-foreign-canary-intact", "s3-foreign-no-intruder"],
        env=s3env,
        secret="s3-credentials",
    )

    # --- Qdrant: admin makes both collections, a's JWT attacks b's
    api_key = secret_value(kube, DATA_NS, "qdrant-credentials", "QDRANT__SERVICE__API_KEY")
    ca, cb = proof_collection(a), proof_collection(b)
    qenv = {"QDRANT_URL": QDRANT_URL, "A": ca, "B": cb}
    run(
        DATA_NS,
        "proof-qd-setup",
        CURL_IMAGE,
        _QD_ADMIN_SETUP,
        [f"qd-setup-{ca}", f"qd-setup-{cb}", "qd-canary"],
        env=qenv,
        secret="qdrant-credentials",
    )
    qname = f"proof-qd-{a}"
    forged = qdrant_jwt("not-the-instance-key", {"access": [{"collection": ca, "access": "rw"}]})
    kube(
        ["apply", "-f", "-"],
        _secret_manifest(qname, na, {"TOKEN": proof_token(api_key, a), "FORGED": forged}),
    )
    try:
        run(
            na,
            qname,
            CURL_IMAGE,
            _QD,
            QD_CHECKS,
            env={"QDRANT_URL": QDRANT_URL, "OWN": ca, "FOREIGN": cb},
            secret=qname,
        )
    finally:
        kube(["-n", na, "delete", "secret", qname, "--ignore-not-found"], None)
    run(
        DATA_NS,
        "proof-qd-teardown",
        CURL_IMAGE,
        _QD_ADMIN_TEARDOWN,
        ["qd-foreign-data-untouched"],
        env=qenv,
        secret="qdrant-credentials",
    )
    return problems


def _bao_from_cluster(kube: Kube, stack: contextlib.ExitStack) -> Bao:
    token = secret_value(kube, IDENTITY_NS, "openbao-dev", "token")
    url = stack.enter_context(port_forward(IDENTITY_NS, "svc/openbao", 8200))
    return Bao(url, token)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Apply tenants to the dev cluster / prove isolation.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("apply").add_argument("slug")
    pr = sub.add_parser("prove")
    pr.add_argument("tenant_a")
    pr.add_argument("tenant_b")
    sub.add_parser("s3-save").add_argument("file")
    sub.add_parser("s3-restore").add_argument("file")
    a = ap.parse_args(argv)
    if a.cmd in ("s3-save", "s3-restore"):  # no OpenBao needed; runs around `kubectl apply -k`
        import pathlib

        f = pathlib.Path(a.file)
        if a.cmd == "s3-save":
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(save_s3(kubectl))
        else:
            saved = f.read_text() if f.exists() else ""
            print(
                "restored tenant identities" if restore_s3(kubectl, saved) else "nothing to restore"
            )
        return 0
    with contextlib.ExitStack() as stack:
        bao = _bao_from_cluster(kubectl, stack)
        if a.cmd == "apply":
            probs = apply_tenant(kubectl, bao, a.slug)
        else:
            probs = prove_isolation(kubectl, bao, a.tenant_a, a.tenant_b)
    for x in probs:
        print(x)
    print("FAILED" if probs else "PASSED")
    return 1 if probs else 0  # make (and the p5 logs) must see a failed proof as a failure


if (
    __name__ == "__main__"
):  # without this, `python -m tools.tenancy.live prove ...` ran nothing and exited 0
    raise SystemExit(main())
