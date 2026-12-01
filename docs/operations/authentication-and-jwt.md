# Authentication And JWT

For a first contact, keep authentication off. Protected modes matter when you want realistic access control between
log publishers, readers, and operators.

## Choosing The Mode

`AUTH_MODE` is required. The backend refuses to start if it is unset or unknown.

| `AUTH_MODE` | Behavior | Use it for |
|---|---|---|
| `none` | Authentication disabled, every request has every role. | Open demos and early onboarding only. |
| `local` | A token signed offline with your private key is required. The backend holds only public keys. | A single lab or organization with no identity provider. |
| `oidc` | An access token from an external OIDC provider is required (for example EGI Check-in). | Deployments inside Narratia or the ECHOES federation. |

`SECRET_KEY` and HS256 tokens are gone. If `SECRET_KEY` is still set, the backend refuses to start so a forgotten
secret is never ignored in silence. See the [identity decision record](../architecture/adr-identity.md) for the
reasoning.

You can check the active mode at any time:

```bash
curl -s http://localhost:5000/auth/mode
```

## Learning Mode (`none`)

The backend behaves as if all roles were available locally. If you are only learning SEGB, set `AUTH_MODE=none` and
continue with the rest of the guides without any token setup. Never use it on a shared or public deployment.

## Local Mode (`local`)

With `local`, tokens are signed with a **private key that never reaches the server**. The backend verifies them with
public keys only, so a leaked server configuration cannot be used to create tokens.

### Create A Key Pair

Run this on the machine that issues tokens, not on the server:

```bash
(
  cd apps/backend/src
  python3 -m tools.generate_jwt keygen --kid 2026-lab --out-dir ~/segb-keys
)
```

This creates `2026-lab.key` (private, readable only by you) and `2026-lab.pub` (public). The `kid` names the key and
travels in every token it signs. Use Ed25519 (the default) unless you need RSA (`--kind rsa`).

Copy only the `.pub` file into the directory the backend reads:

```env
AUTH_MODE=local
SEGB_LOCAL_PUBLIC_KEYS=/keys           # directory of <kid>.pub files, or a JWKS file
SEGB_TOKEN_ISSUER=segb                 # optional, default "segb"
SEGB_TOKEN_AUDIENCE=segb               # optional, default "segb"
```

With Docker Compose, the host directory `SEGB_PUBLIC_KEYS_DIR` (default `./keys`) is mounted read-only at `/keys`.
Restart the backend after changing the keyring. Keys are read at startup.

### Several Keys

Use one key per purpose, for example one for robots, one for demos, one for admins. Give each group of robots its own key: a
robot holds a fixed token and cannot renew it (the private key must stay off it), and a token can last up to 30 days, so
if one leaks, removing its key revokes all the tokens of that group at once. If a private key leaks, delete
its `.pub` file and restart the backend: only tokens signed with that `kid` stop working, and the others stay valid.

To rotate without downtime, create a new key, add its `.pub`, issue new tokens with it, and remove the old `.pub`
when the old tokens have expired.

## Roles

SEGB uses three practical roles:

| Role | Typical use |
|---|---|
| `logger` | robot or service that publishes logs |
| `auditor` | read-only access to reports, graph export, and queries |
| `admin` | operational and maintenance actions |

If you want the exact route matrix, see [API and Roles](../reference/api-and-roles.md).

## Generate A Token (`local`)

Run the generator from the backend source directory, on the machine that holds the private key:

```bash
(
  cd apps/backend/src
  python3 -m tools.generate_jwt \
    --private-key-file ~/segb-keys/2026-lab.key \
    --kid 2026-lab \
    --username demo_admin \
    --role admin \
    --expires-in 3600 \
    --json
)
```

The token carries `username`, `roles`, `iss`, `aud`, `iat`, `nbf`, `exp` and `jti`. The `--issuer` and
`--audience` options (or `SEGB_TOKEN_ISSUER` and `SEGB_TOKEN_AUDIENCE`) must match the backend. Prefer short lifetimes
for people. A token cannot be revoked on its own: you remove the key or wait for it to expire.

Useful patterns:

```bash
# Robot-side publishing
python3 -m tools.generate_jwt --private-key-file ~/segb-keys/2026-lab.key --kid 2026-lab \
  --username robot_logger --role logger --expires-in 3600 --json

# Reports, graph exploration and query work
python3 -m tools.generate_jwt --private-key-file ~/segb-keys/2026-lab.key --kid 2026-lab \
  --username demo_auditor --role auditor --expires-in 3600 --json

# Shared-context review, graph deletion, Turtle validation and system logs
python3 -m tools.generate_jwt --private-key-file ~/segb-keys/2026-lab.key --kid 2026-lab \
  --username demo_admin --role admin --expires-in 3600 --json
```

## OIDC Mode (`oidc`)

SEGB stores no human credentials in `oidc` mode. It trusts an external provider and checks every token: signature
(from the provider's published keys), `iss`, `aud`, `exp` and `nbf`, with a small leeway.

```env
AUTH_MODE=oidc
OIDC_ISSUER=https://aai.egi.eu/auth/realms/egi
OIDC_AUDIENCE=<client id registered for SEGB>
OIDC_ROLE_MAP={"urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=auditor#aai.egi.eu": "auditor"}
```

| Variable | Meaning |
|---|---|
| `OIDC_ISSUER` | Issuer URL. Must be `https` and match the token `iss` exactly. |
| `OIDC_AUDIENCE` | Required `aud`: the client id registered for SEGB. Tokens issued for other applications are refused. |
| `OIDC_ROLE_MAP` or `OIDC_ROLE_MAP_FILE` | JSON object from entitlement patterns (`*` and `?` wildcards) to a role or list of roles. Required. |
| `OIDC_ENTITLEMENTS_CLAIM` | Claim that holds the entitlements. Default `eduperson_entitlement`. |
| `OIDC_USERINFO_FALLBACK` | Ask the UserInfo endpoint when the token has no entitlements (default `true`). Answers are cached for 60 seconds. |
| `OIDC_LEEWAY_SECONDS` | Clock skew tolerance. Default `60`. |
| `OIDC_JWKS_TTL_SECONDS` | How long cached provider keys stay usable if the provider is unreachable. Default `86400`. |
| `OIDC_ALLOW_INSECURE_ISSUER` | Allow a plain `http` issuer. Only for a local test provider. |

How it behaves:

- **Identity.** `username` is the token `sub`, a stable identifier that carries no email or name. The audit trail
  records it, never an identity claimed in a request payload.
- **Roles.** A valid token whose entitlements match nothing in the role map is accepted but has no role, so protected
  routes answer `403`. Signing in at the provider proves who a person is, it does not give access to SEGB. Access
  exists only while the person belongs to a group listed in `OIDC_ROLE_MAP`, and the maintainer or the admin of that
  group decides who is in it. SEGB keeps no list of allowed users of its own.
- **Machine clients.** Services get tokens with the OAuth2 Client Credentials grant. The audience must include SEGB's
  client id, which usually needs an audience mapper on the provider.
- **Keys.** The provider's keys are discovered from `/.well-known/openid-configuration`, cached, refreshed hourly and
  when a token carries an unknown `kid` (rate limited). If the provider is down, cached keys keep working until
  `OIDC_JWKS_TTL_SECONDS`; with nothing usable, requests are refused (`503`).
- **Algorithms.** Only asymmetric algorithms are accepted. HMAC and unsigned tokens are always refused.
- **Audience.** EGI Check-in access tokens carry no `aud` by default, so SEGB's client needs an audience mapper that
  adds its client id. Without it every token is refused.
- **Entitlements.** EGI access tokens do not include `eduperson_entitlement` even when the scope is requested, so keep
  `OIDC_USERINFO_FALLBACK` on.
- **Opaque tokens are not supported.** SEGB expects the access token to be a JWT. EGI Check-in issues JWTs; see the
  decision record.

### Verification Status Of `oidc`

`oidc` mode is implemented and tested against a real Keycloak container, but it has **not** yet been proven end to end
against a real EGI Check-in. Treat it as ready to try, not as proven in production. The open checks are tracked in
[issue #66](https://github.com/gsi-upm/semantic_ethical_glass_box/issues/66).

| Check | Status |
|---|---|
| Discovery, published keys, signature, `iss` and `exp` against the EGI demo (`aai-demo.egi.eu`, user token) | Verified |
| UserInfo answer and `sub` match against the EGI demo | Verified |
| Whole flow (roles, forged and unsigned tokens, client credentials) against a Keycloak container | Verified in tests |
| `aud` in EGI tokens | **Missing.** EGI tokens carry no `aud`, so SEGB refuses them until an audience mapper with SEGB's client id exists |
| Entitlement to role mapping with a user in a real EGI group | **Not tried.** The test account had no group |
| Token from a real EGI service client (Client Credentials) | **Not tried** |
| `scope=openid` needed for the UserInfo fallback with a service client | **Not known** |

On the EGI demo the group authority is probably `aai-demo.egi.eu`, not `aai.egi.eu`, so the `OIDC_ROLE_MAP` values in the
examples on this page need that suffix there. Until the open checks pass, use `local` mode for deployments that must
work today.

## Services And Robots In `oidc` Mode

A service should not hold a token that expires. Register a client for the service with the provider (one per
deployment, never one secret shared across avatars or robots) and let the package fetch and refresh tokens with the
Client Credentials grant:

```bash
export SEGB_API_URL="https://segb.example.org"
export SEGB_OIDC_TOKEN_URL="https://aai.egi.eu/auth/realms/egi/protocol/openid-connect/token"
export SEGB_OIDC_CLIENT_ID="narratia-backend"
export SEGB_OIDC_CLIENT_SECRET="<from your secret store>"
```

```python
from semantic_log_generator import ClientCredentialsTokenProvider, SEGBPublisher, build_token_provider_from_env

provider = build_token_provider_from_env()          # None when the variables are not set
publisher = SEGBPublisher(base_url="https://segb.example.org", token_provider=provider)
```

The token is cached and renewed shortly before it expires, and renewed once more if SEGB answers `401`. If the
provider cannot be reached, logs are queued locally (when `queue_file` is set) and sent later. The secret goes only to
the token endpoint, so keep it in a secret store and out of the repository. See the
[package reference](../package/api-reference.md#clientcredentialstokenprovider).

The client's tokens must carry SEGB's client id in `aud` and the entitlements that your `OIDC_ROLE_MAP` maps to the
`logger` role; arrange both with the provider.

## Trying `oidc` Mode Locally

`docker-compose.dev.yml` has an optional `keycloak` profile with a throwaway Keycloak and a realm (`segb-dev`) that
imitates the EGI Check-in setup. It is for development only: `start-dev`, plain http, a realm defined in
`apps/backend/keycloak/segb-dev-realm.json`. It is not started unless you ask for the profile, and it listens on
`127.0.0.1:8081` only.

| Client | Roles SEGB gives it | Use it to |
|---|---|---|
| `narratia-backend` | `logger` | publish logs, like the Narratia backend would |
| `auditor-svc` | `auditor` | read reports, graph and queries |
| `admin-svc` | `admin` | operate and review |

All three share one secret that you choose, and none is stored in the repository. The service refuses to start without it:

```bash
export SEGB_DEV_CLIENT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export KEYCLOAK_ADMIN_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
docker compose -f docker-compose.dev.yml --profile keycloak up -d
```

Point the backend at it in `.env`. The issuer is the name Keycloak uses inside the Compose network, and it is also what
tokens carry in `iss`, even when you fetch them from the host:

```env
AUTH_MODE=oidc
OIDC_ISSUER=http://segb-keycloak:8080/realms/segb-dev
OIDC_AUDIENCE=segb
OIDC_ALLOW_INSECURE_ISSUER=true
OIDC_ROLE_MAP={"urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=logger#aai.egi.eu": "logger", "urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=auditor#aai.egi.eu": "auditor", "urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=admin#aai.egi.eu": "admin"}
```

Get a token from the host and call the API (the token endpoint is on `localhost:8081`):

```bash
TOKEN=$(curl -s -u "narratia-backend:$SEGB_DEV_CLIENT_SECRET" -d grant_type=client_credentials \
  http://localhost:8081/realms/segb-dev/protocol/openid-connect/token | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:5000/healthz/live
```

For `semantic_log_generator`, set `SEGB_OIDC_TOKEN_URL=http://localhost:8081/realms/segb-dev/protocol/openid-connect/token`,
`SEGB_OIDC_CLIENT_ID=narratia-backend` and `SEGB_OIDC_CLIENT_SECRET` to the same secret.

## Use A Token In The API

Pass it as a bearer token:

```bash
curl -s http://localhost:5000/events \
  -H "Authorization: Bearer <your_jwt>"
```

Responses follow the same pattern in every mode:

| Status | Meaning |
|---|---|
| `401` | Missing, malformed, expired or untrusted token (wrong key, issuer or audience). |
| `403` | Valid token without a role that the route allows. |
| `503` | Authentication cannot be decided right now, for example the identity provider is unreachable. |

## Use A Token In Scripts

Some simulation and integration scripts accept `--token` directly:

```bash
./.segb_env/bin/python -m examples.simulations.run_use_case_02_report_ready_dataset \
  --publish-url http://localhost:5000 \
  --token "<admin_jwt>" \
  --no-print-ttl
```

For your own Python code, it is often cleaner to use an environment variable:

```bash
export SEGB_API_TOKEN="<logger_or_admin_jwt>"
```

Then read it in code and pass it to `SEGBPublisher`.

## Use A Token In The UI

Open `http://localhost:8080/session`, or `http://localhost:5173/session` in development mode. Paste the token there.
The UI stores it in the browser session and then uses it for protected pages. Signing in through the identity
provider from the UI is planned.

## Common Mistakes

The most common failures are:

- A token signed with a key whose `.pub` is not in the keyring, or a `kid` that does not match the file name
- A token whose `iss` or `aud` differs from the backend settings
- Letting the token expire
- Using the wrong role for a route
- Leaving `SECRET_KEY` in `.env` after upgrading: remove it

## Upgrading From HS256 Tokens

Earlier versions signed tokens with a shared `SECRET_KEY`. To upgrade:

1. Set `AUTH_MODE=local` and remove `SECRET_KEY` from `.env`.
2. Create a key pair and put the `.pub` file in the keyring directory.
3. Issue new tokens with `--private-key-file` and `--kid`. Old HS256 tokens are refused.

## Related Pages

For deployment details, continue with [Centralized Deployment](centralized-deployment.md). For browser usage, see
[Explore the Web UI](../guides/explore-the-web-ui.md). For the exact route matrix, use
[API and Roles](../reference/api-and-roles.md).
