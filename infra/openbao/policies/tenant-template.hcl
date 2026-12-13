# Per-tenant policy. `__SLUG__` is replaced by tools/openbao/render (same slug rules as tools/tenancy/provision.py).
# Paths match provision.key_refs: transit/keys/wl-tenant-<slug> and secret/data/wl/tenants/<slug>/*.
path "transit/encrypt/wl-tenant-__SLUG__" { capabilities = ["update"] }
path "transit/decrypt/wl-tenant-__SLUG__" { capabilities = ["update"] }
path "secret/data/wl/tenants/__SLUG__/*"  { capabilities = ["read"] }
path "secret/metadata/wl/tenants/__SLUG__/*" { capabilities = ["list", "read"] }
