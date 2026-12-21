# Air-gapped install

P5 exit: an air-gapped install in under one day. **Not met until a clean install has been timed on a real host** (table at 
the end). The tooling, the manifest and the gates are in place and tested against fakes; no bundle has been built, because 
the image digests and licence reviews are not filled in.

## What is in the bundle (`infra/airgap/manifest.yaml`)

| Kind | Contents | Pin | Gate |
|---|---|---|---|
| image | registry images (k3s workloads, `curlimages/curl` for `smoke.sh`, vLLM) | manifest digest; `save` pulls `repo@digest` | `build` refuses `digest: null` |
| image (local) | the tool image (`images/tools.lock.env` `IMAGE_TAG`, Docker) and `audit-ship` (k3s) | image ID at `make airgap-pin`; `save` refuses another build | same |
| model | Qwen3-Coder-30B-A3B-Instruct, bge-m3, bge-reranker-v2-m3 | 40-hex repo revision | `build` refuses no revision |
| licence | each model's LICENSE, copied from the pinned snapshot | sha256 in `bundle.json` | `save` refuses a snapshot without one |
| wheels | the `data` extra (alembic, psycopg, sqlalchemy) for the offline migration | sha256 | none |
| source | `git archive HEAD`: manifests, migrations, `THIRD_PARTY_NOTICES.md` | sha256 | none |

Licence gate for models, enforced by `build` (also with `--allow-unpinned`): the SPDX id must be in `LICENCE_ALLOW` 
(`tools/airgap/bundle.py`: Apache-2.0, MIT, BSD-2/3-Clause), and a release additionally needs `review: <name> on <date>` in 
the manifest entry, meaning someone read that revision's licence **and its acceptable-use terms** (README, License hygiene). 
The ids in the manifest are what the model cards state; they are not trusted until that line is filled in. A model under 
any other licence (Llama, Gemma, OpenRAIL, CC-BY-NC) needs a reviewed edit of `LICENCE_ALLOW` first.

## Build (connected host)

```
make airgap-pin                 # builds our images, fills every `digest: null`; review and commit
# read each model's licence and AUP at its pinned revision, fill in `review:`, commit
make airgap-save                # pulls by digest, snapshots models at their revision, pip download, git archive
make airgap-build               # prints "root sha256 (record this out of band)"
```
`airgap-save` and `airgap-build` stop first on `make airgap-release-check`. Record the root hash in the signed release note; 
it is the only thing that anchors the bundle (pen test PT-05).

## Install (air-gapped host)

Host needs: k3s (single node), kubectl, bash, Python 3.12 with PyYAML, Docker (tool image), the release checkout, the 
bundle, and a production secrets file. Nothing is fetched.

Serving also needs an NVIDIA GPU, its driver and container toolkit, the NVIDIA device plugin (not in the bundle) and
`nvidia` as the default container runtime. Set `VLLM_BASE_URL` to `http://vllm.wl-workflow.svc:8000/v1` in the
secrets file. Without a GPU, pass `SERVE=0`; that run does not time model serving (`served: false` in the report).

The secrets file must define every Secret that `infra/k3s/secrets-dev.yaml` defines (same namespace, name and keys) with 
different values; the installer refuses a missing key or an unchanged dev value, and replaces `secrets-dev.yaml` in the 
extracted copy of the kustomization. Real environments feed these from OpenBao.

```
make airgap-install ROOT=<sha256 from the release note> SECRETS=/path/prod-secrets.yaml
```
It verifies the bundle against `ROOT` first and runs nothing else if that fails. Steps and what they check are listed in 
`tools/airgap/install.py`. The report (`install-report.json`, never overwritten) holds per-step seconds, the total, and 
`within_budget` against 24 h. Exit 1 means a step failed or the budget was exceeded.

## Not covered yet

- Multi-node k3s: images are imported on the host running the installer only.
- The wheelhouse is built on the connected host: same CPU architecture and Python 3.12 as the target.
- `psql`, `alembic` run from the host; `migrate.sh` port-forwards to the in-cluster Postgres.

## Timed clean install

| Date | Host (CPU / RAM / disk) | Bundle size | Total | verify | images | models | apply | smoke | Within 24 h |
|---|---|---|---|---|---|---|---|---|---|
| not run | | | | | | | | | |

Paste `install-report.json` here after the first run on a clean host. Until a row exists, the P5 air-gap exit is not met.
