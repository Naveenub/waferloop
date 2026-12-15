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

## KLayout
- Purpose: renders GDS artifacts to PNG for the P7 layout viewer (`services/viewer/klayout_render.py`, run by `apps/api/viewers.py`)
- Project: https://www.klayout.de
- Licence: GNU General Public License v2.0 or later (GPL-2.0+)
- Use: started as a separate process (`klayout -b -r`) with its parameters in the environment; never imported or linked into waferloop code
- Notes: the pip `klayout` module is used only by one test, which also runs the script as a separate process

## Surfer
- Purpose: waveform viewer for `.vcd/.fst/.ghw` artifacts in the P7 web UI
- Project: https://surfer-project.org
- Licence: European Union Public Licence 1.2 (EUPL-1.2)
- Use: an unmodified web build, unpacked by `tools/viewers/fetch_surfer.sh` (pinned URL and SHA-256), served as separate static files under `/viewers/surfer/`; not bundled in this repository
- Notes: have counsel confirm before distributing a bundle that includes it

## Next.js, React (apps/web)
- Purpose: the web UI. Licence: MIT. Versions are pinned in `apps/web/package-lock.json`; the UI is built to static files and has no server runtime.
