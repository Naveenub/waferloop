"""Helpers shared by every OpenBackend stage (synthesis, P&R, verification, signoff)."""

from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path

from adapters.contract import StageResult

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}$")
UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
INFRA_EXITS = {125, 126, 127}  # docker could not start / run the command
MAX_RTL_BYTES = 8 * 1024 * 1024
PDK_ROOT = "/opt/pdk"
PDK = "sky130A"
SKY130_LIB_DIR = f"{PDK_ROOT}/{PDK}/libs.ref/sky130_fd_sc_hd/lib"
# Only corners that exist in the baked sky130A install; the cfg value is mapped, never interpolated.
CORNER_LIBS = {
    "tt": "sky130_fd_sc_hd__tt_025C_1v80.lib",
    "ss": "sky130_fd_sc_hd__ss_100C_1v60.lib",
    "ff": "sky130_fd_sc_hd__ff_n40C_1v95.lib",
}


def err(msg: str, kind: str = "backend_error") -> StageResult:
    return StageResult(
        status="error",
        exit_code=-1,
        violations=[{"kind": kind, "severity": "error", "message": msg}],
    )


def local_path(p: str) -> Path:
    return Path(p[len("file://") :] if p.startswith("file://") else p)


def read_text(path: Path) -> str:
    return path.read_text(errors="replace") if path.is_file() else ""


def new_job(work_root: Path, stage: str) -> Path:
    job = work_root / f"{stage}-{uuid.uuid4().hex[:12]}"
    job.mkdir(parents=True)
    return job


def stage_files(
    job: Path, subdir: str, files: list[str], start: int = 0
) -> tuple[list[str], StageResult | None]:
    """Copy host files into job/subdir under collision-free sanitized names.

    Returns (names relative to the job dir, None) or ([], an error StageResult).
    """
    dest = job / subdir
    dest.mkdir(exist_ok=True)
    staged: list[str] = []
    total = 0
    for i, p in enumerate(files, start):
        f = local_path(p)
        if not f.is_file():
            return [], err(f"file not found: {f.name}", "bad_input")
        total += f.stat().st_size
        if total > MAX_RTL_BYTES:
            return [], err("input exceeds size limit", "bad_input")
        name = f"{i:03d}_{UNSAFE.sub('_', f.name)}"
        shutil.copyfile(f, dest / name)
        staged.append(f"{subdir}/{name}")
    return staged, None
