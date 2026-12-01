# P4 checklist: analog and mixed (blueprint section 2)

Exit: one analog block (bandgap or LDO) through sim and DRC/LVS. **Not met: the LDO has no layout.**
Block: LDO (`tools/analog/ldo/ldo.spice`): PMOS pass, NMOS-input 5T amp with PMOS mirror load,
1:3 unit-resistor divider. Reference 0.9 V, ibias 2 uA and the 1 uF / 0.1 ohm load are testbench-supplied.

## Done and verified
- [x] Sim-corner gate (`services/analog/analog_flow`): 45 corners (5 process x 3 temp x 3 supply), limits in the spec
  yaml. Fails closed on missing, NaN or forged (nonce) measurements and on any corner that did not run. Netlist lint
  (subckt/param/model  devices only, continuations checked, the exact linted text is what gets simulated).
  `require_gate_pass` blocks layout; a surrogate pass never unlocks it. `make analog-gate` (CI, surrogate).
- [x] **Real SKY130 gate: 45/45 pass** with the pinned PDK (open_pdks 8afc834) on ngspice 42, run on the host through the
  local runner, not the sandboxed image. Thinnest margins: load regulation 8.5 of 25 mV (sf, -40 C, 1.62 V), peaking
  2.31 of 3 dB (fs, -40 C, 1.98 V), line regulation 4.06 of 5 mV/V, quiet current 37.3 of 40 uA, vout inside 1.17-1.23 V at
  every corner. Original limits (25 mV, 3 dB, 40 uA) are kept; they were met by shortening the pass device (L 0.5 -> 0.3 um)
  rather than by loosening the spec. Reproduced with ngspice 42 and the public SKY130 fd_pr models.
- [x] Real Magic DRC, Magic extract  Netgen LVS and Xschem netlisting exercised through
  `AnalogBackend` on a generated SKY130 nfet layout (`tools/analog/dev/real_tool_check.py`): dirty layout -> fail with
  violations parsed, unreadable GDS -> error (never "clean"), matching netlist -> ok, wrong W -> fail.
- Bugs found only by running the real tools, all fixed: SKY130 takes `m=` (not `mult=`) and `w` is total width over `nf`;
  the surrogate hid both. A max-only limit let a latched -8 V regulation figure pass (now absolute value). LVS "property
  errors" used to count as a match. A GDS that failed to load looked DRC-clean. Netgen mis-reads files named `*.ext.spice`.

## Pass-device sizing (replaces the earlier proposal to loosen the spec)
Changing only the pass width (m) cannot meet both load regulation and peaking: m=48 gives 3.1 dB but 88 mV, m=120 gives 
6 mV but 7 dB. Shortening the pass length does: L=0.30 um does: less gate capacitance (higher second pole) for a similar 
gm. Cost: line regulation rises 3.4 -> 4.06 of 5 mV/V; going below L=0.3 um erodes that margin (L=0.25 um: 4.25).

## Since last round
- [x] `ldo.sch` authored (`tools/analog/ldo/gen_sch.py` generates it from `ldo.spice`). Real Xschem netlists it and
  `test_schematic.py` checks device-for-device equality with `ldo.spice`.
- [x] OpenRAM runs on the host from a git checkout (1.2.50) with the sky130 SRAM cells: a 16x16 macro compiles to
  GDS/LEF/SPICE through `AnalogBackend.openram` with a config from `openram_cfg.py`. Smaller sizes fail OpenRAM's
  even-column check. pip's `openram` is unusable.
- [x] Forging: duplicate conflicting measurements become NaN (fail). The nonce is still readable in the deck, so the lint
  remains the real barrier.
- [x] Image pins: the image's Magic and Netgen come from LibreLane 3.0.17 -> nix-eda 8f990fb: Magic 8.3.623, Netgen 1.5.316.
  I tested with Magic 8.3.709 and Netgen 1.5.133.
- [x] OpenRAM and its sky130 SRAM cells pinned in `images/tools.lock.env` and added to the Dockerfile.

## Open
- [ ] **LDO layout**: none. The blocker. Magic's gencell makes each device (w is per finger; gates and drains come out as
  separate per-finger ports), but routing is not automated: its netlist router is cursor-driven in this build. Needs a
  scripted placement and routing step (about 15 devices, a 1200-finger pass device, 4 poly resistors), then DRC/LVS clean on   the LDO.
- [ ] **SRAM macro signoff**: stock sky130A Magic DRC reports 190,500 violations and LVS says "do not match" (layout
  `special_nfet_01v8` vs reference `nfet_01v8`). Those are the SRAM cells' known exceptions; OpenRAM's own DRC/LVS decks
  are not wired.
- [ ] Gate through the sandboxed DockerRunner and the image build: not run, no Docker here. The OpenRAM, ngspice and
  xschem Dockerfile lines are unbuilt; `ll env ... /usr/bin/python3` for OpenRAM is a guess about the frozen LibreLane
  environment.
- [ ] Peaking is a closed-loop proxy for phase margin; no loop-gain analysis.
- Residual risk: lint blocks control blocks, shell, includes and `.end`, results carry a per-run nonce, but the nonce
  sits in the deck in the same work dir.
