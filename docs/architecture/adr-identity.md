# ADR: Identity, authorization and token lifecycle

Status: proposed (decision record for issue #55; implemented by #53, #56, #57 and verified by #54).

## Context

SEGB must run in two situations:

- **Integrated** in Narratia, inside the ECHOES / CH Cloud federation. ECHOES requires its own user login
  (EGI Check-in, an OIDC provider based on Keycloak). Restricted L2 services must meet the blocking node
  requirements `NODE-AAI-01` (validate issuer, audience, signature and lifetime), `NODE-AAI-02` / `SEC-09` /
  `SEC-11` (declared policy enforcement point, fail closed) and `SEC-04` (federated authentication).
- **Standalone**, outside Narratia (labs, demos, other projects), with no external identity provider.

Before this decision SEGB used HS256 with one shared `SECRET_KEY`:

- the backend holds the signing key, so a leaked server configuration lets anyone mint an `admin` token;
- there is a single key, so rotating it invalidates every token;
- `iss` and `aud` are not checked;
- an empty `SECRET_KEY` silently grants every role to every request (#53).

## Decision

### 1. Explicit auth modes

`AUTH_MODE` is required and takes one value: `none`, `local` or `oidc`. If it is unset or unknown the backend
refuses to start with a clear error. `none` is an explicit opt-in for demos. Modes are mutually exclusive and
every mode fails closed when its configuration is incomplete. `/auth/mode` reports the active mode.

### 2. `oidc` mode (integrated deployments)

- Discovery and JWKS from the issuer. The discovery document and the key set are cached (about 24 hours) and
  refetched when a token carries an unknown `kid`. If no valid key is available, every request is rejected.
- Required checks: signature, `iss` equal to the configured issuer, `aud` containing SEGB's own client id,
  `exp` and `nbf` with a small leeway.
- Roles come from configuration that maps `eduperson_entitlement` values to `logger`, `auditor` and `admin`.
  If the access token carries no entitlements, SEGB asks UserInfo and caches the answer briefly.
- SEGB stores no human credentials. The identity provider is the source of truth.
- Machine-to-machine clients use the Client Credentials grant. There is one client per Narratia backend
  deployment. Avatars and instances never hold secrets: they publish through the Narratia backend and their
  instance id travels in the RDF.
- The audit graph records the authenticated `sub` or `client_id`, never an identity claimed in the payload.
- Human users appear in logs only as pseudonymous ids. SEGB does not do token exchange.

Verified on 2026-12-01 against `https://aai.egi.eu/auth/realms/egi/.well-known/openid-configuration`:
`client_credentials` is supported, `jwks_uri` and `introspection_endpoint` are published, PKCE `S256` is
supported, and the `eduperson_entitlement` scope exists. The discovery document does not state the access
token format. Client code in the EGI ecosystem (fedcloudclient) decodes access tokens as JWTs, so JWKS
validation is the primary path.

Checked on 2026-12-01 with a real access token from `aai-demo.egi.eu` (issued to the `token-portal` client):

- the access token **is a JWT**, signed `RS256` with the key published at `jwks_uri` (`kid` matches), so JWKS
  validation works and introspection is not needed;
- the token has **no `aud` claim** (`azp` is `token-portal`);
- the token has **no `eduperson_entitlement` claim**, although the scope was requested, so the UserInfo fallback is
  required in practice, not optional;
- with `aud` ignored in a throwaway probe, signature, `iss`, `exp` and the UserInfo `sub` check all passed against
  the real provider. For a demo user who belongs to no group, UserInfo returned no entitlements claim at all (neither
  `eduperson_entitlement` nor `entitlements`), so SEGB granted no role. **Still to verify:** the entitlement-to-role
  mapping with a user that belongs to a `vo.chcloud.eu` group.

The missing `aud` means a token is only accepted by SEGB if the identity provider adds SEGB's client id to `aud`
(an audience mapper on SEGB's client scope). Without it every token is refused, which is the intended behavior of
`NODE-AAI-01`, but it must be arranged with the provider before an integrated deployment can work.

### 3. `local` mode (standalone)

`local` uses asymmetric signing with a keyring.

- `generate_jwt.py` signs with a private key (EdDSA or RS256) that is kept off the server. A new `keygen`
  command creates the pair and `--kid` names the key.
- The backend holds only public keys (`SEGB_LOCAL_PUBLIC_KEYS`, a directory or a JWKS file) and picks one by
  the token's `kid`. Several keys can be active at once.
- `iss` and `aud` are issued and required.
- HS256 and `SECRET_KEY` are removed, and the backend refuses to start while `SECRET_KEY` is set. `CHANGELOG.md`
  carries migration notes.

Consequences:

- a leaked server configuration cannot mint tokens;
- a leaked private key is contained to its `kid`: remove that public key and restart, and tokens signed with
  other keys stay valid;
- rotation without downtime: add the new key, issue new tokens, retire the old key when its tokens expire.

`local` is a trusted-operator mode for a single lab or organization behind HTTPS. It is **not** L2-conformant
because it has no federated authentication (`SEC-04`). Remaining limits: no per-token revocation (mitigated by
short TTLs and `kid` rotation) and, in the UI, the token lives in `sessionStorage` and is exposed to XSS.

Operators who need real users, short-lived tokens with refresh, or per-user revocation without EGI run
`AUTH_MODE=oidc` against a Keycloak they run themselves (the realm in `apps/backend/tests/integration/keycloak_harness.py` is a
working reference configuration). This needs
no extra SEGB code.

### 4. `none` mode

No authentication, every request has every role. For local demos only, documented as a one-line opt-in in the
examples. It is never the default.

### 5. Token lifecycle

- No SEGB-side denylist. Tokens are short-lived. In `oidc` mode revocation happens in the identity provider
  (revoke the client or user). In `local` mode it happens by removing the `kid`.
- `semantic_log_generator` obtains tokens with Client Credentials and refreshes them before `exp`, configured
  with `SEGB_OIDC_TOKEN_URL`, `SEGB_OIDC_CLIENT_ID` and `SEGB_OIDC_CLIENT_SECRET`. A static `SEGB_API_TOKEN`
  keeps working for `local` and `none`.
- Browser UI: Authorization Code with PKCE as a public client, tokens kept in memory, in `oidc` mode. It is
  designed here and implemented later under #57. The paste-a-token page stays for `local`.

### 6. Alternatives rejected

- **Supabase.** It would be a second identity provider next to EGI Check-in, would add a Postgres to operate
  next to Virtuoso, and has no clean machine-to-machine story. It also conflicts with the self-hosted
  requirement if the cloud edition were used.
- **A local user database with passwords in SEGB.** Duplicates the ECHOES login and makes SEGB a store of
  human credentials. Not needed for the integrated case.
- **Keep HS256 and only add `iss` / `aud`.** Leaves the single-key blast radius and the key-on-server problem.

## Testing

- Keycloak in a container with a realm that mimics the EGI entitlements, run under `SEGB_INTEGRATION=1`
  (`apps/backend/tests/integration/test_oidc_keycloak_real.py`). Token validation is never mocked.
- An HTTP-level matrix of every route against every role, run for `local`, `oidc`, `none` and an unconfigured mode
  (`test_auth_matrix.py`). It fails when a route is added without a role decision or when the matrix and
  `docs/reference/api-and-roles.md` disagree.
- Negative cases: bad `iss`, bad `aud`, bad signature, expired token, unknown `kid`, identity provider down with an
  empty cache. All must be rejected.
- Real EGI Check-in is a documented manual check against `aai-demo.egi.eu`.

## Node evidence (`aai-enforcement`) sketch

For the ECHOES onboarding package (`NODE-AAI-01`, `NODE-AAI-02`):

- policy enforcement point: the FastAPI dependency `validate_token` plus `require_roles`, applied per route;
- issuer, audience and leeway configuration, and the entitlement-to-role mapping;
- fail-closed statement: missing, invalid or untrusted tokens return 401, insufficient role returns 403, and an
  identity provider that cannot be reached with no usable cached keys returns 503 (the request is refused, never
  allowed);
- positive and negative token validation tests (see Testing).

## Implementation map

| Issue | Content |
|---|---|
| #53 | `AUTH_MODE`, fail-fast startup, `/auth/mode`, `.env.example`, compose files |
| #56 | Per-mode validation, `core/oidc.py`, entitlement mapping, `local` keyring, `generate_jwt.py` changes |
| #57 | Client Credentials in `semantic_log_generator`, UI PKCE later |
| #54 | HTTP-level role matrix per mode and the negative token tests |
