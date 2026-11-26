"""Run manifest: every artifact reproducible from (inputs, tool versions, config hash)."""

import hashlib
import json


def config_hash(cfg: dict) -> str:
    canon = json.dumps(cfg, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def run_manifest(inputs: dict[str, str], tool_versions: dict[str, str], cfg: dict) -> dict:
    return {
        "inputs": dict(sorted(inputs.items())),
        "tool_versions": dict(sorted(tool_versions.items())),
        "config_hash": config_hash(cfg),
    }
