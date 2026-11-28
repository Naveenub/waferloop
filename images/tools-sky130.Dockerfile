# Pinned tool image: LibreLane (OpenROAD, Yosys, Magic, KLayout, Netgen, OpenSTA) + SKY130, GF180MCU
# and IHP SG13G2 PDKs (tag waferloop/tools-multipdk:p1).
# Pins live in images/tools.lock.env; build with `make image` (passes them as build args).
# Tool binaries come from LibreLane's own flake.lock closure, so every tool version is fixed by
# LIBRELANE_SHA. Verilator ships in that closure (LibreLane's linter step). P2 adds SymbiYosys with
# boolector and z3 from a separately pinned nixpkgs (NIXPKGS_FORMAL_REV, see below).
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
ARG NIXPKGS_FORMAL_REV=

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates xz-utils sudo \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 10001 runner && mkdir -m 0755 /nix /opt/pdk /opt/librelane /opt/formal \
    && chown runner /nix /opt/pdk /opt/librelane /opt/formal \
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
    && nix-shell /opt/librelane --run 'export -p' \
       | grep -vE '^declare -x (PWD|OLDPWD|SHLVL|_|TMPDIR|TMP|TEMP|TEMPDIR|HOME|USER|SHELL|TERM)=' \
       > /opt/ll-env.sh \
    && nix-shell /opt/librelane --run \
       'librelane --version; yosys -V; openroad -version; magic --version; netgen -batch quit 2>&1 | head -1; klayout -v' \
       > /opt/tool-versions.txt 2>&1 \
    && cat /opt/tool-versions.txt

# P2 formal tools. Pinned by nixpkgs commit; with NIXPKGS_FORMAL_REV empty this layer is skipped and
# the `formal` stage reports tool_error (it never passes without sby). Set the rev in
# images/tools.lock.env before relying on formal results.
RUN . ~/.nix-profile/etc/profile.d/nix.sh \
    && if [ -n "${NIXPKGS_FORMAL_REV}" ]; then \
         nix profile install --profile /opt/formal/profile \
           "github:NixOS/nixpkgs/${NIXPKGS_FORMAL_REV}#symbiyosys" \
           "github:NixOS/nixpkgs/${NIXPKGS_FORMAL_REV}#boolector" \
           "github:NixOS/nixpkgs/${NIXPKGS_FORMAL_REV}#z3" \
         && nix-collect-garbage -d >/dev/null; \
       else echo "WARNING: NIXPKGS_FORMAL_REV unset: image has no SymbiYosys" >&2; fi \
    && { nix-shell /opt/librelane --run 'g++ --version | head -1; make --version | head -1; verilator --version' ; \
         PATH="$PATH:/opt/formal/profile/bin" sby --help 2>&1 | head -1 || echo "sby: absent"; } \
       >> /opt/tool-versions.txt 2>&1 || true

ENV PDK_ROOT=/opt/pdk PDK=sky130A
# `ll <cmd...>` runs a command inside the frozen LibreLane environment.
USER root
RUN printf '#!/bin/bash\nset -e\nsource /opt/ll-env.sh\nexport PATH="$PATH:/opt/formal/profile/bin"\nexec "$@"\n' > /usr/local/bin/ll && chmod 0755 /usr/local/bin/ll
USER runner
WORKDIR /work
# Sandbox policy: see docs/sandbox-policy.md (enforced in adapters/open/runner.py). The image must
# never be run outside it: --read-only --network=none --cap-drop=ALL no-new-privileges, non-root,
# tmpfs /tmp, cpu/mem/pids/time limits.
ENTRYPOINT ["/usr/local/bin/ll"]
