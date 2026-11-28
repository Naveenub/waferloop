# Phase 1: Design MVP

Scope (blueprint section 2): RTL to GDS on SKY130, GF180MCU and IHP SG13G2 via LibreLane. Agents:
spec, RTL, testbench, flow-tuner. Exit: 20 benchmark blocks, >= 70% reach DRC/LVS-clean GDS with no
human edits.

## Done in code (unit-tested with fake backends; no tool image was available when written)
- [x] PDK table: `adapters/open/pdk.py`; `cfg["pdk"]` on lint, simulate, synthesize, place_route
- [x] `lint` (Verilator) and `simulate` (Verilator `--binary --timing`, `TEST PASSED` contract)
- [x] Synthesis: include dirs, defines, `frontend: slang` for SystemVerilog
- [x] "Clean" is tool-derived: a GDS plus every PDK-required DRC and LVS metric present and zero.
      An absent metric (skipped signoff step) is never clean (`signoff_missing` violation)
- [x] Agents: spec (human approval gate), RTL (lint gate), testbench (simulation gate, failures go
      back to the RTL), flow-tuner (bounded sweep, deterministic ladder or LLM proposer, clamped)
- [x] Design graph: `agents/graphs/design_flow.py` (source-block and spec-block paths)
- [x] Policy: `agents/policy.py` per-agent tool allowlist and call caps; the MCP server no longer
      authorizes everything
- [x] Eval: `eval/suites/p1_rtl_to_gds.yaml` (20 blocks x 3 PDKs, per-PDK gate at 0.70), runner,
      pinned-source fetcher, JSON report. `make ci` validates the suite (dry run)
- [x] 15 new blocks elaborated with Yosys at their pinned revs and file lists

## Not verified yet (needs `make image` and hours of compute)
- [ ] Build the multi-PDK image; diff `/opt/pdk-liberty.txt` against `adapters/open/pdk.py`
      (GF180 liberty path and the tie/buffer cell pins are from memory, not from a build)
- [ ] Which signoff metrics LibreLane 3.0.17 reports for GF180 and IHP (IHP is assumed to have
      KLayout DRC but no Magic DRC; if it has no LVS metric, IHP can never count as clean)
- [ ] `make eval-p1` baseline without an LLM, then with one; record per-PDK rates in `docs/baseline.md`
- [ ] ibex through `OpenBackend` with yosys-slang (`plugin -i slang`); P0 ran it via LibreLane directly
- [ ] If a PDK misses 70%, fix the cause (config, tuner ladder, RTL fixes), not the threshold

## Deferred (not P1 scope as built)
- Temporal workflow wrapper, RAG over standards for the spec agent, coverage and mutation gates for
  the testbench agent (P2 with formal), LLM cost metering (`cost_usd` is 0.0 = unknown)
- The 20 suite blocks are existing RTL; spec-to-RTL generation has graph support and tests but no
  benchmark suite yet
