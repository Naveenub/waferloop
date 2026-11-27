# P3 checklist: fab plane (blueprint section 2)

Exit: public datasets (SECOM, WM-811K) plus a simulated SECS/GEM line demo.

- [x] Ingestion: `services/fab-ingest` typed records per Kafka topic, SECS/GEM S6F11/S6F1 decoder, validation with dead-letter, `MemorySink` / `KafkaSink` (JSON; Avro + Apicurio is P5)
- [x] Simulated line with injectable chamber fault (`fab_ingest/sim.py`) and **real SECS/GEM over HSMS/TCP** (`fab_ingest/hsms.py`, extra `secs`): each simulated tool is its own passive HSMS endpoint (S6F11 event reports, S6F1 trace data), the host connects actively to every tool and feeds the same decoder. `make fab-demo-hsms` runs the whole demo over it; the tests assert identical records vs the in-process path
- [ ] HSMS against a real tool or a vendor simulator: the CEID/RPTID/TRID/variable layout in `hsms.py` is a convention to be mapped to the tool's real data dictionary (S1F3/S2F33/S2F35 report setup is not implemented), timestamps ride in a Clock variable, no TLS, no reconnect/back-pressure tuning. secsgem is LGPL-2.1: keep it a separate imported library and have counsel confirm before bundling
- [x] SPC: limits, Western Electric 1-4, Nelson 5-6, CUSUM shift start (`fab_analytics/spc.py`)
- [x] FDC: PCA T2/Q with variable contributions (`fab_analytics/fdc.py`)
- [x] Wafer-map classifier: spatial features + RandomForest (`fab_analytics/wafermap.py`) and a timm CNN behind the same interface (`wafermap_cnn.py`, extra `cnn`; `wafermap.make_classifier("rf" | "cnn")`, `make fab-eval ARGS="--wm811k-npz wm811k.npz --wm811k-model cnn"`). Both score 100% on the synthetic maps, so synthetic data cannot tell them apart; the CNN has not been run on real WM-811K
- [x] Digital twin: SimPy line model, FIFO vs priority dispatch what-if (`fab_analytics/twin.py`)
- [x] Copilots (tool layers): excursion commonality RCA + human confirmation gate, yield-loss attribution with bootstrap CI, SOP retrieval that refuses without a source
- [x] MCP fab server, read-only, default-deny policy hook (`mcp/fab`)
- [x] Eval gates in CI: synthetic wafer-map accuracy, excursion injection detect / top-1 / false-alarm (`make fab-eval`)
- [x] Demo: `make fab-demo`
- [x] Migration 0002: `track_event.chamber`
- [x] Real-data paths built and tested on files in the real formats (SECOM-shaped text files; WM-811K-shaped pickle -> npz -> eval). No result on the real datasets yet: UCI, Kaggle, OpenML and Hugging Face are unreachable from the CI/dev sandbox
- [ ] **Run SECOM** (download `secom.zip` from UCI dataset 179, unzip): `make fab-eval ARGS="--secom-data secom.data --secom-labels secom_labels.data"`. Reports AUC for Q and T2 (train: earliest 60% of passing wafers; score: latest 40%)
- [ ] **Run WM-811K** (Kaggle `LSWMD.pkl`): `python -m fab_ingest.loaders_cli LSWMD.pkl wm811k.npz --trusted` once in a throwaway sandbox (the only step that unpickles), then `make fab-eval ARGS="--wm811k-npz wm811k.npz"`. Reports accuracy, macro-F1, per-class recall. Paste both results here, then set gates from them
- [x] LangGraph graphs for fab_analyst / yield_copilot / sop_copilot calling `mcp/fab` (`agents/fab_agents`): per-agent tool policy, read-only, LLM text verified against tool evidence (unknown citation, missing citation or unsupported number -> deterministic template). Not yet run against a real model through the gateway: tests use fake LLMs
- [x] Qdrant retriever behind the `SopRetriever` protocol (`sop_qdrant.py`, per-tenant collections, idempotent re-ingest, refusal gate, optional bge-reranker). Tested on in-memory Qdrant with the hash embedder; `Bgem3Embedder` is untested here (model download blocked)
- [ ] **Calibrate `min_score`** (default 0.35 is a guess): write >=50 answerable and >=50 unanswerable questions, then `python -m eval.sop_calibrate --sop-dir sops/ --questions q.jsonl --model <bge-m3 dir>`; it prints the threshold, recall, false-answer rate and a sweep (exits 2 if there are too few questions). Tool is tested with the hash embedder only; the sandbox cannot download bge-m3
- [x] ClickHouse writer for `sensor_trace` (`fab_ingest/clickhouse_sink.py`): batching, retry, dead-letter, tenant-filtered reader, per-tenant row-policy DDL. Tested against a fake client only
- [ ] **Run the live ClickHouse test**: `test_clickhouse_live.py` (docker command in its docstring; `WL_CH_LIVE_URL=... pytest services/fab-ingest -k live`). Written but never run: the sandbox would not run a ClickHouse server
- [x] Dagster assets (`fab_analytics/dagster_defs.py`, extra `orch`): topics -> ClickHouse, wafer table, SPC flags, excursion hypotheses, SOP -> Qdrant, plus an asset check
- [ ] Row-level security on fab child tables (v0 covers `fab` only)
