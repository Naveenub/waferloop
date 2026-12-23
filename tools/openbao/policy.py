"""Render the per-tenant OpenBao policy, Kubernetes-auth role and External Secrets objects for one slug.

Usage:
  python -m tools.openbao.policy <slug>                          HCL for `bao policy write wl-tenant-<slug> -`
  python -m tools.openbao.policy <slug> --manifests --ca-file F  SecretStore + ExternalSecrets for namespace wl-t-<slug>

A tenant's role can log in only from ServiceAccount `tenant-workload` in its own namespace (the one `tools.tenancy.provision`
creates), and its policy reaches only that tenant's transit key and secret paths. The tenant SecretStore is namespaced, so
the External Secrets Operator logs in with the tenant's own role: a tenant's ExternalSecret cannot name another tenant's path.
"""

import sys
from pathlib import Path

import yaml

from tools.tenancy.provision import namespace_name, validate_slug

TEMPLATE = Path(__file__).parents[2] / "infra/openbao/policies/tenant-template.hcl"
OPENBAO_URL = "https://openbao.wl-identity.svc:8200"
AUDIENCE = "openbao"
TENANT_SA = "tenant-workload"  # created by tools.tenancy.provision.service_account


def render(slug: str) -> str:
    validate_slug(slug)  # the slug lands in a path: only the tenancy-approved shape gets through
    return TEMPLATE.read_text().replace("__SLUG__", slug)


def role_name(slug: str) -> str:
    return f"wl-tenant-{validate_slug(slug)}"


def role_body(slug: str) -> dict:
    """Body for `auth/kubernetes/role/wl-tenant-<slug>`: one ServiceAccount in one namespace, short-lived tokens."""
    return {
        "bound_service_account_names": [TENANT_SA],
        "bound_service_account_namespaces": [namespace_name(slug)],
        "audience": AUDIENCE,
        "policies": [role_name(slug)],
        "token_ttl": "15m",
        "token_max_ttl": "1h",
    }


def manifests(slug: str, ca_pem: str) -> list[dict]:
    ns = namespace_name(slug)
    meta = lambda name: {"name": name, "namespace": ns}  # noqa: E731
    store = {"name": "openbao", "kind": "SecretStore"}

    def external(name: str, path: str, keys: dict[str, str]) -> dict:
        return {
            "apiVersion": "external-secrets.io/v1beta1",
            "kind": "ExternalSecret",
            "metadata": meta(name),
            "spec": {
                "refreshInterval": "1h",
                "secretStoreRef": store,
                "target": {"name": name, "creationPolicy": "Owner"},
                "data": [
                    {"secretKey": k, "remoteRef": {"key": path, "property": prop}}
                    for k, prop in keys.items()
                ],
            },
        }

    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": meta("openbao-ca"),
            "data": {"ca.crt": ca_pem},
        },
        {
            "apiVersion": "external-secrets.io/v1beta1",
            "kind": "SecretStore",
            "metadata": meta("openbao"),
            "spec": {
                "provider": {
                    "vault": {
                        "server": OPENBAO_URL,
                        "path": "secret",
                        "version": "v2",
                        "caProvider": {"type": "ConfigMap", "name": "openbao-ca", "key": "ca.crt"},
                        "auth": {
                            "kubernetes": {
                                "mountPath": "kubernetes",
                                "role": role_name(slug),
                                "serviceAccountRef": {"name": TENANT_SA, "audiences": [AUDIENCE]},
                            }
                        },
                    }
                }
            },
        },
        external(
            "tenant-s3",
            f"wl/tenants/{slug}/s3",
            {"AWS_ACCESS_KEY_ID": "access_key", "AWS_SECRET_ACCESS_KEY": "secret_key"},
        ),
        external("tenant-qdrant", f"wl/tenants/{slug}/qdrant", {"WL_QDRANT_API_KEY": "api_key"}),
    ]


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 1:
        sys.stdout.write(render(args[0]))
    elif len(args) == 3 and args[1] == "--manifests":
        sys.exit("usage: python -m tools.openbao.policy <slug> --manifests --ca-file <ca.crt>")
    elif len(args) == 4 and args[1] == "--manifests" and args[2] == "--ca-file":
        sys.stdout.write(
            yaml.safe_dump_all(manifests(args[0], Path(args[3]).read_text()), sort_keys=False)
        )
    else:
        sys.exit("usage: python -m tools.openbao.policy <slug> [--manifests --ca-file <ca.crt>]")
