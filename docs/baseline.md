# Baseline: PicoRV32 to GDS on SKY130 (by hand)

Status: **not yet run.** The image and runner are in place; the numbers below are filled in
automatically by `make baseline` (it rewrites the block between the markers and refuses to invent
missing metrics).

To produce it on a machine with Docker (about 4 cores, 12 GB RAM, expect minutes to an hour):

    make image-digest      # paste the sha256 into images/tools.lock.env (BASE_IMAGE_DIGEST)
    make image
    make baseline          # runs sandboxed: --network=none --read-only --cap-drop=ALL
    git add docs/baseline.md docs/baseline.json

Then tick the P0 item in `docs/phase-0-checklist.md`.

<!-- baseline:begin -->
Not recorded yet.
<!-- baseline:end -->

## P1 suite: per-PDK clean rate

Status: **not yet run.** `make eval-p1` runs every block x PDK without an LLM, then with one
(`WL_GATEWAY_URL` set), and rewrites the block below from the two reports.

<!-- p1-baseline:begin -->
Not recorded yet.
<!-- p1-baseline:end -->
