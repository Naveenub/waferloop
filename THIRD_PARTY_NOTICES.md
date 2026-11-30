# Third-party notices

## secsgem
- Purpose: SECS/GEM and HSMS protocol stack used by `services/fab-ingest/fab_ingest/hsms.py`
- Project: https://github.com/bparzella/secsgem
- Licence: GNU Lesser General Public License v2.1 or later (LGPL-2.1+)
- Use: optional extra `secs`, imported unmodified as an installed library; not vendored or bundled
- Replacing it: install a different secsgem version, or change only `fab_ingest/hsms.py`
- Notes for counsel: `docs/legal/secsgem-lgpl.md`

The full licence text ships with the library (`pip download secsgem`, file `COPYING`/licence
metadata) and must accompany any distribution that includes it.
