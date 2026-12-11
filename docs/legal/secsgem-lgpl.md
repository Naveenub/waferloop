# secsgem (LGPL-2.1): how Waferloop uses it, and what counsel must confirm

`secsgem` (SECS/GEM + HSMS, Benjamin Parzella) is licensed **LGPL-2.1-or-later**. Waferloop's own
code is proprietary (see `LICENSE`). Using an LGPL library from proprietary code is permitted when
the library stays replaceable and its terms travel with any distribution. This file records the
design that keeps that true, and the questions only counsel can close. It is engineering notes,
not legal advice.

## What the repository guarantees (enforced by `make licence-check`)

| Rule | Why it matters under LGPL-2.1 |
|---|---|
| `secsgem` is never vendored, copied or patched in this repo | no derivative of the library is created; we stay a "work that uses the Library" |
| It is imported in exactly one module, `fab_ingest/hsms.py` | the dependency boundary is one file, easy to replace or remove |
| It is an optional extra (`pip install waferloop[secs]`), never in core `dependencies` | the default install does not pull it in |
| No image or infra file installs it (`images/`, `infra/`) | we do not redistribute it inside a Waferloop image |
| `THIRD_PARTY_NOTICES.md` carries its licence and project URL | notice obligation |
| No bundled secsgem means a user can swap the library by installing another version | section 6 relinking/replacement requirement is met by ordinary dynamic import |

TLS and the data dictionary are implemented in Waferloop code (`fab_ingest/tls.py`,
`fab_ingest/dictionary.py`) around secsgem's public API, with no changes to the library.

## Before we ship secsgem inside anything (image, installer, SaaS artifact handed to a customer)

Counsel must decide, and this file must then say so (review packet: `secsgem-counsel-request.md`):

1. Is distributing a container image that contains secsgem alongside proprietary code acceptable,
   and which LGPL-2.1 section 6 option applies (written offer for source vs. shipping the source)?
2. Does our licence for the proprietary parts avoid forbidding reverse engineering for debugging
   modifications to the library (LGPL-2.1 section 6 requires permitting it)?
3. Is hosted/SaaS use (no distribution to the customer) outside the distribution trigger for our
   deployment model?
4. Should we instead replace secsgem with a permissively licensed or in-house HSMS stack? The
   single-module boundary makes that a bounded task.

Engineering status on question 2: `LICENSE` section 2(b) used to forbid reverse engineering with no
exception for third-party libraries. It now permits it to the extent needed to debug your own
modifications of a library the Software uses under a licence that requires that right, and section 3
names secsgem. Engineering drafted this wording; counsel has not reviewed it and must confirm it is
enough (or replace it) before it counts as an answer.

Until a person signs below, the gate warns, and `make licence-check REQUIRE_SIGNOFF=1` (use it in
the release pipeline) fails.

Counsel sign-off: PENDING
