# Pinned tool image: LibreLane (OpenROAD, Yosys, Magic, KLayout, Netgen, OpenSTA) + open_pdks for SKY130, GF180MCU and IHP SG13G2
# (file keeps its P0 name; `make image` builds the multi-PDK image).
# Pins live in images/tools.lock.env; build with `make image` (passes them as build args).
# Tool binaries come from LibreLane's own flake.lock closure, so every tool version is fixed by
# LIBRELANE_SHA. Verilator ships in that closure (LibreLane's linter step); SymbiYosys is NOT in this
# image yet (not needed before P2). After a build, compare /opt/pdk-liberty.txt with
# the liberty paths in adapters/open/pdk.py; they must match exactly.
ARG BASE_IMAGE=ubuntu:24.04
ARG BASE_IMAGE_DIGEST=
FROM ${BASE_IMAGE}${BASE_IMAGE_DIGEST:+@}${BASE_IMAGE_DIGEST}

ARG DEBIAN_FRONTEND=noninteractive
ARG NIX_VERSION
ARG LIBRELANE_TAG
ARG LIBRELANE_SHA
ARG SKY130_PDK_HASH
ARG GF180_PDK_HASH
ARG IHP_PDK_HASH

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates xz-utils sudo \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 10001 runner && mkdir -m 0755 /nix /opt/pdk /opt/librelane \
    && chown runner /nix /opt/pdk /opt/librelane \
    && chmod 0755 /home/runner
USER runner
WORKDIR /home/runner
ENV USER=runner

# Single-user Nix, pinned. Binary cache avoids compiling OpenROAD from source (hours).
# Check substituter/key against the LibreLane install docs for the pinned tag before first build.
RUN curl -fsSL https://releases.nixos.org/nix/nix-${NIX_VERSION}/install | sh -s -- --no-daemon \
    && mkdir -p ~/.config/nix \
    && printf '%s\n' \
      'experimental-features = nix-command flakes' \
      'extra-substituters = https://nix-cache.fossi-foundation.org' \
      'extra-trusted-public-keys = nix-cache.fossi-foundation.org:3+K59iFwXqKsL7BNu6Guy0v+uTlwsxYQxjspXzqLYQs=' \
      > ~/.config/nix/nix.conf

# Fetch LibreLane at the tag and refuse to continue if the commit is not the pinned one.
RUN git clone --quiet --branch "${LIBRELANE_TAG}" https://github.com/librelane/librelane /opt/librelane \
    && test "$(git -C /opt/librelane rev-parse HEAD)" = "${LIBRELANE_SHA}" \
    && rm -rf /opt/librelane/.git

# Realize the tool closure, bake PDK, and freeze the shell environment so runtime needs no Nix writes
# (the container runs with --read-only and --network=none).
RUN . ~/.nix-profile/etc/profile.d/nix.sh \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family sky130 --pdk-root /opt/pdk ${SKY130_PDK_HASH}" \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family gf180mcu --pdk-root /opt/pdk ${GF180_PDK_HASH}" \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family ihp-sg13g2 --pdk-root /opt/pdk ${IHP_PDK_HASH}" \
    && find /opt/pdk -name 'sky130_fd_sc_hd__tt_025C_1v80.lib' -o -name 'gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib' \
       -o -name 'sg13g2_stdcell_typ_1p20V_25C.lib' | sort > /opt/pdk-liberty.txt \
    && cat /opt/pdk-liberty.txt \
    && nix-shell /opt/librelane --run 'export -p' \
       | grep -vE '^declare -x (PWD|OLDPWD|SHLVL|_|TMPDIR|TMP|TEMP|TEMPDIR|HOME|USER|SHELL|TERM)=' \
       > /opt/ll-env.sh \
    && nix-shell /opt/librelane --run \
       'librelane --version; yosys -V; openroad -version; magic --version; netgen -batch quit 2>&1 | head -1; klayout -v' \
       > /opt/tool-versions.txt 2>&1 \
    && cat /opt/tool-versions.txt

ENV PDK_ROOT=/opt/pdk PDK=sky130A
# `ll <cmd...>` runs a command inside the frozen LibreLane environment.
USER root
RUN printf '#!/bin/bash\nset -e\nsource /opt/ll-env.sh\nexec "$@"\n' > /usr/local/bin/ll && chmod 0755 /usr/local/bin/ll
USER runner
WORKDIR /work
# Sandbox policy: see docs/sandbox-policy.md (enforced in adapters/open/runner.py). The image must
# never be run outside it: --read-only --network=none --cap-drop=ALL no-new-privileges, non-root,
# tmpfs /tmp, cpu/mem/pids/time limits.
ENTRYPOINT ["/usr/local/bin/ll"]
