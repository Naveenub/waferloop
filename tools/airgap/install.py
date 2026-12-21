"""Air-gapped install. `python -m tools.airgap.install --bundle B --root SHA --secrets prod.yaml`

Runs on the air-gapped k3s host with no network. Every step is timed and the total is checked against the P5 target 
(under one day); the report is written even when a step fails and is never overwritten.

  preflight  tools on PATH, fresh target directories, a production secrets file
  verify     bundle hashes against the out-of-band --root, then the release gate (all pinned, licences reviewed), then
             free disk
  images     registry images -> containerd; the tool image -> Docker, image ID must equal the pin
  models     model tars -> --models-dir, each must carry its LICENSE
  source     extract waferloop-src.tgz (the manifests applied are the hashed ones) and the wheels
  secrets    replace secrets-dev.yaml with the operator's file; refuse a missing secret or dev value
  apply      kubectl apply -k, wait for the rollouts and jobs
  serve      bind --models-dir to the vLLM volume, start vLLM, one completion (--no-serve skips)
  migrate    alembic from the bundled wheels, wl_app login
  smoke      infra/k3s/smoke.sh

Serving needs an NVIDIA GPU node, its device plugin and `nvidia` as the default container runtime.

Needs: Python 3.12 (stdlib; PyYAML for the secrets check), k3s, kubectl, bash, and Docker if the bundle holds a local
image. Multi-node k3s: import the images on every node (--ctr).
"""

from __future__ import annotations

import argparse
import base64
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from tools.airgap import bundle as B

BUDGET_S = 24 * 3600
DEV_SECRETS, PROD_SECRETS = "secrets-dev.yaml", "secrets-prod.yaml"
VLLM_URL = "http://vllm.wl-workflow.svc:8000/v1"
# runs inside the vLLM pod, so it needs no extra image and no port-forward
PROBE = (
    "import json,os,urllib.request as u;"
    "r=u.Request('http://127.0.0.1:8000/v1/chat/completions',"
    "json.dumps({'model':'Qwen/Qwen3-Coder-30B-A3B-Instruct','max_tokens':8,"
    "'messages':[{'role':'user','content':'hi'}]}).encode(),"
    "{'Content-Type':'application/json','Authorization':'Bearer '+os.environ['VLLM_API_KEY']});"
    "assert json.load(u.urlopen(r,timeout=300))['choices']"
)
Run = Callable[..., str]  # run(cmd, cwd=None, env=None) -> stdout; raises InstallError


class InstallError(Exception):
    pass


def _run(cmd: Sequence[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    try:
        r = subprocess.run(list(cmd), cwd=cwd, env=env, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as e:
        tail = (getattr(e, "stderr", "") or str(e)).strip()[-400:]
        raise InstallError(f"{shlex.join(cmd)}: {tail}") from e
    return r.stdout


@dataclass
class Ctx:
    bundle: Path
    root: str
    secrets: Path
    work: Path
    models_dir: Path
    run: Run = _run
    which: Callable[[str], str | None] = shutil.which
    disk_free: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free
    ctr: tuple[str, ...] = ("k3s", "ctr", "-n", "k8s.io")
    docker: str = "docker"
    kubectl: str = "kubectl"
    serve: bool = False
    entries: list[dict] = field(default_factory=list)

    @property
    def src(self) -> Path:
        return self.work / "waferloop"

    def of_kind(self, kind: str) -> list[dict]:
        return [e for e in self.entries if e["kind"] == kind]


def secret_index(text: str) -> dict[tuple[str | None, str], dict[str, str]]:
    import yaml

    out: dict[tuple[str | None, str], dict[str, str]] = {}
    for d in yaml.safe_load_all(text):
        if isinstance(d, dict) and d.get("kind") == "Secret":
            vals = {k: str(v) for k, v in (d.get("stringData") or {}).items()}
            for k, v in (d.get("data") or {}).items():
                vals[k] = base64.b64decode(v).decode(errors="replace")
            out[(d["metadata"].get("namespace"), d["metadata"]["name"])] = vals
    return out


def secret_problems(dev: str, prod: str) -> list[str]:
    """Every secret and key in the dev file must exist in the production file with another value."""
    want, have = secret_index(dev), secret_index(prod)
    out = []
    for (ns, name), keys in sorted(want.items(), key=str):
        got = have.get((ns, name))
        if got is None:
            out.append(f"{ns}/{name}: missing from the production secrets")
            continue
        for k, v in keys.items():
            if k not in got:
                out.append(f"{ns}/{name}.{k}: missing")
            elif got[k] == v:
                out.append(f"{ns}/{name}.{k}: still the dev value")
    return out


def extract(tar: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar) as t:
        t.extractall(dest, filter="data")  # refuses absolute paths, `..`, links out of dest


def step_preflight(c: Ctx) -> None:
    need = [c.ctr[0], c.kubectl, "bash"]
    if any(_docker_image(e) for e in _entries_unverified(c)):
        need.append(c.docker)
    miss = [t for t in need if not c.which(t)]
    if miss:
        raise InstallError(f"not on PATH: {', '.join(miss)}")
    if not c.secrets.is_file():
        raise InstallError(f"{c.secrets}: production secrets file not found")
    for d in (c.work, c.models_dir):
        if d.exists() and any(d.iterdir()):
            raise InstallError(f"{d} is not empty: a clean install needs a fresh directory")
    if c.serve:  # fail now, not after an hour of imports
        jp = r"jsonpath={.items[*].status.allocatable.nvidia\.com/gpu}"
        if not any(n != "0" for n in c.run([c.kubectl, "get", "nodes", "-o", jp]).split()):
            raise InstallError(
                "no node offers nvidia.com/gpu (install the device plugin, or --no-serve)"
            )


def _docker_image(e: dict) -> bool:
    return bool(e.get("local")) and e.get("target") != "k3s"          


def _entries_unverified(c: Ctx) -> list[dict]:
    """Only to decide which tools to look for; trust comes from step_verify."""
    try:
        return json.loads((c.bundle / "bundle.json").read_text())["artifacts"]
    except (OSError, ValueError, KeyError):
        return []


def step_verify(c: Ctx) -> None:
    problems = B.verify(c.bundle, c.root)
    if problems:
        raise InstallError("bundle: " + "; ".join(problems))
    c.entries = json.loads((c.bundle / "bundle.json").read_text())["artifacts"]
    problems = B.structural_problems(c.entries) + B.release_problems(c.entries)
    if problems:
        raise InstallError("not a release bundle: " + "; ".join(problems))
    size = lambda kinds: sum(e["bytes"] for e in c.entries if e["kind"] in kinds)  # noqa: E731
    for path, n in (
        (c.models_dir.parent, size({"model"})),
        (c.work.parent, 3 * size({"source", "wheels"})),
        (
            Path("/var/lib/rancher") if Path("/var/lib/rancher").exists() else Path("/"),
            2 * size({"image"}),
        ),
    ):
        if c.disk_free(path) < n:
            raise InstallError(f"{path}: needs {n} bytes free, has {c.disk_free(path)}")


def step_images(c: Ctx) -> None:
    for e in c.of_kind("image"):
        f = c.bundle / e["file"]
        if _docker_image(e):
            c.run([c.docker, "load", "-i", str(f)])
            have = c.run([c.docker, "image", "inspect", "--format", "{{.Id}}", e["ref"]]).strip()
            if have != e["digest"]:
                raise InstallError(f"{e['ref']}: loaded image is {have}, bundle pins {e['digest']}")
        else:
            c.run([*c.ctr, "images", "import", str(f)])


def step_models(c: Ctx) -> None:
    c.models_dir.mkdir(parents=True, exist_ok=True)
    for e in c.of_kind("model"):
        extract(c.bundle / e["file"], c.models_dir)
        dest = c.models_dir / Path(e["file"]).stem
        if not any(dest.glob("LICENSE*")):
            raise InstallError(f"{e['ref']}: extracted without its LICENSE file")


def step_source(c: Ctx) -> None:
    for kind in ("source", "wheels"):
        for e in c.of_kind(kind):
            extract(c.bundle / e["file"], c.work)
    if not (c.src / "infra/k3s/kustomization.yaml").is_file():
        raise InstallError("source archive has no infra/k3s/kustomization.yaml")
    py = c.work / "venv/bin/python"
    c.run([sys.executable, "-m", "venv", str(c.work / "venv")])
    reqs = B.data_requirements(c.src)
    c.run(
        [
            str(py),
            "-m",
            "pip",
            "install",
            "-q",
            "--no-index",
            "--find-links",
            str(c.work / "wheels"),
            *reqs,
        ]
    )


def step_secrets(c: Ctx) -> None:
    k3s = c.src / "infra/k3s"
    problems = secret_problems((k3s / DEV_SECRETS).read_text(), c.secrets.read_text())
    if problems:
        raise InstallError("secrets: " + "; ".join(problems))
    kust = k3s / "kustomization.yaml"
    text = kust.read_text()
    if f"  - {DEV_SECRETS}\n" not in text:
        raise InstallError(f"kustomization.yaml does not list {DEV_SECRETS}")
    shutil.copy2(c.secrets, k3s / PROD_SECRETS)
    kust.write_text(text.replace(f"  - {DEV_SECRETS}\n", f"  - {PROD_SECRETS}\n"))


def step_apply(c: Ctx) -> None:
    k = c.kubectl
    c.run([k, "-n", "wl-identity", "delete", "job/openfga-bootstrap", "--ignore-not-found"])
    c.run([k, "apply", "-k", str(c.src / "infra/k3s")])
    waits = [
        (
            "wl-data",
            "rollout",
            "status",
            "statefulset/postgres",
            "statefulset/seaweedfs",
            "statefulset/qdrant",
        ),
        (
            "wl-workflow",
            "rollout",
            "status",
            "deploy/temporal",
            "deploy/temporal-ui",
            "deploy/litellm",
        ),
        ("wl-obs", "rollout", "status", "deploy/langfuse", "deploy/prometheus", "deploy/grafana"),
        ("wl-data", "wait", "--for=condition=complete", "job/s3-make-buckets"),
        (
            "wl-identity",
            "rollout",
            "status",
            "deploy/keycloak",
            "deploy/openfga",
            "deploy/opa",
            "deploy/apicurio",
        ),
        ("wl-identity", "wait", "--for=condition=complete", "job/openfga-bootstrap"),
    ]
    for ns, verb, *rest in waits:
        c.run([k, "-n", ns, verb, *rest, "--timeout=600s"])


def step_serve(c: Ctx) -> None:
    if not c.serve:
        return
    prod = secret_index(c.secrets.read_text())
    url = prod.get(("wl-workflow", "litellm-secrets"), {}).get("VLLM_BASE_URL")
    if url != VLLM_URL:
        raise InstallError(f"litellm-secrets VLLM_BASE_URL must be {VLLM_URL}, is {url!r}")
    overlay = c.work / "serving"
    overlay.mkdir(parents=True, exist_ok=True)
    meta = {"name": "vllm-models", "namespace": "wl-workflow"}
    pv = {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": "vllm-models"},
        "spec": {
            "capacity": {"storage": "100Gi"},
            "accessModes": ["ReadWriteOnce"],
            "persistentVolumeReclaimPolicy": "Retain",
            "storageClassName": "",
            "claimRef": meta,
            "hostPath": {"path": str(c.models_dir.resolve()), "type": "Directory"},
        },
    }
    claim = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": meta,
        "spec": {"storageClassName": "", "volumeName": "vllm-models"},
    }
    # JSON is valid YAML, so kustomize reads these and the host needs no YAML writer
    (overlay / "pv.yaml").write_text(json.dumps(pv))
    (overlay / "kustomization.yaml").write_text(
        json.dumps(
            {
                "apiVersion": "kustomize.config.k8s.io/v1beta1",
                "kind": "Kustomization",
                "resources": ["../waferloop/models/serving", "pv.yaml"],
                "patches": [{"patch": json.dumps(claim)}],
            }
        )
    )
    k = [c.kubectl]
    c.run([*k, "apply", "-k", str(overlay)])
    k += ["-n", "wl-workflow"]
    c.run([*k, "rollout", "status", "deploy/vllm", "--timeout=1200s"])
    c.run([*k, "exec", "deploy/vllm", "--", "python3", "-c", PROBE])


def step_migrate(c: Ctx) -> None:
    import os

    env = {**os.environ, "PATH": f"{c.work / 'venv/bin'}:{os.environ.get('PATH', '')}"}
    c.run(["bash", "infra/k3s/migrate.sh"], cwd=c.src, env=env)


def step_smoke(c: Ctx) -> None:
    c.run(["bash", "infra/k3s/smoke.sh"], cwd=c.src)


STEPS: list[tuple[str, Callable[[Ctx], None]]] = [
    ("preflight", step_preflight),
    ("verify", step_verify),
    ("images", step_images),
    ("models", step_models),
    ("source", step_source),
    ("secrets", step_secrets),
    ("apply", step_apply),
    ("serve", step_serve),
    ("migrate", step_migrate),
    ("smoke", step_smoke),
]


def install(
    c: Ctx,
    steps: list[tuple[str, Callable[[Ctx], None]]] = STEPS,
    clock: Callable[[], float] = time.monotonic,
    budget_s: float = BUDGET_S,
) -> dict:
    started, t0, rows, error = datetime.now(UTC).isoformat(), clock(), [], None
    for name, fn in steps:
        t = clock()
        try:
            fn(c)
            rows.append({"step": name, "seconds": round(clock() - t, 1), "ok": True})
        except (InstallError, OSError, ValueError, KeyError) as e:
            error = f"{name}: {e}"
            rows.append(
                {"step": name, "seconds": round(clock() - t, 1), "ok": False, "error": str(e)}
            )
            break
    total = clock() - t0
    return {
        "ok": error is None,
        "error": error,
        "bundle_root": c.root,
        "served": c.serve and error is None,
        "started": started,
        "finished": datetime.now(UTC).isoformat(),
        "total_seconds": round(total, 1),
        "budget_seconds": budget_s,
        "within_budget": error is None and total <= budget_s,
        "steps": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--root", required=True, help="sha256 of bundle.json, carried out of band")
    ap.add_argument("--secrets", type=Path, required=True, help="production Secret manifests")
    ap.add_argument("--work", type=Path, default=Path("/opt/waferloop-install"))
    ap.add_argument("--models-dir", type=Path, default=Path("/srv/waferloop/models"))
    ap.add_argument("--ctr", default="k3s ctr -n k8s.io")
    ap.add_argument("--report", type=Path, default=Path("install-report.json"))
    ap.add_argument("--budget-hours", type=float, default=24)
    ap.add_argument("--no-serve", action="store_true", help="host without a GPU: do not start vLLM")
    a = ap.parse_args(argv)
    ctx = Ctx(a.bundle, a.root, a.secrets, a.work, a.models_dir, ctr=tuple(shlex.split(a.ctr)))
    ctx.serve = not a.no_serve
    report = install(ctx, budget_s=a.budget_hours * 3600)
    with a.report.open("x") as f:  # never overwrite an earlier report
        json.dump(report, f, indent=2)
    for r in report["steps"]:
        print(f"{'ok  ' if r['ok'] else 'FAIL'} {r['step']:<10} {r['seconds']:>9.1f}s")
    print(f"total {report['total_seconds']}s of {report['budget_seconds']}s -> {a.report}")
    if report["error"]:
        print(f"install: {report['error']}", file=sys.stderr)
    return 0 if report["within_budget"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
