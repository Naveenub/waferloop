# P6 checklist: fab pilot (blueprint section 2)

Exit: partner data ingested, one excursion root-caused with human confirmation.
**Not met: no real partner exists yet.** Everything below is tested on partner-shaped CSVs generated
from the simulator, which proves the path, not the result.

## Done and verified
- [x] Read-only intake (`fab_ingest/partner.py`): `track.csv` + `metrology.csv` -> the P3 typed records.
  Files are only opened for reading and hashed before and after (changed mid-read -> error). Bad rows
  go to `rejected`, never dropped; naive timestamps are rejected unless `tz` is configured; header
  names map through `PartnerConfig.columns`; equipment whose ids share a 4-char tool label are refused
  (`build_wafer_table` would merge them).
- [x] Pilot run (`tools/fab_pilot/run_pilot.py`, `make fab-pilot ARGS="analyze ..."`): ingest -> wafer
  table -> SPC -> commonality hypotheses. Aborts above 5% rejected rows. The report carries input
  sha256s, reject samples, baseline and flag settings. Never overwrites an existing report.
- [x] Human gate: `confirm` needs a named user and a hypothesis rank (or `--reject`); a decided
  excursion cannot be re-confirmed. The excursion stays `hypotheses_ready` until then.

## Open (needs the partner)
- [ ] **Map the partner export**: real exports will differ (wide metrology, rework visits give duplicate
  wafer/step rows and abort the run, per-site rows are averaged, timezone). Supply `--columns` and a
  `--tz`; extend `partner.py` for anything the map cannot express.
- [ ] **Vet the baseline**: the first `--baseline-n` wafers are assumed in control. A partner engineer
  must confirm that window before limits are trusted.
- [ ] **Run on partner data, confirm one excursion with a partner engineer**, and paste the report
  (hypothesis, p-adjusted, who confirmed) here. That closes P6.
- [ ] Data agreement and access: partner-side read-only export (no equipment connection, no write
  path), tenant id for the partner, retention and air-gap terms. Not decided in this repo.
- [ ] Persist excursions to the `excursion` table (RLS from migration 0003); the pilot writes JSON only.
