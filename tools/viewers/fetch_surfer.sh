#!/usr/bin/env bash
# Unpack a pinned Surfer web build for the P7 waveform viewer: tools/viewers/fetch_surfer.sh URL SHA256 [DEST]
# URL is the release zip of Surfer's web build (https:// or file://); SHA256 is its digest, which you pin in your own
# lock (the run refuses a mismatch). DEST defaults to build/surfer; point WL_SURFER_DIR at it when starting the API.
# Surfer is EUPL-1.2: it is served unmodified as a separate static app (THIRD_PARTY_NOTICES.md).
set -euo pipefail
url=${1:?usage: fetch_surfer.sh URL SHA256 [DEST]}
want=${2:?usage: fetch_surfer.sh URL SHA256 [DEST]}
dest=${3:-build/surfer}
case "$want" in *[!0-9a-f]* | "") echo "SHA256 must be 64 lowercase hex chars" >&2; exit 2 ;; esac
[ ${#want} -eq 64 ] || { echo "SHA256 must be 64 lowercase hex chars" >&2; exit 2; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --proto '=https,file' -o "$tmp/surfer.zip" "$url"
got=$(sha256sum "$tmp/surfer.zip" | cut -d' ' -f1)
[ "$got" = "$want" ] || { echo "digest mismatch: got $got, pinned $want" >&2; exit 1; }
rm -rf "$dest"
mkdir -p "$dest"
unzip -q "$tmp/surfer.zip" -d "$tmp/x"
# a zip with one top-level folder is flattened
n=$(find "$tmp/x" -mindepth 1 -maxdepth 1 | wc -l)
if [ "$n" -eq 1 ] && [ -d "$(find "$tmp/x" -mindepth 1 -maxdepth 1)" ]; then cp -a "$tmp/x"/*/. "$dest"/; else cp -a "$tmp/x"/. "$dest"/; fi
[ -f "$dest/index.html" ] || { echo "no index.html in the archive: not a Surfer web build" >&2; exit 1; }
echo "Surfer unpacked to $dest; start the API with WL_SURFER_DIR=$(cd "$dest" && pwd)"
