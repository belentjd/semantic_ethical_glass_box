# ADR: Identity, authorization and token lifecycle

Status: **accepted with external dependencies** (decision record for issue #55; implemented by #53, #56 and #57, verified by #54).
On 2026-12-01 the maintainer decided D1, D2, D4, D7, D8 and D9. D3, D5, D6, D10 and D11 wait for access to the ECHOES
identity provider. Section 9 has the status of each decision. What is still unverified against a real EGI Check-in
(audience mapper, role groups, service-client token, `scope=openid`) is tracked in #66 and summarised in
`docs/operations/authentication-and-jwt.md`, "Verification Status Of `oidc`".

The code described here was written before the approval that #56 and #57 ask for. The decisions taken on 2026-12-01
confirm it as it stands. If a decision that is still open goes the other way, the implementation changes, not the other
way round.

## Summary

- `AUTH_MODE` is required: `none` (open demos), `local` (operator-issued tokens, signed offline with a private key the
  server never holds) or `oidc` (access tokens from an external provider such as EGI Check-in).
- SEGB stores no passwords and issues no tokens in `oidc` mode, and does not use refresh tokens in any mode.
- A role change or an identity disablement reaches SEGB at the latest when the access token expires (section 5).
  There is no SEGB-side denylist and no introspection.
- Services get tokens with the OAuth2 Client Credentials grant. Avatars and robots never hold a secret.

## 1. Context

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

## 2. Actors, trust boundaries and security goals

### Actors and workflows

| Actor | What it does | How it authenticates | Today |
|---|---|---|---|
| Person in a browser (auditor, admin) | Reads reports, graph and queries, reviews shared contexts | A token pasted into the UI (`local`). Planned: sign-in through the provider with Authorization Code and PKCE (`oidc`) | Paste only |
| Service (the Narratia backend, scripts, `semantic_log_generator`) | Publishes logs, resolves shared contexts | Client Credentials with one client per deployment (`oidc`), or an operator-issued token (`local`) | Both |
| Avatar or robot instance | Produces the interaction that is logged | None. It talks to the service, and its id travels in the RDF | n/a |
| Operator | Deploys SEGB, creates keys, issues local tokens, edits the role map | Access to the host and to the signing key | Manual |
| Identity provider administrator (EGI) | Registers clients, creates groups, sets token lifetimes and audience mappers | Outside SEGB | Outside SEGB |

### Trust boundaries

1. **Client to SEGB.** Every request crosses it with a bearer token. TLS is terminated in front of SEGB and is required;
   SEGB does not enforce it.
2. **SEGB to the identity provider** (discovery, JWKS, UserInfo). Over https only. SEGB trusts the keys the provider
   publishes for the configured issuer and nothing else.
3. **Operator workstation to SEGB host** (`local` mode). Only public keys cross. The private key stays with the operator.
4. **Service to the provider's token endpoint.** The client secret crosses it, over https.
5. **SEGB to Virtuoso.** Unchanged by this decision: the writer account, and the read-only reader account that `GET /query`
   uses. Authentication never widens the reader's privileges.

### Security goals

- G1. No request reaches a protected route without a token that SEGB verified itself. The UI is never an authorization boundary.
- G2. A token is accepted only if it was issued for SEGB (`aud`), by the configured issuer (`iss`), with a trusted key, and has not expired.
- G3. The role of a caller comes from the provider or from the signed token, never from the request body.
- G4. The audit trail records who actually authenticated, and a caller cannot choose that identity.
- G5. Anything SEGB cannot verify is refused (fail closed), including when the provider is unreachable.
- G6. A leaked credential has a bounded blast radius and a bounded lifetime.
- G7. No credential or token is written to the repository or to logs.

### Attack scenarios

| Scenario | Control | Residual risk |
|---|---|---|
| Forged token: wrong key, edited payload, unsigned, HMAC, wrong algorithm | Asymmetric algorithms only (in `local` each key allows exactly one), `kid` lookup, signature checked before claims | None known |
| Token issued for another application (confused deputy) | `aud` required and must contain SEGB's client id | Needs an audience mapper at the provider, which EGI does not add today |
| Expired or not-yet-valid token | `exp` and `nbf` checked locally with a 60 s leeway, also while the provider is down | Clock drift beyond the leeway |
| Stolen token | Short lifetimes, TLS | Valid until it expires. SEGB cannot revoke one token |
| Stolen service client secret | One client per deployment, secret only in a secret store, revoke the client at the provider | Tokens already issued stay valid until they expire |
| Leaked local private key | One key per purpose, remove that `kid` and restart | Tokens of that key stay valid until the restart |
| Server configuration leaked (`local`) | The server holds public keys only | None for minting tokens |
| Compromised SEGB host | Out of scope: the writer credentials for Virtuoso live there | Full compromise of SEGB data |
| Provider outage | Cached keys keep verifying tokens, then requests are refused | A disabled identity with an unexpired token is accepted during the outage |
| Provider compromised or misconfigured | None. SEGB trusts the provider for identity and entitlements | Total |
| Request-body identity spoofing (`user` field) | The audit identity comes from the token, the field only labels log lines | None known |
| Token theft from the UI (XSS) | `local` keeps the pasted token in `sessionStorage`; planned for `oidc`: memory only | `local` UI remains exposed |
| Key-fetch flooding with random `kid` values | A refresh for an unknown `kid` happens at most every 30 s | One extra request every 30 s |
| Tokens in logs | The auth code never logs a token or a secret | Third-party proxies in front of SEGB |

## 3. Alternatives considered

| | A. External identity provider (OIDC) | B. Minimal local identity service | C. Operator-issued tokens (the previous model) |
|---|---|---|---|
| Who authenticates people | The provider (ECHOES login) | SEGB, which needs a user store and credentials | Nobody. The operator hands out tokens |
| Fits the ECHOES requirement for their login | Yes | No, it duplicates it | No |
| New code and state in SEGB | Verification only | Token issuing, user and password or key storage, recovery, brute-force defence | Verification only |
| Key ownership | The provider | SEGB holds the signing key | The operator |
| Revocation and disablement | At the provider, effective at token expiry | In SEGB, immediate if SEGB checks a store on each request | Remove the key; individual tokens cannot be revoked |
| Works with no external dependency | No | Yes | Yes |
| Main cost | Depends on the provider's configuration (audience, entitlements, lifetimes) | Becomes a credential store and a security product to maintain | Manual issuing and weak revocation |

**Recommendation (minimum viable approach).** Use A for integrated deployments and C, improved with asymmetric keys, for
standalone ones. Reject B: it would make SEGB a store of human credentials and duplicate the ECHOES login. Supabase and
similar services are a variant of B or of a second provider next to EGI and are rejected for the same reasons, plus
the extra database to run and the self-hosting requirement.

**The no-refresh alternative (the one adopted).** SEGB neither issues nor accepts refresh tokens. In `oidc` mode a
service asks the provider for a new access token with its client credentials when the old one is about to expire; a
person signs in again, or the future UI uses whatever session renewal the provider offers. In `local` mode the operator
issues a new token. A refresh endpoint in SEGB is not justified by any client that exists today.

## 4. Decision

### 4.1 Explicit auth modes

`AUTH_MODE` is required and takes one value: `none`, `local` or `oidc`. If it is unset or unknown the backend
refuses to start with a clear error, and so it does for a leftover `SECRET_KEY`. `none` is an explicit opt-in for demos.
Modes are mutually exclusive and every mode fails closed when its configuration is incomplete. `/auth/mode` reports the
active mode.

### 4.2 `oidc` mode (integrated deployments)

- Discovery and JWKS come from the issuer. The key set is refreshed hourly and again when a token carries an unknown
  `kid` (rate limited). If the provider cannot be reached, the cached keys keep working for up to
  `OIDC_JWKS_TTL_SECONDS` (24 hours by default). After that, or with nothing cached, every request is refused.
- Required checks: signature, `iss` equal to the configured issuer, `aud` containing SEGB's own client id,
  `exp` and `nbf` with a 60 s leeway.
- Roles come from configuration that maps `eduperson_entitlement` values to `logger`, `auditor` and `admin`.
  If the access token carries no entitlements, SEGB asks UserInfo and caches the entitlements for 60 s.
- SEGB stores no human credentials. The identity provider is the source of truth.
- Machine-to-machine clients use the Client Credentials grant. There is one client per Narratia backend
  deployment. Avatars and instances never hold secrets: they publish through the Narratia backend and their
  instance id travels in the RDF.
- The audit graph records the authenticated `sub` (a pseudonymous id), never an identity claimed in the payload.
  SEGB does not do token exchange.

Verified on 2026-12-01 against `https://aai.egi.eu/auth/realms/egi/.well-known/openid-configuration`:
`client_credentials` is supported, `jwks_uri` and `introspection_endpoint` are published, PKCE `S256` is
supported, and the `eduperson_entitlement` scope exists.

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

### 4.3 `local` mode (standalone)

`local` uses asymmetric signing with a keyring.

- `generate_jwt.py` signs with a private key (EdDSA or RS256) that is kept off the server. A new `keygen`
  command creates the pair and `--kid` names the key.
- The backend holds only public keys (`SEGB_LOCAL_PUBLIC_KEYS`, a directory of `<kid>.pub` files or a JWKS file) and
  picks one by the token's `kid`. Several keys can be active at once. They are read at startup.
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

Operators who need real users, short-lived tokens or per-user revocation without EGI can run `AUTH_MODE=oidc` against a
Keycloak they operate themselves. The optional `keycloak` profile of `docker-compose.dev.yml` shows a working setup for
development (a throwaway realm generated from the one the integration tests use). This needs no extra SEGB code.

### 4.4 `none` mode

No authentication, every request has every role. For local demos only, documented as a one-line opt-in in the
examples. It is never the default.

## 5. How authorization changes and disablement take effect

The access token's own expiry is always enforced by SEGB, with no network call, so it bounds every row below, also
during a provider outage.

| Event | `oidc` | `local` |
|---|---|---|
| A person's or client's role changes at the provider | New tokens carry the change. An existing token keeps its old claims until it expires. Roles read from UserInfo follow the provider within 60 s | Roles are inside the token. A change needs a new token, and the old one keeps its roles until it expires or its key is removed |
| An identity is disabled or a client revoked | No new tokens. Tokens already issued stay valid until they expire. SEGB does not introspect | Remove the key and restart. All tokens of that `kid` stop working; one token cannot be revoked alone |
| A signing key is rotated or withdrawn | SEGB stops trusting a withdrawn key at its next hourly refresh, or earlier on an unknown `kid` | At the next restart |
| The provider is unreachable | Cached keys verify tokens for up to 24 h, then requests get 503. Tokens whose roles need UserInfo get 503 once the 60 s cache lapses | Not applicable |
| Clock drift | 60 s leeway (`OIDC_LEEWAY_SECONDS`) | No leeway: the issuing machine and the server must agree on the time |

These bounds are exercised against a real Keycloak in `apps/backend/tests/integration/test_oidc_keycloak_real.py`: a
disabled client, a changed entitlement in the token and at UserInfo, and a rotated signing key.

**The delay is therefore at most the remaining lifetime of the token in use.** It is a provider setting in `oidc`
mode and has to be agreed with ECHOES (section 9). For `local` the CLI accepts up to 30 days; short lifetimes are
recommended and the maximum is an open decision.

Failure modes, all refusing the request: no token or an invalid one `401`, a valid token without an allowed role `403`,
authentication that cannot be decided `503` (provider unreachable with nothing usable cached, no mode configured).
Public routes keep working in every case.

## 6. Token and secret handling

| Item | Rule |
|---|---|
| Transport | `Authorization: Bearer` over TLS. Never in a URL or a request body |
| Service credentials | The client secret lives in a secret store or the process environment and is sent only to the token endpoint. The package refuses a plain-http token endpoint unless it is local or explicitly allowed |
| Service tokens | Kept in memory, renewed before they expire, renewed once more if SEGB answers `401` |
| Browser (`local`) | Pasted token in `sessionStorage`, cleared when the tab closes. Known XSS exposure |
| Browser (`oidc`, planned) | Authorization Code with PKCE as a public client, tokens in memory, no refresh token kept by SEGB. Sign-in alone grants nothing: without a mapped group the person gets `403` |
| Expiry | Set by the provider (`oidc`) or by `--expires-in` (`local`, default 1 h, cap 30 days) |
| Revocation | By the provider (`oidc`), by removing the key (`local`). Nothing at SEGB level |
| Key rotation | `local`: add a key, issue with it, retire the old one. `oidc`: the provider rotates, SEGB follows through JWKS |
| Client secret rotation | Update the secret store and restart the service, because the package reads it once. Rotation with no restart is not supported |
| Logs | The auth code never logs tokens or secrets. UserInfo answers carry personal data (email, name); SEGB reads only the entitlements and caches only that list |

## 7. Audit identity

- `oidc`: the audit entry records the token's `sub` and the roles SEGB derived. For a service this is the service
  account of its client, for a person a pseudonymous id. Nothing personal reaches the graph.
- `local`: the `username` claim the operator chose.
- A `user` field in a request body is only a label for log lines. It cannot replace the authenticated identity in the audit
  entry (tested for `POST /ttl` and the legacy `POST /log`).
- Human users appear in logs only as pseudonymous ids. SEGB does not do token exchange, so the person behind a service call
  is not authenticated by SEGB.

## 8. Migration, rollout and rollback

**Migration from HS256 tokens.** `CHANGELOG.md` and `docs/operations/authentication-and-jwt.md` carry the steps: set
`AUTH_MODE`, remove `SECRET_KEY`, create a key pair, put the `.pub` in the keyring, issue new tokens with
`--private-key-file` and `--kid`. Robots and legacy clients keep sending a bearer token in the same header, so only the
token value changes (`SEGB_API_TOKEN`, `--token`).

**This is a hard cut.** HS256 tokens stop working at the upgrade. There is no period in which both are accepted. A
compatibility window would mean keeping the shared secret on the server, which is the weakness being removed, so it is
not provided. The maintainer decided on 2026-12-01 not to provide one (D2).

**Rollout order.**

1. Create keys (or register the provider client) and put the public material in place.
2. Deploy the new release with the chosen `AUTH_MODE`. It refuses to start if anything is missing.
3. Issue new tokens and update the robots, scripts and UI sessions.
4. Check `/auth/mode` and one request per role.

**Rollback.** Redeploy the previous release with its old `.env` (including `SECRET_KEY`) and no `AUTH_MODE`. Tokens issued
before the upgrade work again until they expire. Nothing in Virtuoso changes with this decision: no schema, no graph,
no reader privileges. The new release refuses to start while `SECRET_KEY` is set, so keep the two environment files
apart. Audit entries written in `oidc` mode keep their `sub` identity after a rollback.

## 9. Confirmed requirements and open decisions

**Confirmed** (from ECHOES documentation, the provider itself or this repository's constraints):

- ECHOES uses EGI Check-in (OIDC), and restricted L2 services must validate issuer, audience, signature and lifetime,
  declare their enforcement point and fail closed.
- EGI Check-in access tokens are JWTs signed with a published key, and Client Credentials is supported.
- They carry no `aud`, and no entitlement claim for a user without groups.
- SEGB is self-hosted and must keep working with no external provider.

**Decisions:**

| # | Decision | Options | Recommendation | Status |
|---|---|---|---|---|
| D1 | Identity source for integrated deployments | A, B or C of section 3 | A | **Decided 2026-12-01: A** |
| D2 | Compatibility window for HS256 tokens | Hard cut, or one release accepting both | Hard cut | **Decided 2026-12-01: hard cut** |
| D3 | Access token lifetime | Whatever EGI uses, or a shorter one agreed with ECHOES | As short as the provider allows; 1 hour at most for services | Open: needs ECHOES |
| D4 | Maximum lifetime of a `local` token | 30 days (today), or lower | Keep 30 days, one `kid` per group of robots (see the note below) | **Decided 2026-12-01: keep 30 days** |
| D5 | Audience mapper for SEGB's client at EGI Check-in | Request it, or accept refusing every token | Request it. Owner: Narratia/ECHOES | Open: needs the EGI admins |
| D6 | Group names for the roles and who creates them | For example `urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=<role>#aai.egi.eu` | As shown. Owner: VO manager | Open: needs ECHOES |
| D7 | Client registration | One client per Narratia deployment, or per instance | Per deployment | **Decided 2026-12-01: per deployment.** Registering the client needs access |
| D8 | Immediate revocation | Token introspection on each request, or none | None. Accept the token-lifetime bound | **Decided 2026-12-01: none.** Revisit if D3 turns out long |
| D9 | Browser sign-in | Authorization Code + PKCE through the provider, or keep pasting tokens | PKCE, as a separate change | **Decided 2026-12-01: PKCE, later, as a separate change.** Signing in is not access: roles come only from provider groups (see 4.2), so a person outside the role groups signs in and gets `403` on every route. No SEGB-side allow-list (considered, rejected: a new store, admin routes and audit for no gain over group membership) |
| D10 | Whether service clients must request `openid` for UserInfo | Check on the real provider | Not verified there. The Keycloak test requests it | Open: needs a service client at the real provider |
| D11 | L2 conformance declaration for SEGB | Declare it with the evidence in section 11 | Declare it once D5 and D6 are done | Open: after D5 and D6 |

**Why D4 stays at 30 days.** In `local` mode a robot holds a fixed token, and the private key has to stay off the robot and the server, because
whoever holds it can create an `admin` token. So a short cap means a person issues a new token each time the old one expires.
In `oidc` mode services renew their own tokens (Client Credentials), with no person involved. A long cap is less risky when each
group of robots has its own `kid`, because removing that `kid` revokes all of its tokens at once. A possible later feature is a key
that is only allowed to sign one role, so a robot could renew its own `logger` tokens without being able to mint an `admin` one.
The decision is to keep the cap, to give each group of robots its own `kid`, and to keep the 1 hour default for people.

## 10. Testable acceptance criteria and implementation order

| Criterion | Where it is tested |
|---|---|
| A missing or inconsistent configuration stops the backend before any service is built; `/auth/mode` reports the real mode | `apps/backend/tests/unit/test_auth_startup.py` |
| Every route is protected as documented, in every mode, per role and for several roles | `apps/backend/tests/integration/test_auth_matrix.py` (it also fails when the route list or `docs/reference/api-and-roles.md` drifts) |
| Forged, edited, unsigned, HMAC, expired, wrong-issuer, wrong-audience and claim-less tokens are refused | the same matrix, plus `test_security_validation.py` and `test_oidc.py` |
| Keys are cached, refreshed on an unknown `kid` without flooding the provider, and kept during an outage until the limit | `apps/backend/tests/unit/test_oidc.py` and `test_oidc_keycloak_real.py` |
| Entitlements, in the token or only at UserInfo, map to the right roles | `test_oidc.py`, the matrix, `test_oidc_keycloak_real.py` |
| A service gets, renews and retries tokens, and queues logs when it cannot | `packages/semantic_log_generator/tests/unit/test_client_credentials.py`, `test_oidc_keycloak_real.py` |
| The audit identity is the authenticated one | the matrix and `test_oidc_keycloak_real.py` |
| Real provider behaviour | `SEGB_INTEGRATION=1` Keycloak suite, and a manual check against `aai-demo.egi.eu` |
| A disabled client gets no new token, its token still works until it expires and is refused after; a role change reaches new tokens while the old token keeps its claims; UserInfo roles follow the provider after the 60 s cache; a rotated signing key is followed and the withdrawn one stops being trusted (section 5) | `test_oidc_keycloak_real.py`, the four tests under "section 5" |
| **Not yet tested:** browser sign-in, logout, rollback drill | after D9 and a staging deployment |

Order of work, each step depending on the previous:

1. #53 explicit modes. Done.
2. #54 route and role matrix. Done.
3. Decisions that only concern SEGB: D1, D2, D4, D7, D8 and D9 taken on 2026-12-01. D3, D5, D6, D10 and D11 wait for ECHOES.
4. #56 verification per mode and role mapping. Implemented before step 3, which confirms it.
5. #57 service tokens. Implemented. Browser sign-in is a separate later change (D9).
6. Provider side: audience mapper, groups, client registration (D5 to D7). Outside this repository.
7. Conformance evidence (D11).

## 11. Node evidence (`aai-enforcement`) sketch

For the ECHOES onboarding package (`NODE-AAI-01`, `NODE-AAI-02`):

- policy enforcement point: the FastAPI dependency `validate_token` plus `require_roles`, applied per route;
- issuer, audience and leeway configuration, and the entitlement-to-role mapping;
- fail-closed statement: missing, invalid or untrusted tokens return 401, insufficient role returns 403, and an
  identity provider that cannot be reached with no usable cached keys returns 503 (the request is refused, never
  allowed);
- positive and negative token validation tests (section 10).

## 12. Implementation map

| Issue | Content | State |
|---|---|---|
| #53 | `AUTH_MODE`, fail-fast startup, `/auth/mode`, `.env.example`, compose files | Done |
| #54 | HTTP-level role matrix per mode and the negative token tests | Done |
| #55 | This record | Accepted with external dependencies |
| #56 | Per-mode validation, `core/oidc.py`, entitlement mapping, `local` keyring, `generate_jwt.py` changes | Implemented. D2 settled: hard cut |
| #57 | Client Credentials in `semantic_log_generator`; UI sign-in | Services done, UI pending |
