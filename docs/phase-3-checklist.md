# P3 checklist: fab plane (blueprint section 2)

Exit: public datasets (SECOM, WM-811K) plus a simulated SECS/GEM line demo.

- [x] Ingestion: `services/fab-ingest` typed records per Kafka topic, SECS/GEM S6F11/S6F1 decoder, validation with dead-       letter, `MemorySink` / `KafkaSink` (JSON; Avro + Apicurio is P5)
- [x] Simulated line with injectable chamber fault (`fab_ingest/sim.py`) and **real SECS/GEM over HSMS/TCP**                   (`fab_ingest/hsms.py`, extra `secs`): each simulated tool is its own passive HSMS endpoint (S6F11 event reports, S6F1        trace data), the host connects actively to every tool and feeds the same decoder. `make fab-demo-hsms` runs the whole demo   over it; the tests assert identical records vs the in-process path
- [x] HSMS layout is tool-defined, not a convention: `fab_ingest/dictionary.py` + one TOML per tool
  (`services/fab-ingest/dictionaries/default.toml` is only the demo layout); the collector decodes by RPTID in the tool's      own VID order, and rejects unknown CEID/RPTID/TRID. Tested with a deliberately different layout (other                       CEIDs/RPTIDs/VIDs/TRIDs, clock last)
- [x] Host-driven report setup (S2F33 clear+define, S2F35 link, S2F37 enable, every ACK must be 0) via                         `HsmsCollector(setup_reports=True)`; the simulator has a `strict_reports` mode that stays silent until the host has done it
- [x] TLS: `fab_ingest/tls.py` (mutual TLS >= 1.2, cert + hostname verified) as a tunnel around secsgem, which is plain TCP    only; plaintext HSMS to a non-loopback tool is refused unless `allow_insecure=True`. Untrusted-CA test included. E37         itself defines no TLS, so a real tool needs a TLS tunnel (e.g. stunnel) on its segment
- [x] secsgem (LGPL-2.1) boundary is enforced: imported only in `hsms.py`, optional extra, not in any image;
  `make licence-check` runs in `make ci` (`docs/legal/secsgem-lgpl.md`, `THIRD_PARTY_NOTICES.md`)
- [ ] **Run against a real tool or vendor simulator**: write that tool's dictionary TOML from its data dictionary, then
  `WL_HSMS_LIVE_ENDPOINT=host:port WL_HSMS_LIVE_DICT=tool.toml make hsms-live` (TLS, plaintext-lab and U4 switches are
  documented in `fab_ingest/test_hsms_vendor_live.py`); paste its `HSMS-LIVE {...}` line here. The test is skipped without
  those variables and has only been run against the in-repo simulator. `HsmsCollector(u4_ids=True)` now sends
  DATAID/RPTID/VID/CEID as U4 (wire format tested, not yet against a tool that demands it). Still open: the real run,
  vendor S1F13/S1F17 handshake quirks (S1F17 and GEM clock formats are handled, tested on the simulator only),                 reconnect/back-pressure tuning
- [ ] **Counsel sign-off on secsgem** before it is shipped inside any image or installer: answer the questions in
  `docs/legal/secsgem-lgpl.md`, replace `Counsel sign-off: PENDING` with `APPROVED by <name> on <date>`, and run
  `make licence-check REQUIRE_SIGNOFF=1` in the release pipeline. Only a person can do this. Engineering has drafted the
  `LICENSE` section 2(b) exception for question 2; counsel still has to review it
- [x] SPC: limits, Western Electric 1-4, Nelson 5-6, CUSUM shift start (`fab_analytics/spc.py`)
- [x] FDC: PCA T2/Q with variable contributions (`fab_analytics/fdc.py`)
- [x] Wafer-map classifier: spatial features + RandomForest (`fab_analytics/wafermap.py`) and a timm CNN behind the same       interface (`wafermap_cnn.py`, extra `cnn`; `wafermap.make_classifier("rf" | "cnn")`,
  `make fab-eval ARGS="--wm811k-npz wm811k.npz --wm811k-model cnn"`). Both score 100% on the easy synthetic maps, so those     cannot tell them apart. The hard synthetic benchmark (`synth_wafer_map(hard=1.0)`, `eval.fab_eval.wafermap_hard`;
  `make fab-eval ARGS="--hard-models rf,cnn"`) leaves headroom (RF ~0.85-0.91) and reports a paired bootstrap 95% CI on the    CNN-minus-RF accuracy gap; the RF floor is CI-gated, the CNN is reported. Still synthetic: the CNN has not been run on       real WM-811K, and that run decides
- [x] Digital twin: SimPy line model, FIFO vs priority dispatch what-if (`fab_analytics/twin.py`)
- [x] Copilots (tool layers): excursion commonality RCA + human confirmation gate, yield-loss attribution with bootstrap CI,   SOP retrieval that refuses without a source
- [x] MCP fab server, read-only (`mcp/fab`): `dispatch` is default-deny and the server entrypoint (`mcp_fab/server.py`) now    enforces `mcp_fab.policy`: it refuses to start without `WL_MCP_AGENT` (one server per agent), authorizes only that agent's   tools, and rejects a request that names another agent. `classify_wafer_map` is in no agent's list. OPA is now wired in as    a second check (`WL_OPA_URL`, see phase-5-checklist.md); the pinned identity stays
- [x] MCP knowledge server, read-only (`mcp/knowledge`): one tool, `knowledge_search`, returning cited chunks or a refusal
  (same `SopRetriever` as `sop_search`). Same default-deny rules as `mcp/fab`: pinned `WL_MCP_AGENT` (only `sop_copilot` is
  listed), refuses a request naming another agent, and refuses to start without `WL_KNOWLEDGE_DIR` or with no documents.
  Serves the TF-IDF `SopIndex` over markdown files; the Qdrant retriever, OPA and audit-log wiring that `mcp/fab` has are
  not connected yet, and `sop_copilot` still calls `sop_search` on `mcp/fab`
- [x] Eval gates in CI: synthetic wafer-map accuracy, excursion injection detect / top-1 / false-alarm (`make fab-eval`)
- [x] Demo: `make fab-demo` (in-process) and `make fab-demo-hsms` (over HSMS/TCP); The demo is exercised by                    `tools/fab_demo/test_demo.py` under `pytest`; `make ci` and the GitHub workflow run `fab-eval`, not `fab-demo` itself. The   secsgem library prints harmless `unexpected function received s01f14` lines to stderr during the HSMS run
- [x] Extras: `secs`, `cnn`, `orch`, `clickhouse` are declared in `pyproject.toml` and included in `all`, so CI no longer      silently skips the HSMS, CNN, Dagster, Qdrant and embedded-ClickHouse tests
- [x] Migration 0002: `track_event.chamber`
- [x] Real-data paths built and tested on files in the real formats (SECOM-shaped text files; WM-811K-shaped pickle -> npz -   > eval). No result on the real datasets yet: UCI, Kaggle, OpenML and Hugging Face are unreachable from the CI/dev sandbox
- [x] **Run SECOM** (`make fab-real ARGS="--download-secom"`, or `--secom-zip secom.zip`; it checks the 1567 x 590 shape and   chronological order first). Manual form, after unzipping `secom.zip` from UCI dataset 179:
  `make fab-eval ARGS="--secom-data secom.data --secom-labels secom_labels.data"`. Reports AUC for Q and T2 (train: earliest   60% of passing wafers; score: latest 40%)
  Result (2026-12-11, rf run, `--calibrate`): **AUC Q=0.545, T2=0.513**, i.e. close to chance; PCA T2/Q does not usefully
  separate SECOM fails on this split. Files came from the GitHub mirror `adityabagchi24/SECOM-Dataset-Analysis`, not UCI
  (unreachable); `secom.data` sha256 `20f0e7ee434f7dcb...`, `secom_labels.data` `126884cf453705c9...`. The floors in
  `eval/real_gates.json` (0.49 / 0.46) only catch regressions; they are not a quality bar
- [ ] **Run WM-811K** (Kaggle `LSWMD.pkl`; one command for both runs: `make fab-real ARGS="--download-secom --wm811k-pkl       LSWMD.pkl --calibrate"`, which converts in a child process and prints the lines to paste here and writes                     `eval/real_results.json`). Manual form: `python -m fab_ingest.loaders_cli LSWMD.pkl wm811k.npz --trusted` once in a          throwaway sandbox (the only step that unpickles), then `make fab-eval ARGS="--wm811k-npz wm811k.npz"`. Reports accuracy,     macro-F1, per-class recall. Run both together with `--calibrate` appended to ARGS: it writes `eval/real_gates.json` (floor   = measured - 0.05, per WM-811K model); commit it and `fab-eval` gates real runs from then on. Paste both results here
- [x] LangGraph graphs for fab_analyst / yield_copilot / sop_copilot calling `mcp/fab` (`agents/fab_agents`): per-agent tool   policy, read-only, LLM text verified against tool evidence (unknown citation, missing citation or unsupported number ->      deterministic template). Real-model run: `make fab-copilots-live` (needs `WL_GATEWAY_URL`) runs all three through the        gateway, checks the facts match the no-LLM run and prints a `COPILOTS-LIVE {...}` line; **paste it here: not run yet** (no   gateway in the dev sandbox), the unit tests still use fake LLMs
- [x] Qdrant retriever behind the `SopRetriever` protocol (`sop_qdrant.py`, per-tenant collections, idempotent re-ingest,      refusal gate, optional bge-reranker). Tested on in-memory Qdrant with the hash embedder; the `Bgem3Embedder` wrapper is      tested against a stub `sentence_transformers` (`eval/test_bgem3.py`, runs in CI), the real model is not (next item)
- [ ] **Run bge-m3 for real** (model download blocked in the dev sandbox): `WL_BGEM3_MODEL=<bge-m3 dir or BAAI/bge-m3>
  make bgem3-live` (extra `vec`; `WL_BGEM3_DEVICE=cuda` optional). `eval/test_bgem3.py` checks the real output width against
  `Bgem3Embedder.dim` (1024, hard-coded), unit norm, batch invariance, relevant-over-irrelevant ordering and top-doc accuracy
  >= 0.8 on the seed SOPs, and prints a `BGEM3-LIVE {...}` line; **paste it here: not run yet**. The live test is skipped
  without `WL_BGEM3_MODEL`
- [ ] **Calibrate `min_score`** (default 0.35 is a guess): write >=50 answerable and >=50 unanswerable questions, then
  `make sop-calibrate SOP_DIR=sops/ QUESTIONS=q.jsonl MODEL=<bge-m3 dir>`; it prints the threshold, recall, false-answer
  rate and a sweep (exits 2 if there are too few questions) and writes `sop_calibration.json`, tied to that model. Deploy
  with `QdrantResource(embedder="bge-m3", embedder_model=<same dir>, calibration_file="sop_calibration.json")`: without it
  the resource warns that 0.35 is uncalibrated, and a record from another model or too few questions is refused. Tool is
  tested with the hash embedder only; the sandbox cannot download bge-m3 Seed set in `eval/sop_calibration/` (`sops/*.md`,     `questions.jsonl`: 50 answerable, 54 unanswerable incl. on-topic ones the SOPs do not cover): run                            `make sop-calibrate SOP_DIR=eval/sop_calibration/sops QUESTIONS=eval/sop_calibration/questions.jsonl MODEL=<bge-m3 dir>`     to get the bge-m3 threshold. Hash embedder on it: min_score 0.2243, recall 0.74, 0 false answers (lexical scale, not         deployable). Still open: the bge-m3 run (huggingface.co blocked here) and replacing the seed with the tenant's own SOPs
- [x] ClickHouse writer for `sensor_trace` (`fab_ingest/clickhouse_sink.py`): batching, retry, dead-letter, tenant-filtered    reader, per-tenant row-policy DDL. Tested against a fake client only
- [x] **Run the live ClickHouse test**: passed against a real ClickHouse 25.8.9.20 server (`test_clickhouse_live.py`,          `WL_CH_LIVE_URL=... pytest services/fab-ingest -k live`): 50 rows written, each tenant user sees only its own rows (30 /     20), an explicit `tenant_id` of the other tenant returns 0, `read_trace` is tenant-scoped, and the read-only user cannot     insert. Row policy verified. Needs `CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1` (or a writable `local_directory` access store)   on the server
- [x] Dagster assets (`fab_analytics/dagster_defs.py`, extra `orch`): topics -> ClickHouse, wafer table, SPC flags,            excursion hypotheses, SOP -> Qdrant, plus an asset check
- [x] Row-level security on fab child tables: migration `0003_fab_child_rls.py` (equipment, process_step, lot, spc_chart,      excursion via `fab`; wafer via `lot`; track_event, measurement, wafer_map via `wafer`), USING + WITH CHECK, tested against   a real Postgres 16 (`data/test_fab_rls.py`: own rows only, cross-tenant insert rejected, fails closed with no tenant set).   Migration `0004_force_rls_app_role.py` sets FORCE ROW LEVEL SECURITY on all 12 tenant tables (the owner is now subject to    the policies) and creates the non-owner `wl_app` role (NOLOGIN, NOBYPASSRLS, DML on the RLS tables only;                     `infra/k3s/migrate.sh` enables login from `APP_PASSWORD`). `data/rls_guard.py` `assert_rls_enforced(conn)` refuses a         superuser, BYPASSRLS, or unforced-owner connection at startup, and `bind_tenant` sets `app.tenant_id` per transaction;       both are tested on real Postgres 16. `tools/fab_pilot/persist.connect` calls the guard (`tools/fab_pilot/test_pilot.py`);    `apps/api` has no DB connection yet, so wire it in when the API opens its pool. Tables without RLS (design, flow_run, ...)   are not granted to `wl_app`. Join-based policies on `measurement` will be slow at volume: denormalise `fab_id` onto it if    that shows up in profiles. ClickHouse `sensor_trace` has its own row policies
