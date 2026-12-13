# External Secrets Operator: read tenant and platform secrets, never write, never touch transit or sys.
path "secret/data/wl/*"     { capabilities = ["read"] }
path "secret/metadata/wl/*" { capabilities = ["list", "read"] }
