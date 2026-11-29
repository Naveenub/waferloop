# Pinned tool image: LibreLane (OpenROAD, Yosys, Magic, KLayout, Netgen, OpenSTA) + SKY130, GF180MCU and IHP SG13G2.
# Pins live in images/tools.lock.env; build with `make image` (passes them as build args).
# Tool binaries come from LibreLane's own flake.lock closure, so every tool version is fixed by
# LIBRELANE_SHA. Verilator ships in that closure (LibreLane's linter step); SymbiYosys is NOT in this
# image yet (not needed for the P0 baseline).
ARG BASE_IMAGE=ubuntu:24.04
ARG BASE_IMAGE_DIGEST=
FROM ${BASE_IMAGE}${BASE_IMAGE_DIGEST:+@}${BASE_IMAGE_DIGEST}

ARG DEBIAN_FRONTEND=noninteractive
ARG NIX_VERSION
ARG LIBRELANE_TAG
ARG LIBRELANE_SHA
ARG YOSYS_VERSION
ARG SKY130_PDK_HASH
ARG GF180_PDK_HASH
ARG IHP_PDK_HASH
ARG NGSPICE_APT_VERSION
ARG OPENRAM_SHA
ARG SRAM_LIB_SHA
ARG SCHD_SHA

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates xz-utils sudo ngspice=${NGSPICE_APT_VERSION} xschem \
      python3 python3-numpy python3-scipy python3-sklearn make \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 10001 runner && mkdir -m 0755 /nix /opt/pdk /opt/librelane /opt/openram \
    && chown runner /nix /opt/pdk /opt/librelane /opt/openram \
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

# Realize the tool closure, bake the three PDKs, and freeze the shell environment so runtime needs no Nix writes
# (the container runs with --read-only and --network=none).
RUN . ~/.nix-profile/etc/profile.d/nix.sh \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family sky130 --pdk-root /opt/pdk ${SKY130_PDK_HASH}" \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family gf180mcu --pdk-root /opt/pdk ${GF180_PDK_HASH}" \
    && nix-shell /opt/librelane --run "ciel enable --pdk-family ihp-sg13g2 --pdk-root /opt/pdk ${IHP_PDK_HASH}" \
    && ls -d /opt/pdk/sky130A /opt/pdk/gf180mcuD /opt/pdk/ihp-sg13g2 \
    && ls /opt/pdk/sky130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib \
          /opt/pdk/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0/lib/gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib \
          /opt/pdk/ihp-sg13g2/libs.ref/sg13g2_stdcell/lib/sg13g2_stdcell_typ_1p20V_25C.lib \
       > /opt/pdk-liberty.txt \
    && nix-shell /opt/librelane --run 'export -p' \
       | grep -vE '^declare -x (PWD|OLDPWD|SHLVL|_|TMPDIR|TMP|TEMP|TEMPDIR|HOME|USER|SHELL|TERM)=' \
       > /opt/ll-env.sh \
    && nix-shell /opt/librelane --run \
       'librelane --version; yosys -V; openroad -version; magic --version; netgen -batch quit 2>&1 | head -1; klayout -v' \
       > /opt/tool-versions.txt 2>&1 \
    && cat /opt/tool-versions.txt


# Confirm the Yosys inside the closure is the one tools.lock.env says it is (fails the build otherwise).
RUN grep -Eq "^Yosys ${YOSYS_VERSION}( |$)" /opt/tool-versions.txt \
    || { echo "Yosys in the LibreLane closure is not ${YOSYS_VERSION}; fix YOSYS_VERSION in images/tools.lock.env" >&2; exit 1; }

# OpenRAM at a pinned commit plus the sky130 SRAM cells it needs (UNBUILT: verified only on the host).
RUN git clone --quiet https://github.com/VLSIDA/OpenRAM /opt/openram \
    && git -C /opt/openram checkout --quiet "${OPENRAM_SHA}" \
    && git clone --quiet https://github.com/vlsida/sky130_fd_bd_sram /opt/pdk/sky130_fd_bd_sram \
    && git -C /opt/pdk/sky130_fd_bd_sram checkout --quiet "${SRAM_LIB_SHA}" \
    && D=/opt/pdk/skywater-pdk/libraries/sky130_fd_sc_hd/latest/cells/dlxtn && mkdir -p "$D" \
    && for f in sky130_fd_sc_hd__dlxtn_1.gds sky130_fd_sc_hd__dlxtn_1.spice; do \
         curl -fsSL -o "$D/$f" \
         "https://raw.githubusercontent.com/google/skywater-pdk-libs-sky130_fd_sc_hd/${SCHD_SHA}/cells/dlxtn/$f"; \
       done \
    && PDK_ROOT=/opt/pdk OPENRAM_HOME=/opt/openram/compiler OPENRAM_TECH=/opt/openram/technology \
       make -C /opt/openram sky130-install >/dev/null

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
