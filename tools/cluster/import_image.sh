#!/usr/bin/env bash
# Load a local image into every k3d server and agent node, then check that each node has it.
# `k3d image import` can log "failed to import" and still exit 0, so its exit status is not enough.
# direct mode streams the image into the nodes, with no tarball in a shared volume.
#   tools/cluster/import_image.sh waferloop/api:0.0.1 [cluster]
set -euo pipefail
image=${1:?usage: import_image.sh IMAGE [CLUSTER]}
cluster=${2:-waferloop-dev}

k3d image import "$image" -c "$cluster" --mode direct

nodes=$(docker ps --filter "label=k3d.cluster=$cluster" --format '{{.Names}} {{.Label "k3d.role"}}' |
  awk '$2 == "server" || $2 == "agent" { print $1 }')
[ -n "$nodes" ] || { echo "import_image: no running nodes in cluster $cluster" >&2; exit 1; }

missing=0
for node in $nodes; do
  if docker exec "$node" crictl inspecti "docker.io/$image" >/dev/null 2>&1; then
    echo "import_image: $node has $image"
  else
    echo "import_image: $node does NOT have $image" >&2
    missing=1
  fi
done
exit "$missing"
