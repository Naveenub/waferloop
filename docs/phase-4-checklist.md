# P4 checklist: analog and mixed (blueprint section 2)

Exit: one analog block through sim and DRC/LVS. **Chosen block: LDO. Bandgap: out of scope** (the exit needs one block, and that is the LDO; it takes vref and ibias from the testbench, so a bandgap is not a gap in this exit). **Not met: LDO layout passes DRC/LVS on dev tools only; `make analog-signoff` (gate, layout, DRC, LVS in one sandboxed run) has not run on the pinned image.** Block: LDO (`tools/analog/ldo/ldo.spice`): PMOS pass, NMOS-input 5T amp with PMOS mirror load, 1:3 unit-resistor divider. Reference 0.9 V, ibias 2 uA and the 1 uF / 0.1 ohm load are testbench-supplied.

## Done and verified
- [x] Sim-corner gate (`services/analog/analog_flow`): 45 corners (5 process x 3 temp x 3 supply), limits in the spec yaml.
  Fails closed on missing, NaN or forged (nonce) measurements and on any corner that did not run. Netlist lint
  (subckt/param/model devices only, continuations checked, the exact linted text is what gets simulated).
  `require_gate_pass` blocks layout; a surrogate pass never unlocks it. `make analog-gate` (CI, surrogate).
- [x] **Real SKY130 gate: 45/45 pass** with the pinned PDK (open_pdks 8afc834) on ngspice 42, run on the host through the
  local runner (re-run through the sandbox: next item). Thinnest margins: load regulation 8.5 of 25 mV (sf, -40 C, 1.62 V),   peaking 2.31 of 3 dB (fs, -40 C, 1.98 V), line regulation 4.06 of 5 mV/V, quiet current 37.3 of 40 uA, vout inside 1.17-    1.23 V at every corner. Original limits (25 mV, 3 dB, 40 uA) are kept; they were met by shortening the pass device (L 0.5   -> 0.3 um) rather than by loosening the spec. Reproduced with ngspice 42 and the public SKY130 fd_pr models.
- [x] **Gate through the sandboxed `DockerRunner`** (2026-12-01): every corner is a real `docker run` under the full policy
  (runc, non-root, `--read-only`, `--network=none`, `--cap-drop=ALL`, tmpfs `/tmp`). Surrogate spec 45/45 (`layout_allowed`
  false); real SKY130 spec 45/45 (`layout_allowed` true), same thinnest margins as the host run (load regulation 8.47 of
  25 mV, peaking 2.31 of 3 dB, line regulation 4.06 of 5 mV/V, quiet current 37.3 of 40 uA). `test_sandbox_smoke.py` on the
  same image: 10 passed, 1 skipped (the runsc/kata kernel check). Repeat with
  `WL_DOCKER_SMOKE=1 pytest services/analog/analog_flow/test_gate_docker.py` (opt-in; the SKY130 test skips when the image
  has no PDK). **Stand-in image, not the pinned one**: Docker Hub, nixos.org and the open_pdks release assets were
  unreachable, so it is Ubuntu 24.04 (debootstrap) + apt `ngspice=42+ds-3build1` + the public fd_pr models
  (google/skywater-pdk-libs-sky130_fd_pr f62031a) under `/opt/pdk/sky130A/libs.tech/{ngspice,cells}`, with the same `ll`
  entrypoint over a plain-PATH `ll-env.sh`. The raw fd_pr git has an upstream typo in
  `cells/nfet_05v0_nvt/sky130_fd_pr__nfet_05v0_nvt.pm3.spice` (`include "sky130_fd_pr__esd_nfet_05v0_nvt.pm3"`, no
  leading dot) that makes ngspice exit 1; unpatched, all 45 corners failed closed (`sim_exit_1`, 0 run). Patched in the
  stand-in only.
- [x] Real Magic DRC, Magic extract  Netgen LVS and Xschem netlisting exercised through `AnalogBackend` on a generated
  SKY130 nfet layout (`tools/analog/dev/real_tool_check.py`): dirty layout -> fail with violations parsed, unreadable GDS
  -> error (never "clean"), matching netlist -> ok, wrong W -> fail.
- Bugs found only by running the real tools, all fixed: SKY130 takes `m=` (not `mult=`) and `w` is total width over `nf`;
  the surrogate hid both. A max-only limit let a latched -8 V regulation figure pass (now absolute value). LVS "property
  errors" used to count as a match. A GDS that failed to load looked DRC-clean. Netgen mis-reads files named `*.ext.spice`.

## Pass-device sizing (replaces the earlier proposal to loosen the spec)
Changing only the pass width (m) cannot meet both load regulation and peaking: m=48 gives 3.1 dB but 88 mV, m=120 gives 
6 mV but 7 dB. Shortening the pass length does: L=0.30 um does: less gate capacitance (higher second pole) for a similar 
gm. Cost: line regulation rises 3.4 -> 4.06 of 5 mV/V; going below L=0.3 um erodes that margin (L=0.25 um: 4.25).

## Since last round
- [x] `ldo.sch` authored: a drawn schematic, not a label dump. Devices sit in blocks (PMOS mirror load, NMOS pair, tail and
  bias, pass device, 1:3 divider), local nets are wired (d1, vg, tail, ibias, vout, the divider chain, rails) and every net
  is named. `tools/analog/ldo/gen_sch.py` generates it from `ldo.spice`; `test_schematic.py` checks the file equals the
  generator output, that wire/pin/label geometry alone gives `ldo.spice`'s connectivity (runs without Xschem, and a
  deliberate short is caught), and, when Xschem and the PDK are present, device-for-device equality of the Xschem netlist.
  Not run here: Xschem itself (not installed), so the symbol pin offsets are taken from the sky130 symbols, not exercised.
- [x] OpenRAM runs on the host from a git checkout (1.2.50) with the sky130 SRAM cells: a 16x16 macro compiles to
  GDS/LEF/SPICE through `AnalogBackend.openram` with a config from `openram_cfg.py`. Smaller sizes fail OpenRAM's
  even-column check. pip's `openram` is unusable. `analog_flow.sram.compile_sram` (and `make sram-sky130`) now chain config   rendering into the backend run, so `openram_cfg.py` is no longer a dead-end config writer.
- [x] Forging: duplicate conflicting measurements become NaN (fail). The nonce is still readable in the deck, so the lint
  remains the real barrier.
- [x] Image pins: the image's Magic and Netgen come from LibreLane 3.0.17 -> nix-eda 8f990fb: Magic 8.3.623, Netgen 1.5.316.
  I tested with Magic 8.3.709 and Netgen 1.5.133. Magic is now pinned (`MAGIC_VERSION=8.3.623`, from nix-eda's
  `nix/magic.nix` at the locked rev) and the image build asserts it, refuses an apt Magic (8.3.105 segfaults on the sky130A
  tech) and runs `images/magic-smoke.tcl` (gencell, GDS write/read, extract) on the baked sky130A. Not run yet: that smoke    on 8.3.623 (only 8.3.709 has been exercised on the host), so 8.3.623 stays unverified until `make image` passes.
- [x] OpenRAM and its sky130 SRAM cells pinned in `images/tools.lock.env` and added to the Dockerfile.

## Exit chain (added)
- [x] `analog_flow.signoff` / `make analog-signoff`: one run of gate -> layout -> DRC -> LVS on the sandboxed `DockerRunner`, written to `analog_signoff.json`. `exit_criterion_met` is true only if the real (non-surrogate) gate unlocked layout, the layout was made through the same sandbox (`gen_layout.main(outdir, runner)`), DRC is 0, LVS matches the exact netlist the gate simulated (sha256 checked before and after), an LVS negative control (first MOS width doubled) is rejected, and Magic/Netgen versions equal the `images/tools.lock.env` pins (`MAGIC_VERSION`, new `NETGEN_VERSION=1.5.316`; unreadable counts as a mismatch). Exit 0 met, 1 ran but not met, 2 preflight (image not built). Tests use a fake sandbox (`test_signoff.py`: each failure path is a test); **it has not run on a real image**, so the exit criterion stays **not met** until `make image && make analog-signoff` exits 0.
- [x] Bugs found while wiring it: `gen_layout.parse_mag` returned after its first line (`return` inside the loop), so every plan failed with an empty-list error and 3 `test_layout.py` tests were red; `ldo.sch` was out of date against `gen_sch.build()` (missing the `V/S/E` header lines), so `test_schematic.py` was red. Both fixed; `services/analog` is green apart from skips.
- `NETGEN_VERSION` is now also asserted by the image build (banner line in `/opt/tool-versions.txt`; the format `Netgen X.Y.Z` is still assumed), and the build runs a Netgen LVS (smoke netlist against itself, sky130A setup) so a crashing Netgen fails `make image`, not the first signoff. Neither has run: no Docker here.
- Signoff now also checks the PDK revision: the build records `readlink -f /opt/pdk/sky130A` (and the ciel version dirs) in `/opt/pdk/wl-pdk-rev.txt`, and `analog_flow.signoff` needs `SKY130_PDK_HASH` (open_pdks 8afc834) in it. Missing pin, unreadable record or another revision = not met, so a pass on a different PDK build cannot close the exit criterion. The record's layout (ciel puts `sky130A` behind a symlink into `ciel/sky130/versions/<hash>/`) is assumed, not seen; if it is wrong, signoff fails closed with `sky130A PDK revision [...] does not include pinned ...` and the fix is the record, not the check.

## Open
- [ ] **LDO layout**: run on real Magic 8.3.623 + sky130A (open_pdks 1.0.427 conda build, Netgen 1.5.271) in the dev
  sandbox: DRC 0, LVS "match uniquely", no property errors (`test_ldo_layout_is_drc_and_lvs_clean` ran, not skipped).
  The first real run found: gencell writes no pin labels (pins now come from geometry); `getcell` places the cell
  origin and needs no box tool; the calibration cell and gencell cells use different `magscale` (units were 2x off);
  per-finger gate pads fail met1.6 min-area per cell (a gate bus is painted inside each cell); via2 pads need a taller
  met2 overlap; Magic extracts fixed-width resistors without `w` (LVS reference now drops it). Stays open until the same
  test passes on the pinned image (open_pdks 8afc834, its Magic/Netgen); the Debian `netgen` 1.5.133 crashes.
  To close it: `make image && make analog-signoff` must exit 0 and `analog_signoff.json` must show `environment.pdk_revs`     containing 8afc834, `magic` 8.3.623, `netgen` 1.5.316, DRC 0, LVS ok and the negative control rejected. Not run (no         Docker, Magic or Netgen where this was written); only the fake-sandbox tests ran, including the new wrong/unreadable-PDK-   revision cases.
- [ ] **SRAM macro signoff**: stock sky130A Magic DRC reports 190,500 violations and LVS says "do not match" (layout
  `special_nfet_01v8` vs reference `nfet_01v8`). Those are the SRAM cells' known exceptions, so the stock deck is not a
  signoff number for a macro. `compile_sram(..., signoff=True)` / `python -m analog_flow.sram ... --signoff` set
  `check_lvsdrc = True`, which makes OpenRAM write `run_ext.sh`, `run_drc.sh`, `run_lvs.sh` (it never runs them for the
  top macro); `AnalogBackend.openram` then runs them in the sandbox and returns `sram_drc_count` / `sram_lvs_match`, ok
  only at 0 and a unique match (a missing script, DRC total or LVS report is `error`). For sky130 these are Magic +
  Netgen with the PDK `sky130A.magicrc` / `setup.tcl` and the bitcells as blackbox (maglef) cells.
  Run on the host (Magic 8.3.623, open_pdks 1.0.427 sky130A, OpenRAM 1.2.50 at the pinned SHA, 16x16, `-n` dropped):
  `run_ext.sh && run_drc.sh` ends `Total DRC errors found: 0` (~30 s; the GDS read prints "Unknown layer/datatype"
  errors for bitcell-replica layers, non-fatal), the same GDS under the stock `drc(full)` deck gives 42,240 here, and
  `run_lvs.sh` with Netgen 1.5.271 built from source ends `Circuits match uniquely.` (1 s, exit 0). Found and fixed:
  (1) the `openram` run always passed `-n`, which forces `check_lvsdrc` off over the config, so no scripts were ever
  written; `-n` is now only passed without `signoff`. (2) The netgen report has one section per subcircuit, and
  non-matching ones print "do not match"/"mismatch" before netgen flattens them, so `parse_netgen_lvs` rejected a
  matching macro; it now judges the last comparison (after "Final result:"). Not clean everywhere: Debian's Netgen
  1.5.133 (the stand-in image) aborts with "buffer overflow detected" (exit 134) while flattening the bitcell array, so
  the LVS step is `error` there; use a newer Netgen. The DRC 0 is OpenRAM's blackbox-bitcell deck, not a full-layout
  signoff. Still open: the same run on the pinned image (its Netgen version and open_pdks 8afc834 are unchecked), and
  whether the scripts run under `--read-only` (they write `.mag` files into `/work/out`).
  **Signoff mode is now a verdict, `make sram-signoff`** (`analog_flow.sram.run_sram_signoff`, writes `sram_signoff.json`,
  exit 0 met / 1 not met / 2 no image). Fixed from reading OpenRAM 2f7b3866's script writers: `run_drc.sh` prints
  `Total DRC errors found: 0` for a cell that never loaded (if `run_ext.sh` wrote no `.mag`, `load` makes an empty
  cell), so a DRC count is only accepted with every Magic step marker in order, the `.mag` and extracted `.spice` on
  disk and the total after the last `drc catchup`. LVS has a negative control (`run_lvs.sh` rerun in `out_neg` against
  the macro netlist minus its first device; it must end in a completed comparison that does not match; a crash proves
  nothing and fails). Magic, Netgen, the sky130A PDK revision and the OpenRAM / SRAM-cell commits (recorded by the image
  build in `/opt/pdk/wl-sram-rev.txt`) must equal `images/tools.lock.env`. The verdict lists the blackbox bitcells, since
  that DRC 0 does not check inside them. **Not run on real tools:** only fake-sandbox tests (`test_sram.py`) ran; Magic,
  Netgen, OpenRAM and Docker were not available where this was written. The control's device removal and the
  `run_lvs.sh` line format are taken from the OpenRAM source, not from a run. Stays open until `make image &&
  make sram-signoff` exits 0 with `environment.netgen` 1.5.316 and the negative control `ok`.
- [ ] **Pinned image build**: `BASE_IMAGE_DIGEST` is now pinned (ubuntu:24.04 index sha256:168a88cc...c391, from
  docker-library/repo-info; `make image` refuses an empty one) and the Dockerfile asserts, at build time, that `ngspice`
  under `ll` is `/usr/bin/ngspice` 42, that `/usr/bin/python3` imports numpy/scipy and that the sky130A ngspice lib
  exists. Those asserts and the digest have not been run (no Docker here; `make image-digest` should print the same
  digest). `make image` and `make analog-gate-sky130` on the real image (LibreLane nix closure, open_pdks 8afc834 via ciel)
  have not been run; the stand-in above is not that image. `make analog-gate-sky130` is now `analog_flow.gate_real`: it
  runs the 45 corners through the sandboxed `DockerRunner`, then probes the image (ngspice 42 at `/usr/bin/ngspice`, Magic,
  Netgen, `SKY130_PDK_HASH` in `/opt/pdk/wl-pdk-rev.txt`) and writes `analog_gate_sky130.json`; it exits 0 only when all 45
  pass **and** the probes equal `images/tools.lock.env`, so a pass on a stand-in image exits 1 (`test_gate_real.py`, fake
  sandbox). **To close this item: `make image && make analog-gate-sky130` exits 0 and `analog_gate_sky130.json` has
  `on_pinned_image` true, `corners_run` 45 and `pdk_revs` containing 8afc834; paste the thinnest margins from its `worst`.**
  Not run: no Docker or Nix where this was written, only the fake-sandbox tests. Still unbuilt: the nix/LibreLane layers,     the OpenRAM clone and `sky130-install`, and `ll env ... /usr/bin/python3` for OpenRAM (a guess about the frozen LibreLane   environment). Still unchecked: that `ngspice` resolves to `/usr/bin/ngspice` after `ll` sources the real `/opt/ll-env.sh`   (nix PATH). Checked: `ngspice=42+ds-3build1` installs from noble, and the Dockerfile's whole apt line resolves
  (`apt-get install -s`, xschem 3.4.4-1). Not run: runsc/kata.
- [x] Phase margin (`pm_deg`, min 40 deg; T = vfb / (vref - vfb) from the AC run, no loop break), gated beside peaking.
  The first version of the block never ran: ngspice 42 reads `>`/`<` inside `let` as redirects and has no `sgn`/`sum`, so
  `pm_deg` was never produced and every corner would have failed closed. Rewritten in plain arithmetic and checked against
  a 3-pole loop of known margin (`test_pm_block.py`). T is wrong only at low frequency (vref also reaches the amp through
  its common-mode path, so T starts near -180 deg there), so the block gates on gain at the first point, not on the sign of
  T, and reduces the crossover phase mod 360. Real SKY130 gate, 45 corners, ngspice 42 (stand-in models): worst margin
  45.7 deg (fs, -40 C, 1.98 V; ss/tt at -40 C, 1.98 V are 45.9), best 58.5 deg; 40 deg is met everywhere. The crossover
  phase is now the continuous phase anchored to the first point (no mod-360 fold), and a corner whose crossover phase
  is outside (-360, 0] deg reads -180 and fails: before, a 5-pole loop with true margin -197 deg read +163 deg
  (`test_pm_block.py` covers 2-6 poles and the 360-deg case). Re-run 2026-12-08 on the host (ngspice 42, fd_pr f62031a):
  45/45, worst 45.75 deg at fs/-40 C/1.98 V, unchanged. Still not done: gain margin and a Middlebrook/Tian break (the
  divider sits inside the subckt, so a true break needs a probe port in `ldo.spice`, which changes layout/LVS), and the
  re-run through the sandboxed DockerRunner and on the pinned image.
  - Residual risk: lint blocks control blocks, shell, includes and `.end`, and results carry a per-run nonce. The nonce
  still has to be readable by ngspice (it is in `deck.cir` in the work dir for the length of the run), so it is not a
  secret from a netlist that got past the lint. Second barrier now in place (`wl_meas_tamper`, `_nonce_leak`): a foreign
  or malformed `WL_MEAS_` line, a metric echoed twice (even with the same value), a metric the testbench does not echo,
  or the nonce turning up in any file the sim wrote all fail the corner closed, and `deck.cir` is rewritten with the
  nonce zeroed once the run ends, so the returned `work_dir` carries no live nonce. Still open: a bypass that prints
  every metric with the right nonce and exits before the real echoes run is not caught; closing that needs the deck
  fed over stdin (nonce never on the sandbox filesystem), which means a `stdin` argument on the `Runner` protocol and
  its ten-odd implementations. Not run here: the real ngspice (not installed), only the fake-runner tests.
