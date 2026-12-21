import io
import tarfile
from pathlib import Path

import pytest
import yaml

from tools.airgap import bundle as B
from tools.airgap import install as I  # noqa: E741

REPO = Path(__file__).resolve().parents[2]
REG, LOCAL = "sha256:" + "a" * 64, "sha256:" + "d" * 64
DEV = (
    "apiVersion: v1\nkind: Secret\nmetadata: {name: pg-credentials, namespace: wl-data}\n"
    "stringData: {POSTGRES_PASSWORD: waferloop-dev, APP_PASSWORD: wl-app-dev}\n"
)
PROD = DEV.replace("waferloop-dev", "x9!real").replace("wl-app-dev", "y7!real")
KUST = "resources:\n  - namespaces.yaml\n  - secrets-dev.yaml\n  - postgres.yaml\n"
PYPROJECT = '[project]\nname="x"\n[project.optional-dependencies]\ndata=["alembic>=1.13"]\n'


def _tar(path: Path, files: dict[str, str], mode="w") -> None:
    with tarfile.open(path, mode) as t:
        for name, body in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(body.encode())
            t.addfile(ti, io.BytesIO(body.encode()))


@pytest.fixture
def made(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "pg.tar").write_bytes(b"pg")
    (src / "tools.tar").write_bytes(b"tools")
    (src / "m.LICENSE").write_text("MIT")
    _tar(src / "m.tar", {"m/LICENSE": "MIT", "m/w.bin": "w"})
    _tar(src / "wheels.tar", {"wheels/a.whl": "w"})
    _tar(
        src / "waferloop-src.tgz",
        {
            "waferloop/infra/k3s/kustomization.yaml": KUST,
            "waferloop/infra/k3s/secrets-dev.yaml": DEV,
            "waferloop/pyproject.toml": PYPROJECT,
        },
        "w:gz",
    )
    man = tmp_path / "m.yaml"
    man.write_text(
        yaml.safe_dump(
            {
                "artifacts": [
                    {"kind": "image", "ref": "postgres:16.4", "file": "pg.tar", "digest": REG},
                    {"kind": "image", "ref": "wl/tools:p1", "file": "tools.tar", "digest": LOCAL, "local": True},  # noqa: E501
                    {"kind": "model", "ref": "m", "file": "m.tar", "revision": "b" * 40, "licence": "MIT",  # noqa: E501
                     "licence_file": "m.LICENSE", "review": "A. Reviewer on 2026-12-14"},
                    {"kind": "licence", "ref": "m", "file": "m.LICENSE"},
                    {"kind": "wheels", "ref": "w", "file": "wheels.tar"},
                    {"kind": "source", "ref": "waferloop", "file": "waferloop-src.tgz"},
                ]
            }
        )
    )  # fmt: skip
    out = tmp_path / "bundle"
    B.build(man, src, out)
    secrets = tmp_path / "prod.yaml"
    secrets.write_text(PROD)
    return man, src, out, B.root_hash(out), secrets


class Fake:
    def __init__(self, image_id=LOCAL):
        self.calls, self.image_id = [], image_id

    def __call__(self, cmd, cwd=None, env=None):
        self.calls.append(list(cmd))
        return self.image_id + "\n" if "{{.Id}}" in cmd else ""


def _ctx(tmp_path, out, root, secrets, run, **kw):
    return I.Ctx(out, root, secrets, tmp_path / "work", tmp_path / "models", run=run,
                 which=lambda t: "/usr/bin/" + t, disk_free=lambda p: 1 << 60, **kw)  # fmt: skip


def _clock():
    t = iter(range(0, 10**6, 10))
    return lambda: float(next(t))


def test_clean_install_runs_every_step_in_order_and_is_timed(tmp_path, made):
    _, _, out, root, secrets = made
    run = Fake()
    c = _ctx(tmp_path, out, root, secrets, run)
    rep = I.install(c, clock=_clock())
    assert rep["ok"] and rep["within_budget"], rep
    assert [s["step"] for s in rep["steps"]] == [n for n, _ in I.STEPS]
    assert rep["total_seconds"] > 0 and rep["budget_seconds"] == 24 * 3600
    cmds = [" ".join(x) for x in run.calls]
    assert any(x.startswith("k3s ctr -n k8s.io images import") and "pg.tar" in x for x in cmds)
    assert any(
        x.startswith("docker load -i") and "tools.tar" in x for x in cmds
    )  # local image: Docker
    assert not any("tools.tar" in x and "ctr" in x for x in cmds)
    assert any("pip install -q --no-index --find-links" in x and "alembic>=1.13" in x for x in cmds)
    assert cmds.index(next(x for x in cmds if "apply -k" in x)) < cmds.index(
        "bash infra/k3s/migrate.sh"
    )
    assert cmds[-1] == "bash infra/k3s/smoke.sh"
    assert (tmp_path / "models/m/LICENSE").is_file()
    k3s = tmp_path / "work/waferloop/infra/k3s"
    assert "secrets-prod.yaml" in (k3s / "kustomization.yaml").read_text()
    assert "secrets-dev.yaml" not in (k3s / "kustomization.yaml").read_text()
    assert "x9!real" in (k3s / "secrets-prod.yaml").read_text()


def test_dev_secrets_are_refused_and_nothing_is_applied(tmp_path, made):
    _, _, out, root, secrets = made
    secrets.write_text(DEV)
    run = Fake()
    rep = I.install(_ctx(tmp_path, out, root, secrets, run))
    assert (
        not rep["ok"]
        and rep["error"].startswith("secrets:")
        and "still the dev value" in rep["error"]
    )
    assert rep["steps"][-1]["step"] == "secrets"
    assert not any("apply" in c for c in map(" ".join, run.calls))


def test_missing_secret_or_key_is_refused():
    assert I.secret_problems(DEV, PROD) == []
    assert any(
        "missing from the production" in p for p in I.secret_problems(DEV, "kind: ConfigMap\n")
    )
    partial = PROD.replace("APP_PASSWORD: y7!real", "OTHER: z")
    assert any("APP_PASSWORD: missing" in p for p in I.secret_problems(DEV, partial))


def test_wrong_root_stops_at_verify_before_any_command_touches_the_cluster(tmp_path, made):
    _, _, out, _, secrets = made
    run = Fake()
    rep = I.install(_ctx(tmp_path, out, "0" * 64, secrets, run))
    assert rep["error"].startswith("verify:") and "root hash" in rep["error"]
    assert run.calls == []


def test_tampered_file_stops_at_verify(tmp_path, made):
    _, _, out, root, secrets = made
    (out / "pg.tar").write_bytes(b"evil")
    run = Fake()
    rep = I.install(_ctx(tmp_path, out, root, secrets, run))
    assert "pg.tar: hash mismatch" in rep["error"] and run.calls == []


def test_a_dev_bundle_is_not_installable(tmp_path, made):
    man, src, _, _, secrets = made
    text = man.read_text().replace(REG, "null").replace("digest: 'null'", "digest: null")
    man.write_text(text)
    out = tmp_path / "dev"
    B.build(man, src, out, allow_unpinned=True)
    run = Fake()
    rep = I.install(_ctx(tmp_path, out, B.root_hash(out), secrets, run))
    assert "not a release bundle" in rep["error"] and "no pinned digest" in rep["error"]
    assert run.calls == []


def test_tool_image_with_the_wrong_id_is_refused(tmp_path, made):
    _, _, out, root, secrets = made
    rep = I.install(_ctx(tmp_path, out, root, secrets, Fake(image_id="sha256:" + "e" * 64)))
    assert rep["error"].startswith("images:") and "bundle pins" in rep["error"]


def test_preflight_missing_tool_and_dirty_target(tmp_path, made):
    _, _, out, root, secrets = made
    c = _ctx(tmp_path, out, root, secrets, Fake())
    c.which = lambda t: None if t == "kubectl" else "/x/" + t
    assert "not on PATH: kubectl" in I.install(c)["error"]
    (tmp_path / "models").mkdir()
    (tmp_path / "models/old").write_text("x")
    c = _ctx(tmp_path, out, root, secrets, Fake())
    assert "not empty" in I.install(c)["error"]


def test_not_enough_disk_stops_before_importing_images(tmp_path, made):
    _, _, out, root, secrets = made
    run = Fake()
    c = _ctx(tmp_path, out, root, secrets, run)
    c.disk_free = lambda p: 1
    assert "bytes free" in I.install(c)["error"] and run.calls == []


def test_over_budget_is_reported_not_hidden(tmp_path, made):
    _, _, out, root, secrets = made
    rep = I.install(_ctx(tmp_path, out, root, secrets, Fake()), clock=_clock(), budget_s=50)
    assert rep["ok"] and not rep["within_budget"] and rep["total_seconds"] > 50


def test_extract_refuses_path_escape(tmp_path):
    evil = tmp_path / "evil.tar"
    _tar(evil, {"../escape.txt": "x"})
    with pytest.raises(tarfile.TarError):
        I.extract(evil, tmp_path / "d")
    assert not (tmp_path / "escape.txt").exists()


def test_smoke_probe_image_is_in_the_manifest():
    refs = {
        a["ref"]
        for a in yaml.safe_load((REPO / "infra/airgap/manifest.yaml").read_text())["artifacts"]
    }
    smoke = (REPO / "infra/k3s/smoke.sh").read_text()
    assert [r for r in refs if r.startswith("curlimages/curl")][0] in smoke


def test_serving_binds_the_models_dir_and_gets_a_completion(tmp_path, made):
    _, _, out, root, secrets = made
    secrets.write_text(
        PROD + "---\nkind: Secret\nmetadata: {name: litellm-secrets, namespace: wl-workflow}\n"
        f"stringData: {{VLLM_BASE_URL: '{I.VLLM_URL}'}}\n"
    )
    calls = []

    def run(cmd, cwd=None, env=None):
        calls.append(list(cmd))
        return LOCAL + "\n" if "{{.Id}}" in cmd else "1" if "nodes" in cmd else ""

    rep = I.install(_ctx(tmp_path, out, root, secrets, run, serve=True))
    assert rep["ok"] and rep["served"], rep
    pv = yaml.safe_load((tmp_path / "work/serving/pv.yaml").read_text())
    assert pv["spec"]["hostPath"]["path"] == str((tmp_path / "models").resolve())
    assert any("exec" in c and I.PROBE in c for c in calls)


def test_serving_without_a_gpu_stops_at_preflight(tmp_path, made):
    _, _, out, root, secrets = made
    rep = I.install(_ctx(tmp_path, out, root, secrets, Fake(image_id=""), serve=True))
    assert rep["error"].startswith("preflight:") and "nvidia.com/gpu" in rep["error"]


def test_k3s_local_image_goes_to_containerd():
    assert not I._docker_image({"local": True, "target": "k3s"})
    assert I._docker_image({"local": True})


def test_serving_image_and_model_path_match_the_manifest():
    arts = yaml.safe_load((REPO / "infra/airgap/manifest.yaml").read_text())["artifacts"]
    vllm = (REPO / "models/serving/vllm.yaml").read_text()
    assert [a["ref"] for a in arts if a["ref"].startswith("vllm/")][0] in vllm
    model = next(a for a in arts if a["kind"] == "model" and "Coder" in a["ref"])
    assert f"--model=/models/{Path(model['file']).stem} " in vllm
