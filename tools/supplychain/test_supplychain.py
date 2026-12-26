"""The supply-chain gate must gate: static checks on the workflow, pinned images in manifests."""

from datetime import date
from pathlib import Path

import yaml

from tools.supplychain.images import images, unpinned
from tools.supplychain.waivers import FILE, active

ROOT = Path(__file__).parents[2]
WF = yaml.safe_load((ROOT / ".github/workflows/supply-chain.yml").read_text())
TEXT = (ROOT / ".github/workflows/supply-chain.yml").read_text()


def test_every_manifest_image_has_a_version_tag():
    found = images(*(str(ROOT / d) for d in ("infra/k3s", "infra/openbao", "infra/dr")))
    assert "openbao/openbao:2.1.0" in found and len(found) > 10
    assert unpinned(found) == []


def test_unpinned_detection():
    assert unpinned(["a/b", "a/b:latest", "a/b:1.0", "a/b@sha256:" + "0" * 64, "reg:5000/a"]) == [
        "a/b",
        "a/b:latest",
        "reg:5000/a",
    ]


def test_trivy_blocks_and_never_runs_in_report_only_mode():
    assert TEXT.count("exit-code") >= 3 and 'exit-code: "0"' not in TEXT and "|| true" not in TEXT
    assert "continue-on-error" not in TEXT
    assert "HIGH,CRITICAL" in TEXT


def test_image_job_needs_scan_and_signs_attests_and_verifies():
    job = WF["jobs"]["image"]
    assert job["needs"] == "scan"
    assert job["permissions"]["id-token"] == "write"
    for cmd in ("cosign sign", "cosign attest", "cosign verify ", "cosign verify-attestation"):
        assert cmd in TEXT
    assert TEXT.index("cosign sign") < TEXT.index("cosign verify ")
    assert "spdx-json" in TEXT and "refs/heads/main" in TEXT


def test_tool_versions_are_pinned_and_top_level_permissions_are_read_only():
    assert WF["permissions"] == {"contents": "read"}
    for v in ("TRIVY_VERSION", "SYFT_VERSION", "COSIGN_VERSION"):
        assert WF["env"][v].startswith("v") and WF["env"][v] != "latest"


def test_waivers_expire_and_name_only_images_in_the_manifests():
    assert active("# c\na:1 2027-01-31\n", date(2027, 1, 31)) == ["a:1"]
    assert active("a:1 2027-01-31\n", date(2027, 2, 1)) == []
    found = images(*(str(ROOT / d) for d in ("infra/k3s", "infra/openbao", "infra/dr")))
    assert set(active(FILE.read_text(), date.min)) <= found
