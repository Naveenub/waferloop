from tools.flows import ibex_slang_check as c


def test_script_has_no_edit_and_asserts_check():
    s = c.yosys_script("ibex_top", ["SYNTHESIS"], ["/src/rtl"], ["/src/rtl/a.sv"])
    assert s.split("; ")[0] == "plugin -i slang"
    assert "read_slang --top ibex_top -DSYNTHESIS -I/src/rtl /src/rtl/a.sv" in s
    assert s.endswith("flatten; check -assert")


def test_container_paths_map_src_and_repo_mounts(tmp_path):
    src = tmp_path / "src"
    (src / "rtl").mkdir(parents=True)
    f, i = c.container_paths(
        [src / "rtl/a.sv", c.REPO_ROOT / "tools/flows/ibex/prim_buf.sv"], [src / "rtl"], src
    )
    assert f == ["/src/rtl/a.sv", "/repo/tools/flows/ibex/prim_buf.sv"] and i == ["/src/rtl"]


def test_verdict_needs_rc0_and_the_pinned_plugin_rev():
    assert c.verdict(1, f"yosys-slang {c.PLUGIN_REV}")[0] == 1
    assert c.verdict(0, "yosys-slang deadbee")[0] == 2
    assert c.verdict(0, f"/nix/store/x-yosys-slang-{c.PLUGIN_REV}")[0] == 0
