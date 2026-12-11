import re
from pathlib import Path

from eval.harness import BlockResult, Report, load_suite, run

SUITE = Path(__file__).parent / "suites" / "rtl_to_gds_smoke.yaml"


def test_load_suite():
    cfg = load_suite(SUITE)
    assert cfg["suite"] == "rtl_to_gds_smoke" and len(cfg["blocks"]) == 5


def test_no_placeholder_sources_and_pins_are_full_shas():
    text = SUITE.read_text()
    assert "todo" not in text
    revs = re.findall(r"^\s+rev:\s*(\S+)", text, re.M)
    assert len(revs) >= 3
    assert all(re.fullmatch(r"[0-9a-f]{40}", r) for r in revs)


def test_clean_rate():
    r = Report("x", [BlockResult("a", True, True, True), BlockResult("b", True, False, True)])
    assert r.gds_clean_rate == 0.5


def test_gate_passes_at_zero_threshold_and_dry_run():
    assert run(SUITE, dry_run=True) == 0
    assert run(SUITE, dry_run=False, runner=object()) == 0  # no harness-driven blocks, no runs


# ---- P1 suite ------------------------------------------------------------------------------
P1 = Path(__file__).parent / "suites" / "p1_rtl_to_gds.yaml"


def test_p1_suite_shape_matches_blueprint_exit_criterion():
    from eval.harness import runnable, validate_suite

    cfg = load_suite(P1)
    assert len(cfg["blocks"]) == 20 and all(runnable(b) for b in cfg["blocks"])
    assert cfg["pdks"] == ["sky130", "gf180", "ihp_sg13g2"]
    assert cfg["gds_clean_threshold"] == 0.70
    assert validate_suite(cfg) == []
    assert all(re.fullmatch(r"[0-9a-f]{40}", b["rev"]) for b in cfg["blocks"])
    assert all(b["license"] for b in cfg["blocks"])


def test_p1_suite_files_exist_where_local_and_p0_blocks_unchanged():
    from eval.sources import REPO_ROOT

    cfg = load_suite(P1)
    smoke = {b["name"]: b for b in load_suite(SUITE)["blocks"]}
    for b in cfg["blocks"]:
        for f in b.get("extra_files", []):
            assert (REPO_ROOT / f).is_file()
        if b["name"] in smoke and "rev" in smoke[b["name"]]:
            assert (b["source"], b["rev"], b["files"]) == (
                smoke[b["name"]]["source"],
                smoke[b["name"]]["rev"],
                smoke[b["name"]]["files"],
            )


def test_validate_suite_catches_bad_blocks():
    from eval.harness import validate_suite

    base = {"pdks": ["sky130"], "blocks": []}
    good = {"name": "a", "top": "a", "source": "git:o/r", "rev": "a" * 40, "files": ["a.v"],
            "clock_period_ns": 10}  # fmt: skip
    assert validate_suite({**base, "blocks": [good]}) == []
    for bad in (
        {**good, "rev": "main"},
        {**good, "files": []},
        {k: v for k, v in good.items() if k != "top"},
        {**good, "frontend": "vivado"},
    ):
        assert validate_suite({**base, "blocks": [bad]})
    assert validate_suite({**base, "blocks": [good, good]})  # duplicate names
    assert validate_suite({"pdks": ["tsmc5"], "blocks": [good]})


def test_gate_is_per_pdk_and_missing_pdk_fails():
    rs = [BlockResult("a", True, True, True, pdk="sky130"), BlockResult("a", pdk="gf180")]
    rep = Report("x", rs, pdks=["sky130", "gf180"])
    assert rep.rate_by_pdk() == {"sky130": 1.0, "gf180": 0.0}
    assert not rep.passes(0.7)
    assert not Report("x", [], pdks=["sky130"]).passes(0.7)
    assert Report("x", rs[:1], pdks=["sky130"]).passes(0.7)


def test_clean_requires_gds_drc_and_lvs():
    assert BlockResult("a", True, True, True).clean
    for kw in ({"flow_ok": False}, {"drc_clean": False}, {"lvs_clean": False}):
        args = {"flow_ok": True, "drc_clean": True, "lvs_clean": True, **kw}
        assert not BlockResult("a", **args).clean


class FakeBlockRunner:
    def __init__(self, clean_names):
        self.clean_names, self.seen = set(clean_names), []

    def run(self, block, pdk):
        self.seen.append((block["name"], pdk))
        ok = block["name"] in self.clean_names
        return BlockResult(block["name"], ok, ok, ok, pdk=pdk, stop_reason="" if ok else "x")


def test_run_executes_matrix_gates_and_writes_report(tmp_path):
    import json

    cfg = load_suite(P1)
    names = [b["name"] for b in cfg["blocks"]]
    out = tmp_path / "r.json"
    ok = FakeBlockRunner(names[:14])  # 14/20 = 0.70 on every PDK
    assert run(P1, runner=ok, out=out) == 0 and len(ok.seen) == 60
    rep = json.loads(out.read_text())
    assert rep["summary"]["gds_clean_rate_by_pdk"]["gf180"] == 0.7 and not rep["summary"]["partial"]
    assert run(P1, runner=FakeBlockRunner(names[:13])) == 1  # 0.65 < 0.70


def test_run_subset_is_marked_partial_and_bad_suite_exits_2(tmp_path):
    import json

    out = tmp_path / "r.json"
    r = FakeBlockRunner(["picorv32"])
    run(P1, runner=r, out=out, only_blocks=["picorv32"], only_pdks=["sky130"])
    assert r.seen == [("picorv32", "sky130")]
    assert json.loads(out.read_text())["summary"]["partial"] is True
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "suite: b\nblocks: [{name: a, top: a, source: 'git:o/r', rev: main, files: [a.v]}]\n"
    )
    assert run(bad, dry_run=True) == 2


def test_growth_suite_is_100_blocks_and_contains_p1():
    from eval.harness import runnable, validate_suite

    p1, cfg = load_suite(P1), load_suite(P1.with_name("rtl_to_gds_100.yaml"))
    assert len(cfg["blocks"]) == 100 and all(runnable(b) and b["license"] for b in cfg["blocks"])
    assert cfg["blocks"][:20] == p1["blocks"]
    assert validate_suite(cfg) == []
