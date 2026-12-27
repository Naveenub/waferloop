# Pinned tool image: LibreLane (OpenROAD, Yosys, Magic, KLayout, Netgen, OpenSTA) + SKY130, GF180MCU and IHP SG13G2.
# Pins live in images/tools.lock.env; build with `make image` (passes them as build args).
# Tool binaries come from LibreLane's own flake.lock closure, so every tool version is fixed by
# LIBRELANE_SHA. Verilator ships in that closure (LibreLane's linter step). SymbiYosys, its solvers and the
# C++ toolchain Verilator --binary needs come from nixpkgs at NIXPKGS_FORMAL_REV (see the P2 layer below).
ARG BASE_IMAGE=ubuntu:24.04
ARG BASE_IMAGE_DIGEST=
FROM ${BASE_IMAGE}${BASE_IMAGE_DIGEST:+@}${BASE_IMAGE_DIGEST}

ARG DEBIAN_FRONTEND=noninteractive
ARG NIX_VERSION
ARG LIBRELANE_TAG
ARG LIBRELANE_SHA
ARG YOSYS_VERSION
ARG MAGIC_VERSION
ARG NETGEN_VERSION
ARG SKY130_PDK_HASH
ARG GF180_PDK_HASH
ARG IHP_PDK_HASH
ARG NGSPICE_APT_VERSION
ARG OPENRAM_SHA
ARG SRAM_LIB_SHA
ARG SCHD_SHA
ARG NIXPKGS_FORMAL_REV

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates xz-utils sudo ngspice=${NGSPICE_APT_VERSION} xschem \
      python3 python3-numpy python3-scipy python3-sklearn make \
    && rm -rf /var/lib/apt/lists/*

# /opt itself stays root-owned, so the build-time records below are pre-created and handed to runner; without this the
# `> /opt/pdk-liberty.txt`, `> /opt/ll-env.sh` etc. redirections fail with "Permission denied" as the non-root build user.
RUN useradd -m -u 10001 runner && mkdir -m 0755 /nix /opt/pdk /opt/librelane /opt/openram \
    && touch /opt/pdk-liberty.txt /opt/ll-env.sh /opt/tool-versions.txt /opt/formal-paths.txt \
    && chown runner /nix /opt/pdk /opt/librelane /opt/openram \
         /opt/pdk-liberty.txt /opt/ll-env.sh /opt/tool-versions.txt /opt/formal-paths.txt \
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

# Realize the tool closure in its own layer, so a failed PDK download does not redo it.
RUN . ~/.nix-profile/etc/profile.d/nix.sh && nix-shell /opt/librelane --run true

# Bake the three PDKs, one layer each (a PDK that downloaded stays cached), with retries on network errors.
COPY --chown=runner:runner images/ciel-enable.sh /opt/ciel-enable.sh
RUN . ~/.nix-profile/etc/profile.d/nix.sh && sh /opt/ciel-enable.sh sky130 "${SKY130_PDK_HASH}"
RUN . ~/.nix-profile/etc/profile.d/nix.sh && sh /opt/ciel-enable.sh gf180mcu "${GF180_PDK_HASH}"
RUN . ~/.nix-profile/etc/profile.d/nix.sh && sh /opt/ciel-enable.sh ihp-sg13g2 "${IHP_PDK_HASH}"

# Check the liberty files and freeze the shell environment so runtime needs no Nix writes
# (the container runs with --read-only and --network=none).
RUN . ~/.nix-profile/etc/profile.d/nix.sh \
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

# `/opt/pdk-liberty.txt` (written above by `ls` of the three paths) must equal the liberty paths in adapters/open/pdk.py.
# Separate cheap layer: editing pdk.py must not rebuild the Nix closure.
COPY --chown=runner:runner adapters/__init__.py /opt/wl-check/adapters/__init__.py
COPY --chown=runner:runner adapters/open/__init__.py adapters/open/pdk.py adapters/open/pdk_excluded_cells.py /opt/wl-check/adapters/open/
COPY --chown=runner:runner images/check_pdk_liberty.py /opt/wl-check/check_pdk_liberty.py
RUN cd /opt/wl-check && python3 check_pdk_liberty.py /opt/pdk-liberty.txt

# The PDK magicrc files read $PDK_ROOT and otherwise fall back to the path on the machine that built the PDK
# (~/.ciel/ciel/...), which does not exist here. Set it before the first Magic run below.
ENV PDK_ROOT=/opt/pdk PDK=sky130A

# Magic: the version must be the pinned one from the closure (never apt's 8.3.105, which segfaults on the sky130A
# tech), and it must actually load sky130A, generate a device, write GDS and extract. A segfault fails the build.
COPY --chown=runner:runner images/magic-smoke.tcl /opt/magic-smoke.tcl
RUN test -n "${MAGIC_VERSION}" \
      || { echo "MAGIC_VERSION is empty: set it in images/tools.lock.env" >&2; exit 1; }; \
    ! test -e /usr/bin/magic \
      || { echo "apt's magic is installed at /usr/bin/magic; the image must use the LibreLane closure's Magic" >&2; exit 1; }; \
    grep -Eq "(^|[^0-9.])${MAGIC_VERSION}([^0-9.]|$)" /opt/tool-versions.txt \
      || { echo "Magic in the LibreLane closure is not ${MAGIC_VERSION}; fix MAGIC_VERSION in images/tools.lock.env" >&2; exit 1; }; \
    bash -c 'set -e; . /opt/ll-env.sh; \
      case "$(command -v magic)" in /nix/store/*) ;; *) echo "magic resolves to $(command -v magic), not the Nix closure" >&2; exit 1;; esac; \
      d="$(mktemp -d)"; cd "$d"; \
      magic -dnull -noconsole -rcfile /opt/pdk/sky130A/libs.tech/magic/sky130A.magicrc /opt/magic-smoke.tcl > smoke.log 2>&1 \
        || { rc=$?; cat smoke.log >&2; echo "Magic failed on the sky130A tech (exit $rc; 139 = segfault)" >&2; exit 1; }; \
      grep -q MAGIC_SMOKE_OK smoke.log || { cat smoke.log >&2; echo "Magic smoke did not finish" >&2; exit 1; }; \
      test -s smoke.gds && test -s smoke.spice'

# P4 analog signoff prerequisites. (1) Netgen must be the pinned one (Debian's 1.5.133 aborts on real layouts) and
# must run an LVS with the baked sky130A setup on a Magic-extracted netlist (same steps as `AnalogBackend.lvs`).
# (2) The files `adapters/open/analog.py` points at must exist. (3) Record which PDK revision `/opt/pdk/sky130A`
# really is: `analog_flow.signoff` refuses to call the exit criterion met unless it is SKY130_PDK_HASH.
COPY --chown=runner:runner images/magic-smoke.tcl /opt/magic-smoke.tcl
RUN test -n "${NETGEN_VERSION}" \
      || { echo "NETGEN_VERSION is empty: set it in images/tools.lock.env" >&2; exit 1; }; \
    grep -Eq "^Netgen ${NETGEN_VERSION}( |$)" /opt/tool-versions.txt \
      || { echo "Netgen in the LibreLane closure is not ${NETGEN_VERSION} (see /opt/tool-versions.txt); fix NETGEN_VERSION in images/tools.lock.env" >&2; cat /opt/tool-versions.txt >&2; exit 1; }; \
    for f in libs.tech/magic/sky130A.magicrc libs.tech/netgen/sky130A_setup.tcl libs.tech/xschem/xschemrc; do \
      test -s "/opt/pdk/sky130A/$f" || { echo "baked sky130A is missing $f" >&2; exit 1; }; \
    done; \
    { readlink -f /opt/pdk/sky130A; ls /opt/pdk/ciel/sky130/versions 2>/dev/null || true; } > /opt/pdk/wl-pdk-rev.txt; \
    cat /opt/pdk/wl-pdk-rev.txt; \
    bash -c 'set -e; . /opt/ll-env.sh; \
      d="$(mktemp -d)"; cd "$d"; \
      magic -dnull -noconsole -rcfile /opt/pdk/sky130A/libs.tech/magic/sky130A.magicrc /opt/magic-smoke.tcl > smoke.log 2>&1 \
        || { cat smoke.log >&2; echo "Magic smoke failed before the Netgen check" >&2; exit 1; }; \
      cp smoke.spice ref.spice; \
      netgen -batch lvs "smoke.spice TOP" "ref.spice TOP" /opt/pdk/sky130A/libs.tech/netgen/sky130A_setup.tcl lvs.rpt > netgen.log 2>&1 \
       || { rc=$?; cat netgen.log >&2; echo "Netgen failed on the sky130A setup (exit $rc; 134 = buffer overflow)" >&2; exit 1; }; \
      grep -q "Circuits match" lvs.rpt || { cat netgen.log lvs.rpt >&2; echo "Netgen did not match the smoke netlist to its copy" >&2; exit 1; }'

# P2 verification tools: sby + solvers (formal) and g++/make (Verilator --binary). They go at the END of PATH so
# LibreLane's own tools (Yosys 0.62 etc.) still win; nixpkgs' sby calls its own wrapped Yosys by absolute path.
# The build fails if any tool is missing from /opt/tool-versions.txt, which is what the P2 checklist asks to check.
RUN test -n "${NIXPKGS_FORMAL_REV}" \
      || { echo "NIXPKGS_FORMAL_REV is empty: set it in images/tools.lock.env (no sby means formal returns tool_error)" >&2; exit 1; }; \
    . ~/.nix-profile/etc/profile.d/nix.sh \
    && for p in sby boolector z3 yices gcc gnumake; do \
         nix build --no-link --print-out-paths "github:NixOS/nixpkgs/${NIXPKGS_FORMAL_REV}#$p" || exit 1; \
       done > /opt/formal-paths.txt \
    && P="$(for d in $(cat /opt/formal-paths.txt); do if [ -d "$d/bin" ]; then printf ':%s/bin' "$d"; fi; done)" \
    && printf 'export PATH="$PATH%s"\n' "$P" >> /opt/ll-env.sh \
    && { echo "sby: $(grep -E -- '-sby-' /opt/formal-paths.txt | head -1 | xargs basename)"; \
         bash -c '. /opt/ll-env.sh; g++ --version | head -1; make --version | head -1; verilator --version; command -v sby boolector z3 yices-smt2 || true'; \
       } >> /opt/tool-versions.txt 2>&1 \
    && cat /opt/tool-versions.txt \
    && for t in '^sby: .*sby-' 'g\+\+' '^GNU Make' '^Verilator ' '/sby$' '/boolector$' '/z3$'; do \
         grep -Eq "$t" /opt/tool-versions.txt || { echo "P2 tool missing from /opt/tool-versions.txt: $t" >&2; exit 1; }; \
       done

# OpenRAM at a pinned commit plus the sky130 SRAM cells it needs. The clone, both pins, the dlxtn fetch and
# `make sky130-install` were run on the host against OpenRAM 2f7b386 (rc 0; gds/sp/maglef libs land under
# technology/sky130); not run under Docker.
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
       SRAM_LIB_GIT_COMMIT="${SRAM_LIB_SHA}" make -C /opt/openram sky130-install >/dev/null \
    && test -s /opt/openram/technology/sky130/gds_lib/sky130_fd_sc_hd__dlxtn_1.gds \
    && test -s /opt/openram/technology/sky130/sp_lib/sky130_fd_sc_hd__dlxtn_1.sp \
    && test -n "$(ls /opt/openram/technology/sky130/maglef_lib/*.mag)" \
    && { git -C /opt/openram rev-parse HEAD; git -C /opt/pdk/sky130_fd_bd_sram rev-parse HEAD; } > /opt/pdk/wl-sram-rev.txt \
    && grep -q "${OPENRAM_SHA}" /opt/pdk/wl-sram-rev.txt && grep -q "${SRAM_LIB_SHA}" /opt/pdk/wl-sram-rev.txt

# `ll <cmd...>` runs a command inside the frozen LibreLane environment.
USER root
RUN printf '#!/bin/bash\nset -e\nsource /opt/ll-env.sh\nexec "$@"\n' > /usr/local/bin/ll && chmod 0755 /usr/local/bin/ll
USER runner
# Analog gate prerequisites, checked at build time so a wrong guess fails `make image` instead of the first corner:
# ngspice must still be apt's (not shadowed by the Nix PATH) and be the pinned 42. The OpenRAM check runs the exact
# argv `AnalogBackend.openram` uses (`ll env ... /usr/bin/python3`), so a PYTHONPATH/PYTHONHOME from the frozen Nix
# env that breaks /usr/bin/python3 shows up here; numpy must come from apt, the openram package must import the way
# sram_compiler.py imports it, and the sky130 tech module (which needs the ngspice lib, magicrc and netgen setup.tcl
# under $PDK_ROOT/sky130A/libs.tech) must load.
RUN set -e; \
    test "$(ll sh -c 'command -v ngspice')" = /usr/bin/ngspice \
      || { echo "ngspice resolves to $(ll sh -c 'command -v ngspice') under ll, not /usr/bin/ngspice" >&2; exit 1; }; \
    ll ngspice -v | grep -q 'ngspice-42' || { echo "ngspice under ll is not version 42" >&2; ll ngspice -v >&2; exit 1; }; \
    ll env PDK_ROOT=/opt/pdk OPENRAM_HOME=/opt/openram/compiler OPENRAM_TECH=/opt/openram/technology PYTHONPATH=/opt/openram/compiler \
      /usr/bin/python3 -c "import sys; sys.path[:0]=['/opt/openram','/opt/openram/technology']; import numpy, scipy; assert numpy.__file__.startswith('/usr/'), numpy.__file__; from common import make_openram_package; make_openram_package(); import openram; import sky130" \
      || { echo "OpenRAM cannot start under ll with /usr/bin/python3 (numpy/scipy, openram package or sky130 tech; see error above)" >&2; exit 1; }; \    
    test -s /opt/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice \
      || { echo "sky130A ngspice lib missing from the baked PDK (ldo_sky130.yaml lib:)" >&2; exit 1; }
WORKDIR /work
# Sandbox policy: see docs/sandbox-policy.md (enforced in adapters/open/runner.py). The image must
# never be run outside it: --read-only --network=none --cap-drop=ALL no-new-privileges, non-root,
# tmpfs /tmp, cpu/mem/pids/time limits.
ENTRYPOINT ["/usr/local/bin/ll"]
