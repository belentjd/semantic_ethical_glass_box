# Tests (Global Scope)

This root `tests/` folder is reserved for truly cross-project suites.

Project-specific tests now live with their owning project:

- Backend: `apps/backend/tests`
- Logger package: `packages/semantic_log_generator/tests`
- Simulation use cases: `examples/simulations/tests`
- Frontend: `apps/frontend/segb-ui/tests`

## Run

```bash
# Backend unit tests
PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src python -m unittest discover -s apps/backend/tests/unit -p 'test_*.py'

# Backend integration tests
PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src python -m unittest discover -s apps/backend/tests/integration -p 'test_*.py'

# Logger package unit tests
PYTHONPATH=packages/semantic_log_generator/src:apps/backend/src python -m unittest discover -s packages/semantic_log_generator/tests/unit -p 'test_*.py'

# Simulation integration tests
PYTHONPATH=packages/semantic_log_generator/src:apps/backend/src python -m unittest discover -s examples/simulations/tests/integration -p 'test_*.py'
```

## Integration tests against a real Virtuoso (opt-in)

Backend integration tests that need a real triple store are skipped unless you opt in, so the default run stays offline:

```bash
SEGB_INTEGRATION=1 PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src \
  python -m unittest discover -s apps/backend/tests/integration -p 'test_*.py'
```

Requires a working `docker` CLI. The image `openlink/virtuoso-opensource-7:7.2.16@sha256:e7a5cd1915569d70d8363503dc62f6bf818b485f1501b230c7608cde8528c72d` is pulled on first use.

## Authentication tests

`apps/backend/tests/integration/test_auth_matrix.py` runs offline. It calls every route through the real router with the
real token verification of each auth mode (`local`, `oidc` against a simulated provider with real signatures, `none` and
an unconfigured mode) and checks status codes per role, including tokens with several roles. It refuses missing,
malformed, expired, unsigned, HMAC-signed, wrongly signed and payload-edited tokens, wrong issuer or audience, and each
missing required claim, and checks that the audit trail records the token identity rather than a user named in the
request. It also fails if a route is missing from the matrix or if the matrix disagrees with
`docs/reference/api-and-roles.md`.

`apps/backend/tests/unit/test_auth_startup.py` runs the real startup (lifespan): the backend must refuse to start, before
building any service, with no `AUTH_MODE`, an unknown one, a leftover `SECRET_KEY`, `local` without keys or `oidc`
without its settings, and `GET /auth/mode` must report the mode that is really active.

`test_oidc_keycloak_real.py` runs `AUTH_MODE=oidc` against a real Keycloak and is opt-in like the Virtuoso suites:

```bash
SEGB_INTEGRATION=1 PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src:apps/backend/tests/integration \
  python -m unittest apps/backend/tests/integration/test_oidc_keycloak_real.py
```

It starts one disposable container of `quay.io/keycloak/keycloak:26.4`, pinned by digest and pulled on first use
(about 450 MB), with a realm that imports service clients modelling each case: entitlements in the token, only at
UserInfo, an unmapped entitlement, and a token without `aud` as EGI Check-in issues them today. Tokens are fetched
by the package's own `ClientCredentialsTokenProvider`. The suite also changes the provider while it runs, through the
Keycloak admin API, to check how fast a change reaches SEGB: a disabled client, a changed entitlement and a rotated
signing key (the bounds are listed in `docs/architecture/adr-identity.md`, section 5). The same realm, trimmed to three clients, is the optional `keycloak` Compose profile; a test keeps the committed file
(`apps/backend/keycloak/segb-dev-realm.json`) in sync and checks that the service refuses to start without its secrets.
The container has a random admin password, a loopback-only
port and is removed afterwards. With `SEGB_INTEGRATION=1` and no Docker the suite fails; it is never silently skipped.

## Query account isolation

To verify query account isolation specifically, using the installed virtual environment:

```bash
SEGB_INTEGRATION=1 PYTHONPATH=apps/backend/src:apps/backend/tests/integration \
  .venv/bin/python -m unittest discover -s apps/backend/tests/integration -p 'test_query*real.py'
```

The reader suite runs the same provisioning script as Compose. It tests event SELECTs, audit isolation with the lexical
filter disabled, direct authenticated audit reads without dataset pinning, the unpinned graph-name metadata leak,
the API's dataset pin, a SERVICE endpoint with a different identity, denied updates and SQL escapes (including raw
SQL audit row/count reads through `bif:exec`), unchanged graph contents, writer/auditor/deletion behavior, password
rotation, stale graph grants, `nobody` permissions, inherited update roles, and startup refusal without a safe reader
account (including an empty audit graph). Direct grants, EXECUTE inherited from `PUBLIC` or `SPARQL_SELECT` on a
writing routine (also run through the reader's SPARQL), an extra role such as `SPARQL_SELECT_FED` (with the
federation leak as control), and a shipped routine replaced after provisioning must all block reprovisioning and
startup. A missing drift check must block startup too. The reviewed manifest is
`apps/backend/virtuoso/reader-sql-policy.manifest`.
See the deployment notes for the
[metadata, federation, and raw SQL boundaries](../docs/operations/centralized-deployment.md#query-account-isolation).
Database privilege tests are never replaced with mocks or silently skipped when `SEGB_INTEGRATION=1` and Docker
is unavailable.

The harness (`apps/backend/tests/integration/virtuoso_harness.py`, class `VirtuosoTestInstance`) starts a disposable Virtuoso per test class or run:

- its own container and volume, both named `segb-it-<random id>` and labelled `segb.integration-test=<id>`;
- a random DBA password and a host port chosen by the Docker daemon, bound to `127.0.0.1` only (no fixed 5000/8890/1111);
- teardown removes exactly that container and volume (`docker rm -f -v` and `docker volume rm` by name), never `prune`.

Two runs in parallel therefore do not interfere, and no existing container or volume (for example a deployment's `virtuoso_data`) is touched. Use it as a context manager and point the backend at it with `instance.environ()`:

```python
with VirtuosoTestInstance() as virtuoso:
    os.environ.update({**virtuoso.environ(), **virtuoso.provision_query_reader()})
    ...
```

If a run is killed before teardown, list leftovers with `docker ps -a --filter label=segb.integration-test` and `docker volume ls --filter label=segb.integration-test`.
