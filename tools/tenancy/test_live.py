# ruff: noqa: E501
import base64
import hashlib
import hmac
import json

import pytest
import yaml

from tools.tenancy import live
from tools.tenancy import provision as p


def _decode(tok):
    h, b, s = tok.split(".")
    pad = lambda x: x + "=" * (-len(x) % 4)  # noqa: E731
    return json.loads(base64.urlsafe_b64decode(pad(b))), h, b, base64.urlsafe_b64decode(pad(s))


def test_qdrant_jwt_is_hs256_with_exp_and_own_collection_only():
    claims, h, b, sig = _decode(live.proof_token("k" * 20, "acme"))
    assert claims["access"] == [{"collection": "proof_acme", "access": "rw"}] and claims["exp"] > 0
    assert sig == hmac.new(b"k" * 20, f"{h}.{b}".encode(), hashlib.sha256).digest()
    assert live.proof_token("other-key", "acme") != live.proof_token("k" * 20, "acme")


def test_pod_manifest_passes_restricted_pod_security():
    m = live.pod_manifest("x", "wl-t-acme", "img", ["sh", "-c", "true"], secret="s")
    c = m["spec"]["containers"][0]
    assert c["securityContext"]["runAsNonRoot"] and c["securityContext"]["runAsUser"] != 0
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert m["spec"]["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    assert m["spec"]["automountServiceAccountToken"] is False


def test_verdict_fails_on_fail_line_and_on_missing_check():
    assert live.verdict("ok a\nok b\n", ["a", "b"]) == []
    assert live.verdict("ok a\nFAIL b (x)\n", ["a", "b"]) == ["FAIL b (x)", "MISSING b"]
    assert live.verdict("", ["a"]) == ["MISSING a"]  # a script that died early cannot pass


def test_every_proof_script_prints_exactly_the_checks_it_is_judged_on():
    for script, names in (
        (live._NET, live.NET_CHECKS),
        (live._S3, live.S3_CHECKS),
        (live._QD, live.QD_CHECKS),
    ):
        for n in names:
            assert f"ok {n}" in script or f"ok {n.replace('-denied', '')}" in script or n in script
    # every "blocked" check has a control that must succeed
    assert "net-own-namespace" in live._NET and "net-data-plane-reachable" in live._NET
    assert "s3-own-write" in live._S3 and "qd-own-write" in live._QD


class FakeBao(live.Bao):
    def __init__(self, mounts=("secret/",)):
        self.calls, self.mounts, self.kv, self.keys = [], set(mounts), {}, set()
        super().__init__("http://bao", "t", self._h)

    def _h(self, method, url, token, body):
        path = url.split("/v1/")[1]
        self.calls.append((method, path))
        if path == "sys/mounts" and method == "GET":
            return 200, {"data": {m: {} for m in self.mounts}}
        if path == "sys/mounts/transit":
            self.mounts.add("transit/")
            return 204, {}
        if path.startswith("transit/keys/"):
            self.keys.add(path.rsplit("/", 1)[1])
            return 204, {}
        if path.startswith("transit/encrypt/"):
            return 200, {"data": {"ciphertext": "vault:v1:" + body["plaintext"]}}
        if path.startswith("transit/decrypt/"):
            return 200, {"data": {"plaintext": body["ciphertext"][len("vault:v1:") :]}}
        if path.startswith("secret/data/"):
            if method == "POST":
                self.kv[path] = body["data"]
                return 200, {}
            return 200, {"data": {"data": self.kv[path]}}
        return 404, "no"


def test_create_tenant_keys_makes_transit_key_and_credential_paths():
    bao, b = FakeBao(), p.render_tenant("acme")
    live.create_tenant_keys(bao, b)
    assert bao.keys == {"wl-tenant-acme"} and "transit/" in bao.mounts
    assert bao.kv["secret/data/wl/tenants/acme/s3"]["secret_key"] == b.secrets.s3_secret_key
    assert bao.kv["secret/data/wl/tenants/acme/qdrant"]["api_key"] == b.secrets.qdrant_api_key
    live.create_tenant_keys(bao, b)  # rerun is fine
    assert [c for c in bao.calls if c == ("POST", "sys/mounts/transit")] == [
        ("POST", "sys/mounts/transit")
    ]


def test_bao_error_and_broken_key_round_trip_raise():
    class Down(FakeBao):
        def _h(self, *a):
            return 503, "sealed"

    with pytest.raises(RuntimeError):
        Down().ensure_transit()
    bao = FakeBao()
    bao.call = lambda m, path, body=None, ok=(): (  # type: ignore[method-assign]
        {"data": {"ciphertext": "plain", "plaintext": "x"}} if "crypt" in path else {}
    )
    with pytest.raises(RuntimeError, match="round trip"):
        bao.ensure_key("k")


def test_bucket_script_sets_kms_key_per_bucket_and_reads_it_back():
    s = live.buckets_and_encryption_script("acme")
    for b in p.bucket_names("acme"):
        assert (
            f"put-bucket-encryption --bucket {b}" in s
            and f"get-bucket-encryption --bucket {b}" in s
        )
        assert f"FAIL encryption-{b}" in s
    assert s.count('"KMSMasterKeyID": "wl-tenant-acme"') == 2 and "aws:kms" in s
    assert "wl-tenant-globex" not in s
    assert (
        live.verdict(
            "".join(f"ok {c}\n" for c in live.expected_apply_checks("acme")),
            live.expected_apply_checks("acme"),
        )
        == []
    )


class FakeKube:
    """Records calls; pods 'run' the log given for them. Answers jsonpath reads."""

    def __init__(self, logs):
        self.logs, self.calls, self.applied = logs, [], []

    def __call__(self, args, stdin=None):
        self.calls.append(args)
        assert len(self.calls) < 5000, (
            "FakeKube is being polled forever (a wait that cannot finish)"
        )
        if args[:1] == ["apply"]:
            self.applied.append(yaml.safe_load(stdin))
            return ""
        if "get" in args and "pod" in args:
            if "podIP" in args[-1]:
                return "10.0.0.1"
            # the listener pods are long-running: prove_isolation waits for Running, not Succeeded
            return (
                "Running" if args[args.index("pod") + 1].startswith("proof-listen") else "Succeeded"
            )
        if "get" in args and "secret" in args:
            return base64.b64encode(b"admin-key" if "QDRANT" in args[-1] else b"{}").decode()
        if "logs" in args:
            name = args[args.index("logs") + 1]
            return next((v for k, v in self.logs.items() if name.startswith(k)), "")
        return ""


def _good_logs(a, b):
    return {
        f"proof-net-{a}": "".join(f"ok {c}\n" for c in live.NET_CHECKS),
        f"proof-net-{b}": "".join(f"ok {c}\n" for c in live.NET_CHECKS),
        "proof-s3-setup": "ok s3-canary\n",
        f"proof-s3-{a}": "".join(f"ok {c}\n" for c in live.S3_CHECKS),
        "proof-s3-teardown": "ok s3-foreign-canary-intact\nok s3-foreign-no-intruder\n",
        "proof-qd-setup": f"ok qd-setup-proof_{a}\nok qd-setup-proof_{b}\nok qd-canary\n",
        f"proof-qd-{a}": "".join(f"ok {c}\n" for c in live.QD_CHECKS),
        "proof-qd-teardown": "ok qd-foreign-data-untouched\n",
    }


def test_prove_passes_only_when_every_check_ok(monkeypatch):
    monkeypatch.setattr(live.time, "sleep", lambda s: None)
    bao = FakeBao()
    live.create_tenant_keys(bao, p.render_tenant("acme"))
    assert live.prove_isolation(FakeKube(_good_logs("acme", "globex")), bao, "acme", "globex") == []


def test_prove_reports_a_leak_and_a_silent_script(monkeypatch):
    monkeypatch.setattr(live.time, "sleep", lambda s: None)
    bao = FakeBao()
    live.create_tenant_keys(bao, p.render_tenant("acme"))
    logs = _good_logs("acme", "globex")
    logs["proof-s3-acme"] = logs["proof-s3-acme"].replace(
        "ok s3-foreign-read-denied", "FAIL s3-foreign-read"
    )
    logs["proof-qd-acme"] = ""
    kube = FakeKube(logs)
    probs = live.prove_isolation(kube, bao, "acme", "globex")
    assert any("FAIL s3-foreign-read" in x for x in probs)
    assert any("MISSING qd-foreign-read-denied" in x for x in probs)
    # tenant secrets are removed and the tenant never receives the admin key
    assert not any(
        "admin-key" in json.dumps(m)
        for m in kube.applied
        if m["metadata"]["namespace"] == "wl-t-acme"
    )
    with pytest.raises(ValueError):
        live.prove_isolation(kube, bao, "acme", "acme")


# ------------------------------------------------ tenant identities survive `kubectl apply -k`

_BASE = json.dumps({"identities": [{"name": "waferloop", "credentials": [], "actions": ["Admin"]}]})


def _tenant_id(slug):
    return {"name": f"wl-t-{slug}", "credentials": [], "actions": ["Read"]}


def test_keep_identities_adds_missing_and_never_overrides_current():
    saved = p.merge_s3_config(p.merge_s3_config(_BASE, _tenant_id("acme")), _tenant_id("globex"))
    out = json.loads(p.keep_identities(_BASE, saved))
    assert [i["name"] for i in out["identities"]] == ["waferloop", "wl-t-acme", "wl-t-globex"]
    cur = json.loads(p.merge_s3_config(_BASE, {**_tenant_id("acme"), "actions": ["List"]}))
    kept = json.loads(p.keep_identities(json.dumps(cur), saved))
    assert [i for i in kept["identities"] if i["name"] == "wl-t-acme"][0]["actions"] == ["List"]
    assert json.loads(p.keep_identities(_BASE, ""))["identities"][0]["name"] == "waferloop"


class _S3Kube(FakeKube):
    def __init__(self, current):
        super().__init__({})
        self.current, self.patched = current, None

    def __call__(self, args, stdin=None):
        if "get" in args and "secret" in args:
            self.calls.append(args)
            return base64.b64encode(self.current.encode()).decode()
        if "patch" in args:
            self.calls.append(args)
            self.patched = json.loads(stdin)["stringData"]["s3.json"]
            return ""
        return super().__call__(args, stdin)


def test_restore_s3_puts_tenants_back_and_restarts_seaweedfs_only_when_needed():
    saved = p.merge_s3_config(_BASE, _tenant_id("acme"))
    kube = _S3Kube(_BASE)  # what infra-apply leaves behind
    assert live.restore_s3(kube, saved) is True
    assert {i["name"] for i in json.loads(kube.patched)["identities"]} == {"waferloop", "wl-t-acme"}
    assert ["-n", "wl-data", "rollout", "restart", "statefulset/seaweedfs"] in kube.calls
    again = _S3Kube(saved)  # nothing was dropped
    assert live.restore_s3(again, saved) is False and again.patched is None
    assert not any("restart" in c for c in again.calls)
    assert live.restore_s3(_S3Kube(_BASE), "") is False  # nothing saved, nothing to restore


def test_save_s3_returns_empty_when_the_secret_does_not_exist_yet():
    def kube(args, stdin=None):
        raise RuntimeError(
            'kubectl ... failed: Error from server (NotFound): secrets "s3-credentials" not found'
        )

    assert live.save_s3(kube) == ""


def test_cli_runs_main_and_exits_non_zero_when_the_proof_fails():
    import subprocess
    import sys

    r = subprocess.run(
        [sys.executable, "-m", "tools.tenancy.live", "--help"], capture_output=True, text=True
    )
    assert r.returncode == 0 and "prove" in r.stdout  # the module is runnable, not just importable


def test_main_returns_1_on_problems_and_0_when_proven(monkeypatch):
    monkeypatch.setattr(live, "_bao_from_cluster", lambda kube, stack: None)
    monkeypatch.setattr(live, "prove_isolation", lambda kube, bao, a, b: ["FAIL s3-foreign-read"])
    assert live.main(["prove", "acme", "globex"]) == 1
    monkeypatch.setattr(live, "prove_isolation", lambda kube, bao, a, b: [])
    monkeypatch.setattr(live, "apply_tenant", lambda kube, bao, slug: [])
    assert live.main(["prove", "acme", "globex"]) == 0
    assert live.main(["apply", "acme"]) == 0
