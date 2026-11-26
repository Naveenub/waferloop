"""Turn a LibreLane run directory into the P0 baseline record (docs/baseline.json + baseline.md).

Never invents numbers: a metric missing from the run is recorded as null and the status becomes
"incomplete".
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from adapters.manifest import config_hash, run_manifest  # noqa: E402

BEGIN, END = "<!-- baseline:begin -->", "<!-- baseline:end -->"


def read_lock(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def ppa_from_metrics(m: dict) -> dict:
    """Map LibreLane metric names to the ppa_metric columns (blueprint section 7)."""

    def get(k: str):
        return m.get(k)

    power_w = get("power__total")
    magic, klayout, lvs = (
        get("magic__drc_error__count"),
        get("klayout__drc_error__count"),
        get("design__lvs_error__count"),
    )
    return {
        "wns_ns": get("timing__setup__ws"),
        "tns_ns": get("timing__setup__tns"),
        "hold_ws_ns": get("timing__hold__ws"),
        "area_um2": get("design__instance__area"),
        "core_area_um2": get("design__core__area"),
        "power_mw": None if power_w is None else power_w * 1000.0,
        "utilization": get("design__instance__utilization"),
        "drc_count": magic,  # Magic DRC is the primary signoff count; KLayout reported separately
        "klayout_drc_count": klayout,
        "lvs_error_count": lvs,
        "lvs_clean": None if lvs is None else lvs == 0,
        "xor_difference_count": get("design__xor_difference__count"),
    }


def build_record(run_dir: Path, config: Path, tool_versions: Path, source_sha: str, lock: Path):
    metrics = json.loads((run_dir / "final" / "metrics.json").read_text())
    gds = sorted((run_dir / "final" / "gds").glob("*.gds"))
    ppa = ppa_from_metrics(metrics)
    required = ["wns_ns", "tns_ns", "area_um2", "power_mw", "drc_count", "lvs_clean"]
    missing = [k for k in required if ppa[k] is None]
    if not gds:
        missing.append("gds")
    lk = read_lock(lock)
    cfg_text = config.read_text()
    manifest = run_manifest(
        {"picorv32.v@" + lk["PICORV32_SHA"]: source_sha},
        {
            "librelane": lk["LIBRELANE_TAG"] + "@" + lk["LIBRELANE_SHA"],
            "sky130_open_pdks": lk["SKY130_PDK_HASH"],
            "base_image": lk["BASE_IMAGE"]
            + (("@" + lk["BASE_IMAGE_DIGEST"]) if lk["BASE_IMAGE_DIGEST"] else ""),
            "nix": lk["NIX_VERSION"],
        },
        {"config_yaml": cfg_text},
    )
    clean = (
        not missing
        and ppa["drc_count"] == 0
        and ppa["klayout_drc_count"] in (0, None)
        and ppa["lvs_clean"] is True
    )
    return {
        "design": "picorv32",
        "pdk": "sky130A",
        "status": "incomplete" if missing else ("gds_clean" if clean else "gds_with_violations"),
        "missing": missing,
        "gds": [p.name for p in gds],
        "ppa": ppa,
        "manifest": manifest,
        "config_hash": config_hash({"config_yaml": cfg_text}),
        "tool_versions_raw": tool_versions.read_text().strip().splitlines(),
        "base_image_pinned_by_digest": bool(lk["BASE_IMAGE_DIGEST"]),
    }


def _f(v, fmt="{:.3f}"):
    return "n/a" if v is None else fmt.format(v)


def render_md(r: dict) -> str:
    p = r["ppa"]
    lines = [
        BEGIN,
        f"Status: **{r['status']}**"
        + (f" (missing: {', '.join(r['missing'])})" if r["missing"] else ""),
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| config_hash | `{r['config_hash']}` |",
        f"| WNS (ns) | {_f(p['wns_ns'])} |",
        f"| TNS (ns) | {_f(p['tns_ns'])} |",
        f"| Hold WS (ns) | {_f(p['hold_ws_ns'])} |",
        f"| Instance area (um2) | {_f(p['area_um2'], '{:.0f}')} |",
        f"| Power (mW) | {_f(p['power_mw'])} |",
        f"| Utilization | {_f(p['utilization'], '{:.2f}')} |",
        f"| Magic DRC errors | {p['drc_count']} |",
        f"| KLayout DRC errors | {p['klayout_drc_count']} |",
        f"| LVS errors / clean | {p['lvs_error_count']} / {p['lvs_clean']} |",
        f"| GDS | {', '.join(r['gds']) or 'none'} |",
        "",
        "Pins:",
        "",
        *[f"- {k}: `{v}`" for k, v in r["manifest"]["tool_versions"].items()],
        *[f"- input {k}: sha256 `{v}`" for k, v in r["manifest"]["inputs"].items()],
        "",
        "Tool versions reported by the image:",
        "",
        "```",
        *r["tool_versions_raw"],
        "```",
    ]
    if not r["base_image_pinned_by_digest"]:
        lines += [
            "",
            "Warning: base image pinned by tag only; set BASE_IMAGE_DIGEST (make image-digest).",
        ]
    lines.append(END)
    return "\n".join(lines)


def update_md(path: Path, block: str) -> None:
    text = (
        path.read_text() if path.exists() else "# Baseline: PicoRV32 to GDS on SKY130 (by hand)\n"
    )
    if BEGIN in text and END in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        text = head + block + tail
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    path.write_text(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--tool-versions", type=Path, required=True)
    ap.add_argument("--source-sha256", required=True)
    ap.add_argument("--lock", type=Path, required=True)
    ap.add_argument("--out-json", type=Path, required=True)
    ap.add_argument("--out-md", type=Path, required=True)
    a = ap.parse_args(argv)
    rec = build_record(a.run_dir, a.config, a.tool_versions, a.source_sha256, a.lock)
    a.out_json.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
    update_md(a.out_md, render_md(rec))
    print(rec["status"], rec["missing"])
    return 0 if rec["status"] != "incomplete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
