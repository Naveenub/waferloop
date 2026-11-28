# P4 checklist: analog and mixed (blueprint section 2)

Exit: one analog block (bandgap or LDO) through sim and DRC/LVS. **Not met.** Block chosen: LDO.

- [x] Block: `tools/analog/ldo/ldo.spice` (PMOS pass, NMOS-input 5T amp, 1:3 unit-resistor divider). Reference 0.9 V and ibias 2 uA are testbench-supplied
- [x] Sim-corner gate (`services/analog/analog_flow`): 5 process x 3 temp x 3 supply, limits in the spec yaml, fail closed on missing/NaN/forged measurements or any corner not run, nonce-tagged results, netlist lint (no control blocks, includes or shell). `require_gate_pass` blocks layout; a surrogate pass never unlocks it. `make analog-gate` (in CI)
- [x] LDO passes all 45 corners on the **surrogate** models (`tools/analog/surrogate`, not SKY130). Thinnest margins: load regulation 1.9 mV of 25, peaking 0.23 dB of 3. Peaking is a closed-loop proxy for phase margin, no loop-gain analysis
- [ ] **Run the gate on real SKY130**: `make analog-gate-sky130` (builds the image first). `ldo_sky130.yaml` is untested. The LDO is tuned on the surrogate, so expect to retune. The local SKY130 model copy would not run in ngspice 42 (ignored `mult`, NaN parameters); the pinned image may differ
- [x] `AnalogBackend` (`adapters/open/analog.py`): spice, xschem_netlist, drc (Magic), lvs (Magic extract + Netgen), openram; MCP tools spice/xschem_netlist/openram. Fake-runner tests only
- [ ] **Run drc/lvs/xschem/openram in the tool image.** Magic/Netgen Tcl and CLI flags are written from the open_pdks layout, never executed. OpenRAM is not in the image
- [ ] Xschem schematic `ldo.sch`: not authored; the SPICE netlist is the source of truth
- [ ] Layout: none exists. `hints.py` gives deterministic match/guard hints only (diff pair, mirrors, unit resistors, power device). Needs a layout step (Magic/gdsfactory) and then DRC/LVS clean
- [ ] OpenRAM: config writer only (`openram_cfg.py`); no macro compiled
- [ ] Image: ngspice and xschem added to the Dockerfile via apt, unbuilt
- Residual risk: a hostile netlist could read the generated deck (same work dir) and forge the nonce. Lint blocks the obvious paths; real isolation needs the measurement script outside the netlist's reach
