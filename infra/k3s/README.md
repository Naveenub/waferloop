# k3s dev cluster

Postgres, SeaweedFS (S3), Qdrant, Temporal, Langfuse, Prometheus and Grafana on k3s (via k3d).
Dev only: credentials in `secrets-dev.yaml` are throwaway; real environments use OpenBao.

    make cluster-up      # k3d cluster (k3s v1.30, traefik disabled)
    make infra-apply     # kubectl apply -k infra/k3s, waits for rollouts
    make db-migrate      # alembic upgrade head via temporary port-forward
    make infra-smoke     # in-cluster health checks
    make infra-validate  # offline schema check (also runs in CI)

| Namespace | Services |
| --- | --- |
| wl-data | postgres (db `waferloop`, plus `temporal`, `temporal_visibility`, `langfuse`), seaweedfs-s3:8333, qdrant:6333/6334 |
| wl-workflow | temporal:7233 (namespace `waferloop`), temporal-ui:8080 |
| wl-obs | langfuse:3000, prometheus:9090, grafana:3000 |

Buckets created by a Job: `waferloop-artifacts`, `waferloop-logs`, `langfuse-events`.
UIs: `kubectl -n wl-obs port-forward svc/grafana 3001:3000` (admin / waferloop-dev), same pattern for Temporal UI and Langfuse.

## Known limits
- Langfuse is v2 (Postgres only). v3 needs ClickHouse, Redis and a worker.
- Loki and Tempo are not deployed yet; Grafana has Prometheus and Postgres datasources only.
- Single replicas, no backups. HA and CloudNativePG/pgBackRest belong to P5.
- Image tags are pinned by hand and were not pulled during authoring; confirm on first `infra-apply`.
- Grafana is AGPL: it runs as its own container and is never linked into our code.
