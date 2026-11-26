# Pinned tool image: open_pdks (SKY130) + LibreLane + Verilator + SymbiYosys + Magic + KLayout + Netgen.
# TODO(P0 item 3): pin exact versions/digests, then record the PicoRV32 baseline in docs/baseline.md.
FROM ubuntu:24.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip git curl ca-certificates build-essential \
      verilator yosys iverilog magic netgen klayout \
    && rm -rf /var/lib/apt/lists/*
# LibreLane and open_pdks are installed via Nix or pip per upstream docs; pin here.
RUN useradd -m -u 10001 runner
USER runner
WORKDIR /work
# Sandbox policy: run with --read-only --network=none --cap-drop=ALL and cpu/mem/time limits.
