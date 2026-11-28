from pathlib import Path

from analog_flow.hints import layout_hints

LDO = (Path(__file__).resolve().parents[3] / "tools/analog/ldo/ldo.spice").read_text()


def by_kind(h):
    out = {}
    for x in h:
        out.setdefault(x["kind"], []).append(x)
    return out


def test_ldo_structures_found():
    k = by_kind(layout_hints(LDO, "ldo"))
    assert [set(h["devices"]) for h in k["diff_pair"]] == [{"XM1", "XM2"}]
    mirrors = {frozenset(h["devices"]) for h in k["current_mirror"]}
    assert frozenset({"XM3", "XM4"}) in mirrors and frozenset({"XM6", "XM5"}) in mirrors
    assert len(k["unit_resistor_string"][0]["devices"]) == 4
    assert [h["devices"] for h in k["power_device"]] == [["XMP"]]
    assert "guard_rings" in k


def test_ratio_mirror_says_ratio_and_matched_one_does_not():
    h = {
        frozenset(x["devices"]): x
        for x in layout_hints(LDO, "ldo")
        if x["kind"] == "current_mirror"
    }
    assert "Ratio mirror" in h[frozenset({"XM6", "XM5"})]["advice"]
    assert "Matched mirror" in h[frozenset({"XM3", "XM4"})]["advice"]


def test_unknown_subckt_gives_no_hints():
    assert layout_hints(LDO, "nope") == []


def test_continuation_lines_parsed():
    n = ".subckt t a b\nXM1 a b 0 0 sky130_fd_pr__nfet_01v8\n+ w=70 l=1 nf=70\n.ends\n"
    k = by_kind(layout_hints(n, "t"))
    assert "power_device" in k
