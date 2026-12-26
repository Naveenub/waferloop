import os

from adapters.open.artifact_store import local_artifact, store_from_env


def test_no_bucket_means_no_upload():
    assert store_from_env("acme", {}) is None


def test_only_regular_files_inside_the_work_dir(tmp_path):
    root = tmp_path.resolve() / "work"
    root.mkdir()
    (root / "a.gds").write_bytes(b"x")
    (tmp_path / "secret").write_bytes(b"s")
    os.symlink(tmp_path / "secret", root / "link")
    assert local_artifact((root / "a.gds").as_uri(), root) == root / "a.gds"
    for uri in ((tmp_path / "secret").as_uri(), (root / "link").as_uri(), "s3://b/k"):
        assert local_artifact(uri, root) is None
