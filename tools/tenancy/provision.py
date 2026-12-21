"""Render per-tenant isolation for a multi-tenant deployment (P5).

For one tenant this emits, as plain Kubernetes/SeaweedFS/Qdrant config:

* a namespace ``wl-t-<slug>`` labelled for Pod Security ``restricted``;
* default-deny ingress and egress ``NetworkPolicy`` plus the narrow allows the tenant needs (DNS, the shared data plane in 
  ``wl-data``, same-namespace traffic);
* a ``ResourceQuota`` and ``LimitRange`` (this is the per-tenant disk and compute quota);
* a ServiceAccount with no token automount;
* one bucket per purpose (``wl-<slug>-artifacts``, ``-logs``) and an S3 identity that can reach only those buckets 
  (SeaweedFS ``actions`` are ``Action:bucket``-scoped);
* one Qdrant collection prefix, matching ``sop_qdrant.py`` (``<prefix>_<tenant>``), and a per-tenant Qdrant API key;
* references (not values) to the tenant's own encryption key in OpenBao.

Secrets are generated here with ``secrets.token_urlsafe`` and returned in ``TenantSecrets``; they are never written into the
manifests. The caller stores them in OpenBao and the External Secrets/CSI layer materialises them in the tenant namespace. 
Nothing here talks to a cluster.

Honest limits: the output is validated offline (kubeconform, unit tests). It has not been applied to a real cluster, the CNI
must enforce NetworkPolicy (k3s' bundled kube-router does; flannel-only setups do not), SeaweedFS bucket-scoped actions and 
Qdrant per-collection keys have not been exercised against live servers, and the Qdrant API key is a single key for the 
whole instance unless each tenant gets its own Qdrant (see ``qdrant_isolation``).
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field

import yaml

SLUG = re.compile(r"^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$")
# sop_qdrant.py accepts [A-Za-z0-9_-]{1,64}; the tenant id used there is the slug.
QDRANT_PREFIX = "sop"
DATA_NS = "wl-data"
BUCKET_PURPOSES = ("artifacts", "logs")
# Tenant ids that would collide with the platform's own namespaces/buckets.
RESERVED = frozenset({"data", "workflow", "obs", "system", "default", "admin", "platform"})


def validate_slug(slug: str) -> str:
    """Return `slug` or raise ValueError. DNS-1123 label, <=30 chars, not reserved."""
    if not SLUG.match(slug):
        raise ValueError("tenant slug must be lowercase [a-z0-9-], 1-30 chars, start/end alnum")
    if "--" in slug:
        raise ValueError("tenant slug must not contain '--'")
    if slug in RESERVED:
        raise ValueError(f"tenant slug {slug!r} is reserved")
    return slug


def namespace_name(slug: str) -> str:
    return f"wl-t-{validate_slug(slug)}"


def bucket_names(slug: str) -> list[str]:
    validate_slug(slug)
    return [f"wl-{slug}-{p}" for p in BUCKET_PURPOSES]


def qdrant_collection(slug: str, prefix: str = QDRANT_PREFIX) -> str:
    """Same name `SopQdrantRetriever` builds: `<prefix>_<tenant>`."""
    validate_slug(slug)
    return f"{prefix}_{slug.replace('-', '_')}"


@dataclass(frozen=True)
class Quota:
    cpu: str = "8"
    memory: str = "32Gi"
    pods: str = "50"
    storage: str = "50Gi"  # sum of PVC requests: the per-tenant disk quota
    ephemeral_storage: str = "100Gi"  # sandbox /tmp and /work emptyDirs
    pvcs: str = "10"


@dataclass
class TenantSecrets:
    s3_access_key: str
    s3_secret_key: str
    qdrant_api_key: str

    def __repr__(self) -> str:  # never print secrets into logs
        return "TenantSecrets(<redacted>)"


@dataclass
class TenantBundle:
    slug: str
    namespace: str
    manifests: list[dict]
    buckets: list[str]
    s3_identity: dict = field(repr=False)  # holds the S3 secret key
    qdrant_collection: str
    key_refs: dict[str, str]
    secrets: TenantSecrets = field(repr=False)

    def manifests_yaml(self) -> str:
        return yaml.safe_dump_all(self.manifests, sort_keys=False)


def new_secrets(slug: str) -> TenantSecrets:
    validate_slug(slug)
    return TenantSecrets(
        s3_access_key=f"wl{slug.replace('-', '')}{secrets.token_hex(6)}"[:32],
        s3_secret_key=secrets.token_urlsafe(32),
        qdrant_api_key=secrets.token_urlsafe(32),
    )


def _labels(slug: str) -> dict[str, str]:
    return {"app.kubernetes.io/part-of": "waferloop", "waferloop.io/tenant": slug}


def namespace(slug: str) -> dict:
    ns = namespace_name(slug)
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": ns,
            "labels": {
                **_labels(slug),
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": "latest",
                "pod-security.kubernetes.io/audit": "restricted",
                "pod-security.kubernetes.io/warn": "restricted",
            },
        },
    }


def network_policies(slug: str) -> list[dict]:
    ns = namespace_name(slug)

    def pol(name: str, spec: dict) -> dict:
        return {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": ns, "labels": _labels(slug)},
            "spec": spec,
        }

    dns = {
        "to": [
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                },
                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
            }
        ],
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
    }
    same_ns = [{"podSelector": {}}]
    data_plane = {
        "to": [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": DATA_NS}},
                "podSelector": {
                    "matchExpressions": [
                        {
                            "key": "app",
                            "operator": "In",
                            "values": ["postgres", "seaweedfs", "qdrant"],
                        }
                    ]
                },
            }
        ],
        # postgres, s3, qdrant http/grpc. Nothing else in wl-data is reachable.
        "ports": [{"protocol": "TCP", "port": p} for p in (5432, 8333, 6333, 6334)],
    }
    return [
        # Selects every pod, lists both types, has no rules: drops everything.
        pol("default-deny-all", {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}),
        pol(
            "allow-same-namespace",
            {
                "podSelector": {},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [{"from": same_ns}],
                "egress": [{"to": same_ns}],
            },
        ),
        pol(
            "allow-dns-and-data-plane",
            {"podSelector": {}, "policyTypes": ["Egress"], "egress": [dns, data_plane]},
        ),
        # The gateway/API tier lives in wl-workflow; only it may call into a tenant namespace.
        pol(
            "allow-ingress-from-platform",
            {
                "podSelector": {},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": "wl-workflow"}
                                }
                            }
                        ]
                    }
                ],
            },
        ),
    ]


def quota_objects(slug: str, q: Quota | None = None) -> list[dict]:
    q = q or Quota()
    ns = namespace_name(slug)
    meta = {"namespace": ns, "labels": _labels(slug)}
    return [
        {
            "apiVersion": "v1",
            "kind": "ResourceQuota",
            "metadata": {"name": "tenant-quota", **meta},
            "spec": {
                "hard": {
                    "requests.cpu": q.cpu,
                    "limits.cpu": q.cpu,
                    "requests.memory": q.memory,
                    "limits.memory": q.memory,
                    "pods": q.pods,
                    "requests.storage": q.storage,
                    "persistentvolumeclaims": q.pvcs,
                    "requests.ephemeral-storage": q.ephemeral_storage,
                    "limits.ephemeral-storage": q.ephemeral_storage,
                }
            },
        },
        {
            # Without defaults a pod with no limits is rejected by the quota above; with them, sandbox Jobs that forget a 
            # limit still land inside it.
            "apiVersion": "v1",
            "kind": "LimitRange",
            "metadata": {"name": "tenant-defaults", **meta},
            "spec": {
                "limits": [
                    {
                        "type": "Container",
                        "default": {"cpu": "1", "memory": "1Gi", "ephemeral-storage": "2Gi"},
                        "defaultRequest": {
                            "cpu": "100m",
                            "memory": "128Mi",
                            "ephemeral-storage": "256Mi",
                        },
                    }
                ]
            },
        },
    ]


def service_account(slug: str) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {
            "name": "tenant-workload",
            "namespace": namespace_name(slug),
            "labels": _labels(slug),
        },
        "automountServiceAccountToken": False,
    }


def s3_identity(slug: str, sec: TenantSecrets) -> dict:
    """One SeaweedFS S3 identity limited to this tenant's buckets.

    SeaweedFS grants per-bucket actions as `Action:bucket`. No bare `Admin`, no `List` without a bucket (a bare List would 
    let the identity enumerate other tenants' bucket names).
    """
    actions = [f"{a}:{b}" for b in bucket_names(slug) for a in ("Read", "Write", "List", "Tagging")]
    return {
        "name": f"tenant-{slug}",
        "credentials": [{"accessKey": sec.s3_access_key, "secretKey": sec.s3_secret_key}],
        "actions": actions,
    }


def key_refs(slug: str) -> dict[str, str]:
    """Paths of this tenant's key material in OpenBao. Values are never rendered here."""
    validate_slug(slug)
    return {
        "transit_key": f"transit/keys/wl-tenant-{slug}",  # per-tenant data-encryption key
        "s3_credentials": f"secret/data/wl/tenants/{slug}/s3",
        "qdrant_api_key": f"secret/data/wl/tenants/{slug}/qdrant",
        "bucket_sse": f"wl-tenant-{slug}",  # SSE-KMS key id to set on the tenant's buckets
    }


def qdrant_isolation(slug: str) -> dict:
    """What the data plane must enforce for this tenant's collection.

    Qdrant (1.12) has one instance-wide API key and JWT access tokens with per-collection `access` claims. Use the JWT 
    form: a token whose claim lists only this tenant's collection. The instance must run with `service.api_key` and 
    `service.jwt_rbac: true`; the platform signs the token with the instance key. This function only states the claim; it 
    does not sign anything.
    """
    return {
        "collection": qdrant_collection(slug),
        "jwt_claim": {
            "access": [{"collection": qdrant_collection(slug), "access": "rw"}],
        },
        "requires": {"service.api_key": "set", "service.jwt_rbac": True},
    }


def render_tenant(
    slug: str, quota: Quota | None = None, sec: TenantSecrets | None = None
) -> TenantBundle:
    validate_slug(slug)
    sec = sec or new_secrets(slug)
    manifests = [
        namespace(slug),
        *network_policies(slug),
        *quota_objects(slug, quota),
        service_account(slug),
    ]
    return TenantBundle(
        slug=slug,
        namespace=namespace_name(slug),
        manifests=manifests,
        buckets=bucket_names(slug),
        s3_identity=s3_identity(slug, sec),
        qdrant_collection=qdrant_collection(slug),
        key_refs=key_refs(slug),
        secrets=sec,
    )


def merge_s3_config(existing: str, identity: dict) -> str:
    """Add or replace one tenant identity in a SeaweedFS `s3.json`, keeping all others."""
    cfg = json.loads(existing) if existing.strip() else {"identities": []}
    ids = [i for i in cfg.get("identities", []) if i.get("name") != identity["name"]]
    ids.append(identity)
    cfg["identities"] = ids
    return json.dumps(cfg, indent=2, sort_keys=True)


def keep_identities(current: str, saved: str) -> str:
    """`current` plus each identity in `saved` that `current` lacks (a name in `current` wins).

    `kubectl apply -k infra/k3s` resets `s3-credentials` to the base identity; this puts back the tenant identities 
    `tenant-apply` merged, so a re-apply cannot silently drop a tenant's access.
    """
    cfg = json.loads(current) if current.strip() else {"identities": []}
    have = {i.get("name") for i in cfg.get("identities", [])}
    old = json.loads(saved).get("identities", []) if saved.strip() else []
    cfg["identities"] = cfg.get("identities", []) + [i for i in old if i.get("name") not in have]
    return json.dumps(cfg, indent=2, sort_keys=True)


def make_buckets_script(bucket_list: list[str], endpoint: str = "http://seaweedfs-s3:8333") -> str:
    lines = ["set -e"]
    for b in bucket_list:
        lines.append(
            f'aws --endpoint-url {endpoint} s3api head-bucket --bucket "{b}" 2>/dev/null '
            f'|| aws --endpoint-url {endpoint} s3 mb "s3://{b}"'
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Render per-tenant namespace, policy, buckets, keys.")
    ap.add_argument("slug")
    ap.add_argument("--out", type=Path, required=True, help="directory to write manifests into")
    a = ap.parse_args(argv)
    b = render_tenant(a.slug)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "tenant.yaml").write_text(b.manifests_yaml())
    (a.out / "buckets.sh").write_text(make_buckets_script(b.buckets))
    (a.out / "refs.json").write_text(
        json.dumps({"keys": b.key_refs, "qdrant": qdrant_isolation(a.slug)}, indent=2)
    )
    # Secrets go to stdout once, for the operator to put into OpenBao. Never to a file here.
    print(json.dumps({"s3_identity": b.s3_identity, "qdrant_api_key": b.secrets.qdrant_api_key}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
