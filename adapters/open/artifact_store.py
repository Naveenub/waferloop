"""S3 copy of stage artifacts.

Tools keep reading and writing `file://` paths in the work dir; this uploads a copy and returns the `s3://` URI that the
database records. Credentials come from the standard AWS environment variables.

  WL_ARTIFACT_BUCKET  bucket name; `{tenant}` is replaced by the tenant name (e.g. `wl-{tenant}-artifacts`).
                      Unset: nothing is uploaded and the database keeps the `file://` URI.
  WL_S3_ENDPOINT      S3-compatible endpoint (SeaweedFS, Ceph). Unset: AWS default.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


class S3ArtifactStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self.client, self.bucket = client, bucket

    def put(self, path: Path, key: str) -> str:
        self.client.upload_file(str(path), self.bucket, key)
        return f"s3://{self.bucket}/{key}"


def store_from_env(tenant: str, env: Mapping[str, str] | None = None) -> S3ArtifactStore | None:
    env = os.environ if env is None else env
    bucket = env.get("WL_ARTIFACT_BUCKET", "").strip()
    if not bucket:
        return None
    import boto3

    client = boto3.client("s3", endpoint_url=env.get("WL_S3_ENDPOINT") or None)
    return S3ArtifactStore(client, bucket.replace("{tenant}", tenant))


def local_artifact(uri: str, root: Path) -> Path | None:
    """The regular file behind a `file://` URI, only if it lies under `root` with no symlink on the way."""
    parts = urlsplit(uri)
    if parts.scheme != "file":
        return None
    p = Path(unquote(parts.path))
    if not p.is_file() or p.resolve() != p or not p.is_relative_to(root.resolve()):
        return None
    return p


def sha256_and_size(path: Path) -> tuple[str, int]:
    h, size = hashlib.sha256(), 0
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size
