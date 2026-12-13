from fastapi.testclient import TestClient

from apps.api.main import app

client = TestClient(app)


def test_healthz():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_pdks_lists_all_three():
    assert {p["key"] for p in client.get("/v1/pdks").json()} == {"sky130", "gf180", "ihp_sg13g2"}


def test_checklists_parsed_in_phase_order():
    cs = client.get("/v1/checklists").json()
    nums = [int(c["phase"][1:]) for c in cs]
    assert nums == sorted(nums) and 0 in nums and 7 in nums
    assert all(c["done"] + c["open"] == len(c["items"]) for c in cs)


def test_p7_checklist_has_open_and_done_items():
    c = client.get("/v1/checklists/p7").json()
    assert c["done"] > 0 and c["open"] > 0


def test_unknown_checklist_404():
    assert client.get("/v1/checklists/p99").status_code == 404


def test_index_served():
    r = client.get("/")
    assert r.status_code == 200 and "<title>waferloop</title>" in r.text


def test_pentest_security_headers_on_every_response():
    """PT-11."""
    for path in ("/", "/healthz", "/v1/pdks", "/v1/checklists/p99"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert "default-src 'none'" in h["content-security-policy"]
    assert client.get("/v1/pdks").headers["cache-control"] == "no-store"


def test_pentest_metrics_token_when_configured(monkeypatch):
    """PT-11: unset = open (dev); set = bearer required, compared in constant time."""
    assert client.get("/metrics").status_code == 200
    monkeypatch.setenv("WL_METRICS_TOKEN", "s3cret")
    for auth in (None, "", "Bearer", "Bearer wrong", "s3cret", "bearer s3cret", "Bearer s3cret "):
        r = client.get("/metrics", headers={"Authorization": auth} if auth is not None else {})
        assert r.status_code == 401, auth
    assert client.get("/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200
