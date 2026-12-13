"""Render the per-tenant OpenBao policy (infra/openbao/policies/tenant-template.hcl) for one slug.

Usage: python -m tools.openbao.policy <slug>  (prints HCL for `bao policy write wl-tenant-<slug> -`)
"""

import sys
from pathlib import Path

from tools.tenancy.provision import validate_slug

TEMPLATE = Path(__file__).parents[2] / "infra/openbao/policies/tenant-template.hcl"


def render(slug: str) -> str:
    validate_slug(slug)  # the slug lands in a path: only the tenancy-approved shape gets through
    return TEMPLATE.read_text().replace("__SLUG__", slug)


if __name__ == "__main__":
    sys.stdout.write(render(sys.argv[1]))
