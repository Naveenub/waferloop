"""Run manifest: every artifact reproducible from (inputs, tool versions, config hash)."""

import hashlib
import json
from pathlib import Path

_GDS_ENDLIB = 0x04
_GDS_TIMESTAMPED = frozenset({0x01, 0x05})  # BGNLIB, BGNSTR: modification and access dates


def config_hash(cfg: dict) -> str:
    canon = json.dumps(cfg, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def run_manifest(inputs: dict[str, str], tool_versions: dict[str, str], cfg: dict) -> dict:
    return {
        "inputs": dict(sorted(inputs.items())),
        "tool_versions": dict(sorted(tool_versions.items())),
        "config_hash": config_hash(cfg),
    }


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def gds_digest(path: str | Path) -> str:
    """SHA-256 of a GDSII stream with the BGNLIB/BGNSTR date fields zeroed.

    Two runs that produce the same layout can still differ byte for byte in the dates the writer
    stamps into the library and each cell; those must not read as a reproducibility failure.
    Everything else (geometry, names, units) is hashed as written. Raises ValueError on a stream
    that is not well formed, so a truncated GDS cannot pass as a digest.
    """
    data = Path(path).read_bytes()
    h, pos = hashlib.sha256(), 0
    while pos < len(data):
        if pos + 4 > len(data):
            raise ValueError("truncated GDS record header")
        length, rtype = int.from_bytes(data[pos : pos + 2], "big"), data[pos + 2]
        if length < 4 or pos + length > len(data):
            raise ValueError(f"bad GDS record length {length} at byte {pos}")
        h.update(data[pos : pos + 4])
        h.update(bytes(length - 4) if rtype in _GDS_TIMESTAMPED else data[pos + 4 : pos + length])
        pos += length
        if rtype == _GDS_ENDLIB:
            if data[pos:].strip(b"\x00"):
                raise ValueError("data after GDS ENDLIB")
            return h.hexdigest()
    raise ValueError("GDS stream has no ENDLIB record")
