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
