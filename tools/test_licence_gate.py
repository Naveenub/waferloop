import shutil
from pathlib import Path

import pytest

from tools.licence_gate import ALLOWED_IMPORT, AUTHOR, check

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "docs/legal").mkdir(parents=True)
    (tmp_path / "images").mkdir()
    (tmp_path / ALLOWED_IMPORT).parent.mkdir(parents=True)
    (tmp_path / ALLOWED_IMPORT).write_text("import secsgem.gem\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="x"\ndependencies=["pydantic"]\n'
        '[project.optional-dependencies]\nsecs=["secsgem>=0.3"]\n'
    )
    (tmp_path / "THIRD_PARTY_NOTICES.md").write_text("secsgem LGPL-2.1\n")
    shutil.copy(REPO / "docs/legal/secsgem-lgpl.md", tmp_path / "docs/legal/secsgem-lgpl.md")
    (tmp_path / "images/Dockerfile").write_text("RUN pip install pydantic\n")
    return tmp_path


def test_this_repository_passes_and_warns_about_counsel():
    errors, warnings = check(REPO)
    assert not errors, errors
    assert any("PENDING" in w for w in warnings)


def test_release_mode_fails_until_counsel_signs(tree):
    assert check(tree, require_signoff=True)[0]
    legal = tree / "docs/legal/secsgem-lgpl.md"
    legal.write_text(
        legal.read_text().replace(
            "Counsel sign-off: PENDING", "Counsel sign-off: APPROVED by A. Counsel on 2026-12-01"
        )
    )
    assert check(tree, require_signoff=True) == ([], [])


@pytest.mark.parametrize(
    "mutate, expect",
    [
        (lambda t: (t / "secsgem").mkdir(), "vendored"),
        (lambda t: (t / "x.py").write_text("import secsgem\n"), "outside"),
        (lambda t: (t / "x.py").write_text(f"# (c) {AUTHOR}\n"), "copied"),
        (lambda t: (t / "images/Dockerfile").write_text("RUN pip install secsgem\n"), "bundle"),
        (lambda t: (t / "images/Dockerfile").write_text('RUN pip install ".[all]"\n'), "bundle"),
        (lambda t: (t / "THIRD_PARTY_NOTICES.md").write_text("nothing\n"), "NOTICES"),
        (lambda t: (t / "docs/legal/secsgem-lgpl.md").unlink(), "missing"),
        (
            lambda t: (t / "pyproject.toml").write_text(
                '[project]\nname="x"\ndependencies=["secsgem"]\n'
            ),
            "core dependency",
        ),
    ],
)
def test_violations_are_caught(tree, mutate, expect):
    mutate(tree)
    errors, _ = check(tree)
    assert any(expect in e for e in errors), errors
