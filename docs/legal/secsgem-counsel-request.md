# Counsel review request: secsgem (LGPL-2.1-or-later)

Prepared by engineering. Not legal advice and not a sign-off.

## Facts (checked against the repository and the secsgem 0.3.0 wheel)

- Library: secsgem, https://github.com/bparzella/secsgem. The 0.3.0 wheel declares
  `LGPL-2.1-or-later` and ships the LGPL-2.1 text as `LICENSE`.
- Version: `pyproject.toml` requires `secsgem>=0.3` with no upper bound. Other versions were not checked.
- Use: imported only by `services/fab-ingest/fab_ingest/hsms.py`. It creates `GemHandler` and
  `HsmsSettings` objects and registers callbacks. It does not subclass or patch the library.
- Distribution today: the repository does not vendor it, and nothing in `images/` or `infra/`
  installs it. The `secs` and `all` extras download it; CI installs `all`.
- Our licence: proprietary. `LICENSE` section 2(b) has an engineering-drafted reverse-engineering
  exception; section 3 names secsgem.

## Answers (counsel fills in)

The questions are in `secsgem-lgpl.md`.

1. Container image distribution, and which section 6 option:
2. Is `LICENSE` section 2(b) sufficient (if not, replacement wording):
3. Is hosted/SaaS use outside the distribution trigger:
4. Keep secsgem or replace it:

Conditions or version limits on the approval:

## Recording the decision

After approving, counsel (or someone with their written approval on file) replaces the
`Counsel sign-off: PENDING` line in `secsgem-lgpl.md` with
`Counsel sign-off: APPROVED by <name> on <YYYY-MM-DD>`, then runs
`make licence-check REQUIRE_SIGNOFF=1`.
