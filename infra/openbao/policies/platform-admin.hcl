# Used by `tenant-apply` in production instead of a root token. Creates keys and writes tenant secrets;
# cannot read them back through transit, change policies, auth methods or the audit devices.
path "transit/keys/wl-tenant-*"    { capabilities = ["create", "update", "read"] }
path "secret/data/wl/tenants/*"    { capabilities = ["create", "update", "read"] }
path "secret/metadata/wl/tenants/*" { capabilities = ["list", "read"] }
path "sys/mounts"                  { capabilities = ["read"] }
