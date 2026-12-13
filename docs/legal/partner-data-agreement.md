# Partner data agreement: terms to settle before real data (P6)

Template only. These are business and legal decisions, not made in this repo. Fill in, have the partner sign, then pass the agreement id as `--agreement-ref` (recorded in the report; `analyze` refuses to run without it).

| Term | Decision | Enforced in code |
|---|---|---|
| Access mode | Read-only export of `track.csv` / `metrology.csv`; no equipment connection, no write path. Delivery channel: _TBD_ | Intake opens files read-only and hashes them before/after (`fab_ingest/partner.py`) |
| Tenant id | UUID issued for this partner: _TBD_ | `--tenant-id`; RLS binds every DB transaction to it (migrations 0003/0004) |
| Retention | Raw export kept _TBD_ days; derived excursions/reports kept _TBD_; deletion owner: _TBD_ | No: manual until a purge job exists |
| Air-gap | Analysis host has no outbound network (yes/no): _TBD_. If yes, export arrives by approved media and `--persist` targets a DB inside the enclave | Pilot needs no network except the optional Postgres |
| Human decision | A named partner engineer vets the baseline and confirms the root cause | `--baseline-vetted-by`, `confirm --user` |
| Agreement id | _TBD_ | `--agreement-ref` |
