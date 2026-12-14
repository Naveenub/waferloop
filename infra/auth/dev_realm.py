"""DEV ONLY: patch the committed Keycloak realm so it works over in-cluster HTTP and has a test user.

Run by the `dev-realm` init container of infra/k3s/identity.yaml: dev_realm.py SRC DST. The committed realm stays strict 
(sslRequired=all, no password grant, no users). The user id equals the username so the token `sub` matches the OpenFGA dev 
tuples (`user:dev-engineer`, tenant `acme`).
"""

import json
import sys

DEV_SECRET = "waferloop-dev-secret"  # throwaway, like infra/k3s/secrets-dev.yaml
DEV_PASSWORD = "waferloop-dev"


def patch(realm: dict) -> dict:
    realm["sslRequired"] = "external"  # TLS is still required from public addresses
    client = next(c for c in realm["clients"] if c["clientId"] == "waferloop-api")
    client["redirectUris"] = [
        "http://localhost:8000/*" if u == "https://REPLACE-ME/*" else u
        for u in client["redirectUris"]
    ]
    client["directAccessGrantsEnabled"] = True  # password grant, so smoke.sh can get a token
    client["secret"] = DEV_SECRET
    web = next(c for c in realm["clients"] if c["clientId"] == "waferloop-web")
    web["redirectUris"] = [
        u.replace("https://REPLACE-ME", "http://localhost:8000") for u in web["redirectUris"]
    ]
    web["webOrigins"] = [
        u.replace("https://REPLACE-ME", "http://localhost:8000") for u in web["webOrigins"]
    ]
    web["attributes"] = {
        k: v.replace("https://REPLACE-ME", "http://localhost:8000")
        for k, v in web["attributes"].items()
    }    
    realm["users"] = [
        {
            "id": "dev-engineer",
            "username": "dev-engineer",
            "enabled": True,
            "emailVerified": True,
            "email": "dev-engineer@waferloop.invalid",
            "firstName": "Dev",
            "lastName": "Engineer",
            "attributes": {"tenant_id": ["acme"]},
            "credentials": [{"type": "password", "value": DEV_PASSWORD, "temporary": False}],
            "realmRoles": ["engineer"],
        }
    ]
    return realm


if __name__ == "__main__":
    src, dst = sys.argv[1:3]
    with open(src) as f, open(dst, "w") as g:
        json.dump(patch(json.load(f)), g)
