"""Viewer endpoints: fake Temporal and stubbed auth (see test_designs.py). One test runs the real batch script."""

import importlib.util
import json
import os
import struct
import sys
from pathlib import Path

import pytest

pytest.importorskip("jwt")
pytest.importorskip("temporalio")

from apps.api import designs, viewers  # noqa: E402
from apps.api.test_designs import BASE, SPEC, client, hdr, tc  # noqa: E402, F401

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 8


def _real8(x: float) -> bytes:  # GDSII excess-64 real
    if x == 0:
        return bytes(8)
    exp, m = 0, abs(x)
    while m >= 1:
        m /= 16
        exp += 1
    while m < 1 / 16:
        m *= 16
        exp -= 1
    return bytes([(exp + 64) | (0x80 if x < 0 else 0)]) + int(m * (1 << 56)).to_bytes(7, "big")


def _rec(kind: int, data: bytes = b"") -> bytes:
    return struct.pack(">HH", len(data) + 4, kind) + data


def tiny_gds() -> bytes:
    """One cell `top` with a 10 x 5 um box on layer 1/0 (database unit 1 nm)."""
    pad = lambda s: s.encode() + (b"\0" if len(s) % 2 else b"")  # noqa: E731
    box = [(0, 0), (10000, 0), (10000, 5000), (0, 5000), (0, 0)]
    xy = b"".join(struct.pack(">ii", x, y) for x, y in box)
    dates = struct.pack(">12h", *[2026, 1, 1, 0, 0, 0] * 2)
    return b"".join(
        [
            _rec(0x0002, struct.pack(">h", 600)),
            _rec(0x0102, dates),
            _rec(0x0206, pad("lib")),
            _rec(0x0305, _real8(1e-3) + _real8(1e-9)),
            _rec(0x0502, dates),
            _rec(0x0606, pad("top")),
            _rec(0x0800),
            _rec(0x0D02, struct.pack(">h", 1)),
            _rec(0x0E02, struct.pack(">h", 0)),
            _rec(0x1003, xy),
            _rec(0x1100),
            _rec(0x0700),
            _rec(0x0400),
        ]
    )


@pytest.fixture
def run(tc):  # noqa: F811
    rid = client.post(BASE, json=SPEC, headers=hdr()).json()["run_id"]
    root = Path(os.environ["WAFERLOOP_WORK_ROOT"]).resolve() / rid
    (root / "out").mkdir(parents=True)
    (root / "out" / "top.gds").write_bytes(tiny_gds())
    (root / "out" / "top.json").write_text("{}")
    (root / "out" / "wave.vcd").write_text("$enddefinitions $end\n")
    return rid, root


def _fake(monkeypatch, calls):
    def fake(mode, gds, out, extra):
        calls.append((mode, gds.name, extra))
        out.write_bytes(
            json.dumps(
                {
                    "top_cell": "top",
                    "dbu": 0.001,
                    "bbox": [0, 0, 10, 5],
                    "layers": [{"layer": 1, "datatype": 0, "name": ""}],
                }  # fmt: skip
            ).encode()
            if mode == "info"
            else PNG
        )

    monkeypatch.setattr(viewers, "run_klayout", fake)


def test_info_and_render_with_a_viewer_role(run, monkeypatch):
    rid, _ = run
    calls = []
    _fake(monkeypatch, calls)
    v = hdr(roles=("viewer",))
    r = client.get(f"{BASE}/{rid}/layout/info", params={"path": "out/top.gds"}, headers=v)
    assert r.status_code == 200 and r.json()["bbox"] == [0, 0, 10, 5]
    r = client.get(
        f"{BASE}/{rid}/layout/render",
        params={"path": "out/top.gds", "x0": 0, "y0": 0, "x1": 10, "y1": 5, "w": 300, "h": 150},
        headers=v,
    )
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == PNG
    assert r.headers["cache-control"] == "no-store"
    assert calls[1][2] == {"WL_VIEW_SIZE": "300x150", "WL_VIEW_BBOX": "0.0,0.0,10.0,5.0"}
    r = client.get(f"{BASE}/{rid}/layout/render", params={"path": "out/top.gds"}, headers=v)
    assert r.status_code == 200 and "WL_VIEW_BBOX" not in calls[2][2]


def test_needs_token_tenant_and_run_ownership(run, monkeypatch):
    rid, _ = run
    _fake(monkeypatch, [])
    p = {"path": "out/top.gds"}
    for u in ("info", "render"):
        url = f"{BASE}/{rid}/layout/{u}"
        assert client.get(url, params=p).status_code == 401
        assert client.get(url, params=p, headers=hdr(tenant="other")).status_code == 403
        other = f"/v1/tenants/acme/projects/else/designs/{rid}/layout/{u}"
        assert client.get(other, params=p, headers=hdr()).status_code == 404


@pytest.mark.parametrize(
    "path", ["out/top.json", "out/wave.vcd", "out/missing.gds", "../x.gds", "out/../../x.gds"]
)
def test_only_gds_files_inside_the_run(run, monkeypatch, path):
    rid, _ = run
    calls = []
    _fake(monkeypatch, calls)
    assert client.get(
        f"{BASE}/{rid}/layout/info", params={"path": path}, headers=hdr()
    ).status_code in (404, 422)
    assert calls == []


def test_symlinked_gds_is_refused(run, monkeypatch):
    rid, root = run
    calls = []
    _fake(monkeypatch, calls)
    (root / "out" / "link.gds").symlink_to(root / "out" / "top.gds")
    assert (
        client.get(
            f"{BASE}/{rid}/layout/info", params={"path": "out/link.gds"}, headers=hdr()
        ).status_code
        == 404
    )
    assert calls == []


@pytest.mark.parametrize(
    "q",
    [
        {"x0": 0, "y0": 0, "x1": 1},  # three of four
        {"x0": 5, "y0": 0, "x1": 1, "y1": 1},  # empty window
        {"x0": 0, "y0": 0, "x1": 1e12, "y1": 1},
        {"x0": "nan", "y0": 0, "x1": 1, "y1": 1},
        {"w": 63},
        {"h": 5000},
    ],
)
def test_render_rejects_bad_window_or_size(run, monkeypatch, q):
    rid, _ = run
    calls = []
    _fake(monkeypatch, calls)
    r = client.get(
        f"{BASE}/{rid}/layout/render", params={"path": "out/top.gds", **q}, headers=hdr()
    )
    assert r.status_code == 422 and calls == []


def test_oversized_layout_is_413(run, monkeypatch):
    rid, _ = run
    _fake(monkeypatch, [])
    monkeypatch.setenv(viewers.MAX_GDS_MB_ENV, "0")
    r = client.get(f"{BASE}/{rid}/layout/info", params={"path": "out/top.gds"}, headers=hdr())
    assert r.status_code == 413


def test_no_klayout_is_503_with_a_fixed_text(run, monkeypatch):
    rid, _ = run
    monkeypatch.setenv(viewers.KLAYOUT_ENV, "/nonexistent/klayout")
    r = client.get(f"{BASE}/{rid}/layout/info", params={"path": "out/top.gds"}, headers=hdr())
    assert r.status_code == 503 and r.json() == {"detail": "layout viewer unavailable"}
    assert client.get("/v1/viewers").json()["layout"] is False


def test_pip_module_mode_needs_no_klayout_executable(monkeypatch):
    monkeypatch.setenv(viewers.KLAYOUT_ENV, "/nonexistent/klayout")
    monkeypatch.setenv(viewers.PYTHON_ENV, "1")
    present = importlib.util.find_spec("klayout") is not None
    assert (viewers.klayout_bin() == sys.executable) is present
    assert client.get("/v1/viewers").json()["layout"] is present
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert viewers.klayout_bin() is None  # no module: 503 like a missing application


def test_waveforms_are_listed_and_downloadable(run):
    rid, _ = run
    names = {a["path"] for a in client.get(f"{BASE}/{rid}/artifacts", headers=hdr()).json()}
    assert {"out/top.gds", "out/wave.vcd"} <= names
    assert client.get(f"{BASE}/{rid}/artifacts/out/wave.vcd", headers=hdr()).status_code == 200


def test_viewers_availability_is_public(monkeypatch, tmp_path):
    assert set(client.get("/v1/viewers").json()) == {"layout", "waveform"}
    assert client.get("/v1/viewers").json()["waveform"] is False
    (tmp_path / "index.html").write_text("x")
    monkeypatch.setenv(viewers.SURFER_ENV, str(tmp_path))
    assert client.get("/v1/viewers").json()["waveform"] is True


@pytest.mark.skipif(
    importlib.util.find_spec("klayout") is None, reason="needs the klayout pip module"
)
def test_real_batch_script_reads_and_renders_a_gds(run, monkeypatch):
    """The unmocked path: the same script KLayout runs, here under Python with the pip module."""
    rid, _ = run
    monkeypatch.setenv(viewers.KLAYOUT_ENV, "/nonexistent/klayout")  # the module alone is enough
    monkeypatch.setenv(viewers.PYTHON_ENV, "1")
    r = client.get(f"{BASE}/{rid}/layout/info", params={"path": "out/top.gds"}, headers=hdr())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["top_cell"] == "top" and j["bbox"] == [0, 0, 10, 5]
    assert j["layers"] == [{"layer": 1, "datatype": 0, "name": ""}]
    r = client.get(
        f"{BASE}/{rid}/layout/render",
        params={"path": "out/top.gds", "w": 200, "h": 100},
        headers=hdr(),
    )
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", r.content[16:24]) == (200, 100)
    assert len(set(r.content)) > 50  # not a blank image
    assert designs.ARTIFACT_SUFFIXES >= {".vcd", ".fst", ".ghw"}
