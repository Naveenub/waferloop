#!/usr/bin/env bash
# Install the pinned k3d and kubectl used by `make cluster-up` (Linux amd64/arm64).
#   tools/cluster/install_tools.sh            # into /usr/local/bin (root)
#   BIN=~/.local/bin tools/cluster/install_tools.sh
set -euo pipefail
K3D=v5.7.4       # same as .github/workflows/ci.yml
KUBECTL=v1.30.5  # same as infra/k3s/k3d-config.yaml
BIN=${BIN:-/usr/local/bin}
die() { echo "install_tools: $*" >&2; exit 1; }
[ "$(uname -s)" = Linux ] || die "Linux only"
case "$(uname -m)" in
  x86_64) arch=amd64 k3d_sha=1ac1da365236736a8df8c32107b54aca208384ab1d9a06771443c85ad698a5eb ;;
  aarch64 | arm64) arch=arm64 k3d_sha=bc580e0ca907156acd495d42975ed1687ab3a9ac0392af3919afc62a8a8b6670 ;;
  *) die "unsupported CPU $(uname -m)" ;;
esac
[ -d "$BIN" ] || mkdir -p "$BIN"
[ -w "$BIN" ] || die "cannot write $BIN: run as root or set BIN="
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/k3d" "https://github.com/k3d-io/k3d/releases/download/$K3D/k3d-linux-$arch"
echo "$k3d_sha  $tmp/k3d" | sha256sum -c - >/dev/null || die "k3d checksum mismatch"
install -m 0755 "$tmp/k3d" "$BIN/k3d"
if ! command -v kubectl >/dev/null; then
  url="https://dl.k8s.io/release/$KUBECTL/bin/linux/$arch/kubectl"
  curl -fsSL -o "$tmp/kubectl" "$url"
  echo "$(curl -fsSL "$url.sha256")  $tmp/kubectl" | sha256sum -c - >/dev/null || die "kubectl checksum mismatch"
  install -m 0755 "$tmp/kubectl" "$BIN/kubectl"
fi
"$BIN/k3d" version
kubectl version --client
