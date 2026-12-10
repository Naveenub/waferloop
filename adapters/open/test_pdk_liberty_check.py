import importlib.util
import re
from pathlib import Path

from adapters.open.pdk import PDKS

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_pdk_liberty", ROOT / "images/check_pdk_liberty.py"
)
chk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chk)

PATHS = [p.liberty for p in PDKS.values()]


def test_dockerfile_ls_lists_exactly_the_pdk_py_liberty_paths():
    # The paths the image build `ls`es into /opt/pdk-liberty.txt, read from the Dockerfile text.
    df = (ROOT / "images/tools-sky130.Dockerfile").read_text()
    block = df.split("&& ls /opt/pdk/sky130A/libs.ref", 1)[1].split("> /opt/pdk-liberty.txt", 1)[0]
    listed = re.findall(r"/opt/pdk/\S+?\.lib\b", "/opt/pdk/sky130A/libs.ref" + block)
    assert sorted(listed) == sorted(PATHS) and len(listed) == 3


def test_check_accepts_exact_match():
    assert chk.check(PATHS, PATHS, exists=lambda p: True) == []


def test_check_flags_missing_extra_duplicate_and_absent_file():
    assert any(
        "not in the image list" in m for m in chk.check(PATHS[:2], PATHS, exists=lambda p: True)
    )
    assert any(
        "not in pdk.py" in m
        for m in chk.check([*PATHS, "/opt/pdk/x.lib"], PATHS, exists=lambda p: True)
    )
    assert any(
        "duplicate" in m for m in chk.check([*PATHS, PATHS[0]], PATHS, exists=lambda p: True)
    )
    assert any("not a file" in m for m in chk.check(PATHS, PATHS, exists=lambda p: p != PATHS[0]))
