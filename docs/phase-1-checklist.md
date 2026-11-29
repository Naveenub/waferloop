# Phase 1: Design MVP

Scope (blueprint section 2): RTL to GDS on SKY130, GF180MCU and IHP SG13G2 via LibreLane. Agents: spec, RTL, testbench, 
flow-tuner. Exit: 20 benchmark blocks, >= 70% reach DRC/LVS-clean GDS with no human edits.

## Done in code (unit-tested with fake backends; no tool image was available when written)
- [x] PDK table: `adapters/open/pdk.py`; `cfg["pdk"]` on lint, simulate, synthesize, place_route
- [x] `lint` (Verilator) and `simulate` (Verilator `--binary --timing`, `TEST PASSED` contract)
- [x] Synthesis: include dirs, defines, `frontend: slang` for SystemVerilog
- [x] "Clean" is tool-derived: a GDS plus every PDK-required DRC and LVS metric present and zero. An absent metric
      (skipped signoff step) is never clean (`signoff_missing` violation)
- [x] Agents: spec (human approval gate), RTL (lint gate), testbench (simulation gate, failures go back to the RTL),
      flow-tuner (bounded sweep, deterministic ladder or LLM proposer, clamped)
- [x] Design graph: `agents/graphs/design_flow.py` (source-block and spec-block paths)
- [x] Policy: `agents/policy.py` per-agent tool allowlist and call caps; the MCP server no longer authorizes everything
- [x] Eval: `eval/suites/p1_rtl_to_gds.yaml` (20 blocks x 3 PDKs, per-PDK gate at 0.70), runner, pinned-source fetcher,
      JSON report. CI validates the suite with `python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml --dry-run`           (`make ci` does not run it)
- [x] 15 new blocks elaborated with Yosys at their pinned revs and file lists

## Checked against upstream sources (2026-11-28), no image build
- [x] GF180 liberty is under `lib/`, not `liberty/` (this was wrong and is fixed); tie cells `tieh Z` / `tiel ZN` and buffer
      `buf_1 I Z` match open_pdks at LibreLane 3.0.17's pinned hash
- [x] IHP liberty, tie cells (`L_HI`/`L_LO`) and buffer (`buf_1 A X`) match IHP-Open-PDK
- [x] IHP signoff: it ships Magic, KLayout (DRC and LVS) and netgen setups, and Classic runs Magic.DRC, KLayout.DRC and
      Netgen.LVS by default, so every PDK now requires the same three metrics (the earlier "KLayout only" assumption for
      IHP was wrong)
- [x] Slang: `plugin -i slang` fails on Yosys >= 0.67 (slang is built in). The backend now probes `yosys -V` once and only
      loads the plugin on older builds (LibreLane's own gate)
- [x] ibex: with the suite's pinned file list, include dirs, defines and shim, `read_slang` plus `hierarchy -check; proc;
      flatten; check` pass with 0 errors on Yosys 0.71. One pinned `source_edits` entry is needed (yosys-slang rejects a
      net-reading variable initializer in `ibex_top.sv`). It is exact-match, applied once, and counted in each result

## Still unverified (needs `make image` and hours of compute)
- [x] Liberty paths, tie cells and buffers in `adapters/open/pdk.py` checked against the pinned ciel release packages
      (no differences; image not built for this check)
- [ ] Build the multi-PDK image; confirm `/opt/pdk-liberty.txt` lists exactly the three `pdk.py` liberty paths (i.e.
      `ciel enable` default libraries include the three std cell libs)
- [x] Yosys version inside LibreLane 3.0.17's closure: 0.62 (flake.nix pins nix-eda 6.11.0, whose yosys.nix defaults to the
      v0.62 release; no override). Read from upstream sources, image not built; `make image` now fails if `yosys -V`
      differs (`YOSYS_VERSION` in `tools.lock.env`)
- [ ] Re-run the ibex `read_slang` + `hierarchy -check; proc; flatten; check` pass on Yosys 0.62 with the yosys-slang
      plugin (`plugin -i slang`; the closure ships it, nix-eda pins rev 446240c). The 0.71 pass above used built-in
      slang and does not carry over, including the `ibex_top.sv` `source_edits` entry
- [ ] Synthesis and P&R of every block on every PDK; `python -m eval.harness --suite eval/suites/p1_rtl_to_gds.yaml` (there        is no `make eval-p1` target) baseline without an LLM, then with one; record per-PDK rates in `docs/baseline.md`
- [x] Dont-use cells: LibreLane excludes some cells per PDK (`SYNTH_EXCLUDED_CELL_FILE`, `PNR_EXCLUDED_CELL_FILE`);
      P&R already applies them, but the backend's Yosys script mapped against the full liberty. `pdk.py` now carries each
      PDK's 3.0.17 list (sources and hashes in `pdk_excluded_cells.py`) and `synthesize` passes it as `-dont_use` to
      `dfflibmap` and `abc`. Not yet observed on a built image: that these cells were the cause of any routing or DRC
      failure, and a diff of the lists against the image's installed copies
- [ ] If a PDK misses 70%, fix the cause (config, tuner ladder, RTL fixes), not the threshold

## Deferred (not P1 scope as built)
- Temporal workflow wrapper, RAG over standards for the spec agent, coverage and mutation gates for the testbench agent
  (P2 with formal), LLM cost metering (`cost_usd` is 0.0 = unknown)
- The 20 suite blocks are existing RTL; spec-to-RTL generation has graph support and tests but no benchmark suite yet
