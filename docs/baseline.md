# Baseline: PicoRV32 to GDS on SKY130 (by hand)

Status: **not yet run.** The multi-PDK image (`waferloop/tools-multipdk:p1`: SKY130, GF180MCU and
IHP SG13G2, three `ciel enable` steps) has not been built, so no metrics exist. The numbers below
are filled in automatically by `make baseline` (it rewrites the block between the markers and
refuses to invent missing metrics).

To produce it on a machine with Docker (about 4 cores, 12 GB RAM, expect minutes to an hour):

    apt-get install docker.io docker-cli && systemctl enable --now docker   # Debian/Kali, as root; skip if `docker info` works
    make image-digest      # BASE_IMAGE_DIGEST is already pinned in images/tools.lock.env; this must print the same sha256
    make image             # builds waferloop/tools-multipdk:p1
    make baseline          # runs sandboxed: --network=none --read-only --cap-drop=ALL
    git add docs/baseline.md docs/baseline.json images/tools.lock.env

Then tick both Tool image items in `docs/phase-0-checklist.md` (baseline run and multi-PDK rebuild).

<!-- baseline:begin -->
Not recorded yet.
<!-- baseline:end -->

## P1 suite: per-PDK clean rate

`make eval-p1` (builds the image if needed; `WL_GATEWAY_URL` is only needed for the LLM pass, without it that column reads "not run") runs every block x PDK without an LLM, then with one, and rewrites the block below from the two reports. A gate miss (exit 1) still records; any other harness failure stops the target. The recorder refuses a report whose `llm` flag does not match its arm, or an old report without the flag. The block reads "Not recorded yet." until a run on the built image has written it.

<!-- p1-baseline:begin -->
Exit criterion (>=70% clean on 20 blocks, every PDK): unmeasured. Not recorded yet.
<!-- p1-baseline:end -->
