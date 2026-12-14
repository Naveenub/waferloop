# P6 checklist: fab pilot (blueprint section 2)

Exit: partner data ingested, one excursion root-caused with human confirmation.
**Not met: no real partner exists yet.** Everything below is tested on partner-shaped CSVs generated from the simulator, which proves the path, not the result.

## Done and verified
- [x] Read-only intake (`fab_ingest/partner.py`): `track.csv` + `metrology.csv` -> the P3 typed records. Files are only       opened for reading and hashed before and after (changed mid-read -> error). Bad rows go to `rejected`, never dropped;       naive timestamps are rejected unless `tz` is configured; header names map through `PartnerConfig.columns`; equipment        whose ids share a 4-char tool label are refused (`build_wafer_table` would merge them).
- [x] Pilot run (`tools/fab_pilot/run_pilot.py`, `make fab-pilot ARGS="analyze ..."`): ingest -> wafer table -> SPC ->        commonality hypotheses. Aborts above 5% rejected rows. The report carries input sha256s, reject samples, baseline and       flag settings. Never overwrites an existing report.
- [x] Human gate: `confirm` needs a named user and a hypothesis rank (or `--reject`); a decided excursion cannot be
  re-confirmed. The excursion stays `hypotheses_ready` until then.
- [x] Persistence (`tools/fab_pilot/persist.py`, `--persist`): excursion inserted into the `excursion` table as `wl_app`      under RLS (tenant bound per transaction, non-bypass connection enforced). Insert-only; `confirm --persist --tenant-id`      records the human decision once, only on a `hypotheses_ready` row. Tested with a fake connection; not yet run against       live Postgres.

## Open (needs the partner)
- [ ] **Map the partner export**: wide metrology (`--wide`/`--units`, site column optional), rework visits (last visit        kept, earlier ones listed under `superseded` in the report), non-ISO timestamps (`--ts-format`) and DST-ambiguous local     times (rejected) are handled. Per-site rows are averaged per wafer at one metrology step (`--metro-step`, required when     the param is read at several; a re-read site counts once, latest wins), and local-time exports crossing a DST change are    normalised to UTC. Still unverified on a real file. Supply `--columns` and a `--tz`.
- [x] **Vet the baseline** (enforced in code; the vetting itself still needs the partner): the first `--baseline-n` wafers    are assumed in control, and a partner engineer must confirm that window before limits are trusted. `analyze` always         requires `--baseline-vetted-by NAME` (blank or placeholder names such as TBD are refused), even when the automatic screen   (3-sigma outlier, first-vs-second-half drift) is clean; the screen findings, window and vetter are recorded under           `baseline` in the report. `confirm` refuses a report whose baseline is not `vetted_by_human`. Still to do with a real       partner: the engineer reviews the actual window.
- [ ] **Run on partner data, confirm one excursion with a partner engineer**, and paste the report (hypothesis, p-adjusted,   who confirmed) here. That closes P6.
- [ ] Data agreement and access: partner-side read-only export (no equipment connection, no write path), tenant id for the    partner, retention and air-gap terms. Not decided in this repo: terms to settle are listed in
  `docs/legal/partner-data-agreement.md`; the signed agreement's id is recorded via `--agreement-ref`; `analyze` refuses to   run without a real id (blank or placeholder values such as TBD are rejected). Still open: find the partner and get the      agreement signed.
