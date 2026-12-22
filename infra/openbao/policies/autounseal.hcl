# Loaded on the UNSEALER (a separate OpenBao, not this cluster). The token behind `openbao-unseal` gets only this policy:
# wrap and unwrap this cluster's root key with one transit key. It cannot read the key itself (no `transit/keys` read of
# material is possible; `read` returns metadata), export it, rotate it with deletion, or touch anything else.
path "transit/encrypt/waferloop-unseal" { capabilities = ["update"] }
path "transit/decrypt/waferloop-unseal" { capabilities = ["update"] }
path "transit/keys/waferloop-unseal"    { capabilities = ["read"] }
