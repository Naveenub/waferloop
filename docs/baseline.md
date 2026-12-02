# Baseline: PicoRV32 to GDS on SKY130 (by hand)

Status: **not yet run.** The multi-PDK image (`waferloop/tools-multipdk:p1`: SKY130, GF180MCU and
IHP SG13G2, three `ciel enable` steps) has not been built, so no metrics exist. The numbers below
are filled in automatically by `make baseline` (it rewrites the block between the markers and
refuses to invent missing metrics).

To produce it on a machine with Docker (about 4 cores, 12 GB RAM, expect minutes to an hour):

    make image-digest      # paste the sha256 into images/tools.lock.env (BASE_IMAGE_DIGEST)
    make image             # builds waferloop/tools-multipdk:p1
    make baseline          # runs sandboxed: --network=none --read-only --cap-drop=ALL
    git add docs/baseline.md docs/baseline.json images/tools.lock.env

Then tick both Tool image items in `docs/phase-0-checklist.md` (baseline run and multi-PDK rebuild).

<!-- baseline:begin -->
Not recorded yet.
<!-- baseline:end -->

## P1 suite: per-PDK clean rate

Status: **not yet run.** `make eval-p1` runs every block x PDK without an LLM, then with one
(`WL_GATEWAY_URL` set), and rewrites the block below from the two reports.

<!-- p1-baseline:begin -->
Not recorded yet.
<!-- p1-baseline:end -->
