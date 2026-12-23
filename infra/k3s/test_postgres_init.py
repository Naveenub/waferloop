"""The postgres init script runs once, on an empty data dir; a bug in it crash-loops the first start."""

import os
import re
import stat
import subprocess
from pathlib import Path

import yaml

DATABASES = {
    "temporal",
    "temporal_visibility",
    "langfuse",
}  # temporal.yaml, langfuse.yaml, smoke.sh


def _script() -> str:
    docs = yaml.safe_load_all((Path(__file__).parent / "postgres.yaml").read_text())
    cm = next(
        d for d in docs if d and d["kind"] == "ConfigMap" and d["metadata"]["name"] == "pg-init"
    )
    return cm["data"]["01-databases.sh"]


def test_script_parses():
    r = subprocess.run(["bash", "-n"], input=_script(), text=True, capture_output=True)
    assert r.returncode == 0, r.stderr


def test_script_creates_exactly_the_expected_databases():
    loop = re.search(r"for db in ([^;]+); do", _script())
    assert loop and set(loop.group(1).split()) == DATABASES


def test_script_calls_psql_once_per_database(tmp_path):
    log = tmp_path / "psql.log"
    psql = tmp_path / "psql"
    psql.write_text(f'#!/bin/sh\necho "ARGS $*" >> {log}\ncat >> {log}\n')
    psql.chmod(psql.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "POSTGRES_USER": "waferloop"}
    r = subprocess.run(["bash", "-c", _script()], env=env, text=True, capture_output=True)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    calls = [line for line in lines if line.startswith("ARGS ")]
    assert calls == ["ARGS -v ON_ERROR_STOP=1 -U waferloop -d postgres"] * len(DATABASES)
    created = {m.group(1) for line in lines if (m := re.search(r"create database (\w+)", line))}
    assert created == DATABASES
