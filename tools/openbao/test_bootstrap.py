"""tools.openbao.bootstrap against an in-memory OpenBao fake (no network)."""

import json

import pytest

from tools.openbao import bootstrap as b
from tools.openbao import policy as tp
from tools.tenancy import provision as p


class FakeBao:
    """Just enough of the HTTP API: mounts, auth, audit, ACL policies, k8s roles, kv-v2 with cas."""

    def __init__(self, initialized=True, sealed=False):
        self.st = {"initialized": initialized, "sealed": sealed}
        self.mounts, self.auth, self.audit = (
            {"sys/": {"type": "system"}},
            {"token/": {"type": "token"}},
            {},
        )
        self.policies, self.roles, self.kv, self.calls, self.revoked = {}, {}, {}, [], False
        self.k8s_cfg = None

    def __call__(self, method, url, token, body):
        path = url.split("/v1/", 1)[1]
        self.calls.append((method, path))
        assert token == "tok" and url.startswith("https://")
        if path == "sys/seal-status":
            return 200, self.st
        if path == "sys/mounts":
            return 200, {"data": self.mounts}
        if path.startswith("sys/mounts/"):
            self.mounts[path.split("/", 2)[2] + "/"] = {
                "type": body["type"],
                "options": body.get("options", {}),
            }
            return 204, {}
        if path == "sys/auth":
            return 200, {"data": self.auth}
        if path.startswith("sys/auth/"):
            self.auth[path.split("/", 2)[2] + "/"] = {"type": body["type"]}
            return 204, {}
        if path == "sys/audit":
            return 200, {"data": self.audit}
        if path.startswith("sys/audit/"):
            self.audit[path.split("/", 2)[2] + "/"] = body
            return 204, {}
        if path.startswith("sys/policies/acl/"):
            n = path.rsplit("/", 1)[1]
            if method == "PUT":
                self.policies[n] = body["policy"]
                return 204, {}
            return 200, {"data": {"policy": self.policies[n]}}
        if path == "auth/kubernetes/config":
            self.k8s_cfg = body
            return 204, {}
        if path.startswith("auth/kubernetes/role/"):
            n = path.rsplit("/", 1)[1]
            if method == "POST":
                self.roles[n] = body
                return 204, {}
            return 200, {"data": self.roles[n]}
        if path == "auth/token/revoke-self":
            self.revoked = True
            return 204, {}
        if path.startswith("secret/data/"):
            if method == "GET":
                if path not in self.kv:
                    return 404, {}
                ver, data = self.kv[path]
                return 200, {"data": {"data": data, "metadata": {"version": ver}}}
            cur = self.kv.get(path, (0, None))[0]
            if body.get("options", {}).get("cas", cur) != cur:
                return 400, "check-and-set parameter did not match the current version"
            self.kv[path] = (cur + 1, body["data"])
            return 200, {}
        raise AssertionError(f"unexpected call {method} {path}")


def _bao(fake):
    return b.Bao("https://bao.test:8200", "tok", fake)


def test_platform_sets_everything_up_and_reads_it_back():
    f = FakeBao()
    b.platform(_bao(f))
    assert f.mounts["secret/"]["type"] == "kv" and f.mounts["secret/"]["options"]["version"] == "2"
    assert (
        f.mounts["transit/"]["type"] == "transit" and f.auth["kubernetes/"]["type"] == "kubernetes"
    )
    assert f.audit["stdout/"]["options"] == {"file_path": "stdout"}
    assert set(f.policies) == {"wl-external-secrets", "wl-platform-admin", "wl-snapshot"}
    assert f.k8s_cfg == {
        "kubernetes_host": "https://kubernetes.default.svc:443"
    }  # no reviewer jwt: the pod's own token
    eso = f.roles["external-secrets"]
    assert eso["bound_service_account_names"] == ["external-secrets"] and eso["policies"] == [
        "wl-external-secrets"
    ]
    assert f.roles["wl-snapshot"]["bound_service_account_namespaces"] == ["wl-identity"]
    for role in f.roles.values():
        assert role["audience"] == "openbao" and "*" not in str(
            role
        )  # no wildcard service account or namespace


def test_platform_is_idempotent():
    f = FakeBao()
    b.platform(_bao(f))
    first = (
        dict(f.mounts),
        dict(f.auth),
        dict(f.audit),
        dict(f.policies),
        json.dumps(f.roles, sort_keys=True),
    )
    before = len(f.calls)
    b.platform(_bao(f))
    assert (
        dict(f.mounts),
        dict(f.auth),
        dict(f.audit),
        dict(f.policies),
        json.dumps(f.roles, sort_keys=True),
    ) == first
    assert not [
        c for c in f.calls[before:] if c[0] in ("POST", "PUT") and c[1].startswith("sys/mounts/")
    ]


@pytest.mark.parametrize("state", [{"initialized": False}, {"sealed": True}])
def test_refuses_an_uninitialised_or_sealed_openbao(state):
    f = FakeBao(**state)
    with pytest.raises(RuntimeError):
        b.platform(_bao(f))
    assert not [c for c in f.calls if c[0] != "GET"]  # it changed nothing


def test_refuses_plain_http_and_an_empty_token():
    with pytest.raises(ValueError):
        b.Bao("http://bao:8200", "tok", FakeBao())
    with pytest.raises(ValueError):
        b.Bao("https://bao:8200", "", FakeBao())


def test_a_policy_that_does_not_read_back_is_a_failure():
    f = FakeBao()
    orig = f.__call__

    def tampered(method, url, token, body):
        s, d = orig(method, url, token, body)
        if method == "GET" and "sys/policies/acl/" in url:
            d = {"data": {"policy": 'path "*" { capabilities = ["sudo"] }'}}
        return s, d

    with pytest.raises(RuntimeError, match="read back"):
        b.platform(b.Bao("https://bao.test:8200", "tok", tampered))


def _seed(f, slug="acme"):
    refs = p.key_refs(slug)
    f.kv[refs["s3_credentials"]] = (1, {"access_key": "AK", "secret_key": "SK"})
    base = '{"identities":[{"name":"waferloop","credentials":[{"accessKey":"waferloop","secretKey":"x"}],"actions":["Admin"]}]}'
    f.kv[b.S3_PLATFORM] = (3, {"access_key": "a", "secret_key": "s", "s3_json": base})


def test_tenant_writes_policy_role_and_merges_the_s3_identity_once():
    f = FakeBao()
    _seed(f)
    b.tenant(_bao(f), "acme")
    assert f.policies["wl-tenant-acme"] == tp.render("acme")
    assert f.roles["wl-tenant-acme"] == tp.role_body("acme")
    ver, data = f.kv[b.S3_PLATFORM]
    ids = json.loads(data["s3_json"])["identities"]
    assert ver == 4 and {i["name"] for i in ids} == {"waferloop", "tenant-acme"}
    assert data["access_key"] == "a"  # the other fields survive the rewrite
    acme = next(i for i in ids if i["name"] == "tenant-acme")
    assert (
        all(a.endswith(("wl-acme-artifacts", "wl-acme-logs")) for a in acme["actions"])
        and "Admin" not in acme["actions"]
    )
    b.tenant(_bao(f), "acme")  # again: still one identity
    assert [i["name"] for i in json.loads(f.kv[b.S3_PLATFORM][1]["s3_json"])["identities"]].count(
        "tenant-acme"
    ) == 1


def test_tenant_refuses_a_bad_slug_missing_credentials_or_an_unseeded_platform_secret():
    f = FakeBao()
    with pytest.raises(ValueError):
        b.tenant(_bao(f), "../x")
    with pytest.raises(RuntimeError):
        b.tenant(_bao(f), "acme")  # no tenant credentials yet
    f2 = FakeBao()
    f2.kv[p.key_refs("acme")["s3_credentials"]] = (1, {"access_key": "AK", "secret_key": "SK"})
    with pytest.raises(RuntimeError, match="seed"):
        b.tenant(_bao(f2), "acme")


def test_a_concurrent_change_to_the_identity_list_is_not_overwritten():
    f = FakeBao()
    _seed(f)
    orig = f.__call__
    state = {"n": 0}

    def racing(method, url, token, body):
        if method == "POST" and url.endswith(b.S3_PLATFORM) and state["n"] == 0:
            state["n"] = 1
            ver, data = f.kv[b.S3_PLATFORM]
            f.kv[b.S3_PLATFORM] = (
                ver + 1,
                data,
            )  # someone else wrote between our read and our write
        return orig(method, url, token, body)

    with pytest.raises(RuntimeError, match="check-and-set"):
        b.merge_s3_json(b.Bao("https://bao.test:8200", "tok", racing), "acme")


def test_main_reads_the_environment_and_revokes_the_token_when_asked(monkeypatch, capsys):
    f = FakeBao()
    monkeypatch.setenv("BAO_ADDR", "https://bao.test:8200")
    monkeypatch.setenv("BAO_TOKEN", "tok")
    assert b.main(["platform", "--revoke-token"], http=f) == 0 and f.revoked
    f2 = FakeBao(sealed=True)
    assert b.main(["platform"], http=f2) == 1 and "sealed" in capsys.readouterr().err
    monkeypatch.delenv("BAO_TOKEN")
    with pytest.raises(ValueError):
        b.main(["platform"], http=f)
