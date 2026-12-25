waferloop is proprietary ([`LICENSE`](LICENSE)). It uses, runs or refers to third-party software, models, data and
services that stay under their own licenses. This file lists them, says how waferloop uses each one, and records the ones
with copyleft or unusual terms, because those decide how waferloop may be built, shipped and combined.

- **Source of the licenses below:** the upstream `LICENSE`/`COPYING` file or source headers, or the package metadata          (`pip install --report`, `package-lock.json`), read on 2026-12-16. Licenses can differ by version: check the version you    actually ship. A release must attach the SBOM (`make sbom IMAGE=<ref>`), which is the authoritative list.
- **Rule for copyleft tools:** GPL, LGPL, AGPL and MPL components run as separate processes or containers, are imported       unmodified as installed libraries, or are served as separate files. They are never vendored, patched or linked into         waferloop code. See [`README.md`](README.md#license-hygiene) and [`CONTRIBUTING.md`](CONTRIBUTING.md).
- **Not legal advice.** Engineering compiled this list. Counsel has not reviewed it. Open items are marked **Pending** and    collected in [Open items](#open-items).

## Components with copyleft or special terms

### secsgem
- Purpose: SECS/GEM and HSMS protocol stack used by `services/fab-ingest/fab_ingest/hsms.py`
- Project: https://github.com/bparzella/secsgem
- Licence: GNU Lesser General Public License v2.1 or later (LGPL-2.1+)
- Use: optional extra `secs`, imported unmodified as an installed library; not vendored or bundled
- Replacing it: install a different secsgem version, or change only `fab_ingest/hsms.py`
- Notes for counsel: `docs/legal/secsgem-lgpl.md` (sign-off **Pending**)

The full licence text ships with the library (`pip download secsgem`, file `COPYING`/licence metadata) and must accompany any distribution that includes it.

### psycopg (psycopg, psycopg-binary, psycopg-pool)
- Purpose: PostgreSQL driver for the API, the audit shipper, the LangGraph checkpointer, the fab pilot and the DR drill       (extras `data`, `flow` and `audit`)
- Project: https://www.psycopg.org
- Licence: GNU Lesser General Public License v3.0 only (LGPL-3.0-only), from the package metadata of psycopg 3.3.10 (the      `audit-ship` image pins 3.2.3). `psycopg-binary` also bundles compiled libraries (libpq under the PostgreSQL license,       OpenSSL).
- Use: a normal `pip install`, imported unmodified, never vendored. **It is installed inside a waferloop image:**             `images/audit-ship.Dockerfile` runs `pip install "psycopg[binary]==3.2.3"`, and that image is in                            `infra/airgap/manifest.yaml`, so it would travel in an air-gap bundle.
- Notes: unlike secsgem, `make licence-check` does not gate psycopg. **Pending:** counsel should confirm what LGPL-3.0        requires when that image or bundle is given to a customer (licence text and notices with the image, the ability to          replace the library, and the effect of `LICENSE` section 2(b) on reverse engineering for debugging modifications).

### KLayout
- Purpose: renders GDS artifacts to PNG for the P7 layout viewer (`services/viewer/klayout_render.py`, run by                 `apps/api/viewers.py`), and runs inside LibreLane's own signoff steps in the tool image
- Project: https://www.klayout.de
- Licence: GNU General Public License v2.0 or later (GPL-2.0+) per the source headers; the repository's `LICENSE` file        holds the GPL-3.0 text
- Use: started as a separate process (`klayout -b -r`) with its parameters in the environment; never imported or linked       into waferloop code
- Notes: the pip `klayout` module is used only by one test, which also runs the script as a separate process

### Surfer
- Purpose: waveform viewer for `.vcd/.fst/.ghw` artifacts in the P7 web UI
- Project: https://surfer-project.org
- Licence: European Union Public Licence 1.2 (EUPL-1.2)
- Use: an unmodified web build, unpacked by `tools/viewers/fetch_surfer.sh` (pinned URL and SHA-256), served as separate static files under `/viewers/surfer/`; not bundled in this repository
- Notes: have counsel confirm before distributing a bundle that includes it

### Next.js, React (apps/web)
- Purpose: the web UI. Licence: MIT. Versions are pinned in `apps/web/package-lock.json`; the UI is built to static files     and has no server runtime.
- The lock file also lists `sharp` and its platform packages (LGPL-3.0-or-later libvips builds, plus Apache-2.0 and MIT       parts) as optional dependencies of Next.js, and `caniuse-lite` (CC-BY-4.0 browser data, build time only). The static        export (`output: "export"`) does not ship them.

### EDA tools with GPL, LGPL or AGPL terms (run in the tool container, one process per step)
| Tool | Used for | Licence |
|---|---|---|
| OpenSTA | static timing | GPL-3.0 (upstream `LICENSE`) |
| Netgen | LVS | GPL (the upstream `Copying` file is the GPL version 1 text) |
| Xschem | schematic netlisting | GPL-2.0-or-later |
| Verilator | lint, simulation and coverage | LGPL-3.0-only OR Artistic-2.0 |
| Xyce | candidate analog simulator (named in the tool inventory, not installed in the image) | GPL-3.0 |

### Services with copyleft or source-available terms (separate containers in the dev cluster)
| Service | Used for | Licence |
|---|---|---|
| Grafana 11.3.0 | dashboards (`infra/k3s/observability.yaml`) | AGPL-3.0 |
| OpenBao 2.1.0 | secrets (`infra/k3s/openbao.yaml`, `infra/openbao`) | MPL-2.0 |
| LiteLLM `main-v1.55.3` | model gateway | MIT, except the `enterprise/` directory, which has its own license. waferloop uses the open-source gateway only |
| Langfuse 2 | LLM observability | MIT, except the `ee/` directories. waferloop uses the open-source parts only |
| BusyBox 1.36.1 | helper image in the air-gap manifest | GPL-2.0-only |

Loki and Tempo (AGPL-3.0) are named in the target architecture but are not deployed.

### Python packages with weak-copyleft, proprietary or unusual terms
Resolved from the `pyproject.toml` extras on 2026-12-16 (174 packages, all extras). Everything else resolved under permissive licenses (MIT, BSD, Apache-2.0, ISC, PSF).

| Package | Pulled in by | Licence |
|---|---|---|
| certifi | httpx, clickhouse-connect, requests and others | MPL-2.0 |
| tqdm | Dagster, sentence-transformers, transformers | MPL-2.0 AND MIT |
| meteorjson | langgraph and langgraph-checkpoint-postgres | MPL-2.0 AND (Apache-2.0 OR MIT) |
| hypothesis | `dev` extra, tests only | MPL-2.0 |
| pathspec | `dev` extra (mypy), tests only | MPL-2.0 |
| nvidia-* CUDA wheels and `cuda-toolkit` | PyTorch on Linux (`cnn` and `vec` extras) | NVIDIA proprietary license (`LicenseRef-NVIDIA-Proprietary`) |

The NVIDIA CUDA wheels are pulled only by the default Linux build of PyTorch. CI installs the CPU wheel first
(`--index-url https://download.pytorch.org/whl/cpu`), which does not use them. Read NVIDIA's terms before putting a CUDA
build of PyTorch in a bundle or image.

## Other components, by role

### EDA tools in the tool image (`images/tools-sky130.Dockerfile`)
The image is built from LibreLane 3.0.17's Nix closure plus apt, so every package in it keeps its own license; the image
SBOM is the full list.

| Component | Licence |
|---|---|
| LibreLane 3.0.17 | Apache-2.0 |
| Yosys 0.62 | ISC |
| OpenROAD | BSD-3-Clause |
| Magic 8.3.623 | permissive notice of the Regents of the University of California |
| SymbiYosys (sby) | ISC |
| Boolector, Z3 | MIT |
| Yices 2 | BSD-3-Clause |
| ngspice 42 | Modified BSD for the core; some parts under LGPL-2, MPL-2.0 and GPL-2+ (see upstream `COPYING`) |
| OpenRAM 1.2.50 | BSD-3-Clause |
| Nix | LGPL-2.1 (build-time installer; its store holds the tools above) |

### Process design kits and cell libraries
SKY130 (`google/skywater-pdk`, installed through open_pdks and `ciel`), GF180MCU and IHP SG13G2 (`IHP-Open-PDK`) are published under Apache-2.0. Each PDK's own license and notices apply and must be read before redistribution; the pinned revisions are in `images/tools.lock.env`. The SRAM cells (`vlsida/sky130_fd_bd_sram`) and the `sky130_fd_sc_hd` latch files keep the license of their repositories.

### Services in the dev cluster and the target architecture
| Component | Licence |
|---|---|
| PostgreSQL 16.4 | PostgreSQL License |
| Qdrant 1.12.4 | Apache-2.0 |
| Temporal (server 1.25.2, UI 2.31.2) | MIT |
| SeaweedFS 4.07 | Apache-2.0 |
| Prometheus 2.55.0, Alertmanager 0.27.0 | Apache-2.0 |
| Keycloak 26.0.7 | Apache-2.0 |
| OpenFGA 1.8.4 | Apache-2.0 |
| Open Policy Agent 1.4.2 | Apache-2.0 |
| Apicurio Registry 3.0.6 | Apache-2.0 |
| vLLM 0.10.2 (serving manifest) | Apache-2.0 |
| k3s 1.30.5, CloudNativePG | Apache-2.0 |
| rclone 1.67.0 | MIT |
| AWS CLI 2.44.8 | Apache-2.0 |
| curl 8.10.1 | curl license (MIT-style) |
| `python:3.12.7-slim` | Python Software Foundation License for Python; Debian packages under their own licenses |

### CI and release tooling
GitHub Actions used by `.github/workflows`, Trivy, Syft and cosign (Apache-2.0), gVisor and Kata (Apache-2.0), k3d (MIT) and
kubeconform (Apache-2.0). These run in CI and are not distributed with waferloop.

### Python libraries (selected)
Direct dependencies from `pyproject.toml`, all under permissive licenses unless listed above: pydantic, FastAPI, uvicorn,
httpx, SQLAlchemy, Alembic, PyJWT, cryptography, boto3, PyYAML, numpy, scipy, pandas, scikit-learn, SimPy, PyTorch, timm,
sentence-transformers, qdrant-client, clickhouse-connect, confluent-kafka, fastavro, Dagster, temporalio, LangGraph,
prometheus-client, the MCP SDK, and (development only) pytest, ruff and mypy.

### Models
Recorded in `infra/airgap/manifest.yaml` as the model cards state them: Qwen3-Coder-30B-A3B-Instruct (Apache-2.0), bge-m3
(MIT) an bge-reranker-v2-m3 (Apache-2.0). **Pending:** none has had its license and acceptable-use terms reviewed
(`review: null`), and the air-gap build refuses a model without that review. Models are not part of this repository.

### Benchmark sources and datasets (fetched, never committed)
- VerilogEval (`NVlabs/verilog-eval`) and RTLLM (`hkust-zhiyao/RTLLM`): MIT, at the revisions pinned in `eval/suites`.
- RTL benchmark blocks (ibex, PicoRV32 and others): fetched from upstream at pinned revisions; each block's license is
  recorded in its `license:` field in `eval/suites/*.yaml`.
- SECOM (UCI) and WM-811K (Kaggle `LSWMD.pkl`): not distributed here. Read the terms where you download them.
- Standards excerpts for the spec agent: none are bundled; supply only text you are licensed to use
  (`docs/standards/README.md`).

## Open items

| Item | Where it is tracked |
|---|---|
| Counsel sign-off on secsgem (LGPL-2.1) and on `LICENSE` section 2(b) | `docs/legal/secsgem-lgpl.md`, `docs/legal/secsgem-counsel-request.md` |
| LGPL-3.0 psycopg inside the `audit-ship` image and the air-gap bundle | this file; not yet in the licence gate |
| EUPL-1.2 Surfer in a distributed bundle | this file |
| Model licenses and acceptable-use review | `infra/airgap/manifest.yaml` |
| NVIDIA CUDA wheels, if a CUDA build of PyTorch is ever shipped | this file |
| Licenses of everything in the tool image | the image SBOM (`make sbom`), after the first image build |
