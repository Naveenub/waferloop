# Raft snapshot job (infra/openbao/snapshot.yaml): take a snapshot, nothing else. No secrets, no transit, no restore.
path "sys/storage/raft/snapshot" { capabilities = ["read"] }
