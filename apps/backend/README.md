# Backend (`apps/backend`)

This service exposes the centralized SEGB API and persists triples in Virtuoso.

## Responsibilities

- Accept TTL payloads from robots (`POST /ttl`)
- Store/retrieve graph data in Virtuoso
- Provide read-only query endpoint for analysis
- Provide shared-context resolution endpoints
- Expose health endpoints for operations

## Internal Structure

- `src/api`: request/response layer and route handlers
- `src/services`: use-case services (`LogService`, `SharedContextService`)
- `src/models`: infrastructure adapters (`VirtuosoModel`)
- `src/utils`: shared-context engine and helpers
- `src/core`: settings, security, logging
- `src/tools`: operational CLI tools (JWT generation)
- `api_info`: OpenAPI metadata/description files
- `static`: static assets used by backend package/distribution

## API Endpoints

| Method | Path | Roles | Purpose |
|---|---|---|---|
| `GET` | `/healthz/live` | public | Liveness probe |
| `GET` | `/healthz/ready` | public | Readiness probe (includes Virtuoso status) |
| `GET` | `/auth/mode` | public | Current auth mode (`auth_mode`, `auth_enabled`) |
| `POST` | `/ttl/validate` | `admin` | Validate Turtle payload syntax/semantics before insertion |
| `POST` | `/ttl` | `logger`, `admin` | Insert Turtle payload into KG |
| `GET` | `/events` | `auditor`, `admin` | Export current KG as turtle |
| `POST` | `/query/validate` | `auditor`, `admin` | Validate read-only SPARQL query |
| `GET` | `/query` | `auditor`, `admin` | Run read-only SPARQL query |
| `POST` | `/ttl/delete_all` | `admin` | Clear graph content |
| `GET` | `/logs/server` | `admin` | Read backend server logs with filters |
| `POST` | `/shared-context/resolve` | `logger`, `admin` | Resolve canonical shared context URI |
| `POST` | `/shared-context/reconcile` | `admin` | Refresh unresolved contexts and auto-merge confident matches |
| `GET` | `/shared-context/review/pending` | `admin` | List unresolved contexts and pending manual review cases |
| `POST` | `/shared-context/review/{case_id}/accept` | `admin` | Accept one pending shared-context merge |
| `POST` | `/shared-context/review/{case_id}/reject` | `admin` | Reject one pending shared-context merge |
| `GET` | `/shared-context/stats` | `auditor`, `admin` | Resolver stats |

Send individual events as small Turtle logs. Very large uploads are not supported; the same limitation applies to
the legacy `POST /log` route. See [Turtle insertion limits](../../docs/reference/api-and-roles.md#insert-turtle).

Security behavior:

- `AUTH_MODE` is required (`none`, `local` or `oidc`). The backend refuses to start without it.
- `AUTH_MODE=none`: local no-auth mode, every request has every role (open demos only).
- `AUTH_MODE=local`: tokens signed offline with a private key; the backend holds public keys only
  (`SEGB_LOCAL_PUBLIC_KEYS`). Roles are enforced.
- `AUTH_MODE=oidc`: access tokens from an external OIDC provider (`OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_ROLE_MAP`).
- `SECRET_KEY` is no longer used. The backend refuses to start if it is set.

Optional API metadata file overrides:

- `API_INFO_FILE_PATH`: path to OpenAPI info JSON.
- `API_DESCRIPTION_FILE_PATH`: path to OpenAPI description markdown.
- `SERVER_LOG_DIR`: optional log directory override (default `/logs`; then `./logs`; final fallback `/tmp/segb-logs`).

## OpenAPI

- Swagger UI: `http://localhost:5000/docs`
- OpenAPI JSON: `http://localhost:5000/openapi.json`

## JWT (`AUTH_MODE=local`)

In `local` mode SEGB expects a JWT signed with a private key whose public half is in the keyring, with (at minimum):

- `username` (string)
- `roles` (list of strings)
- `iss` and `aud` (default `segb`)
- `exp` (unix timestamp, seconds)

and a `kid` header that names the key. Create a key pair once, then sign tokens (1 hour):

```bash
PYTHONPATH=apps/backend/src ./.venv/bin/python -m tools.generate_jwt keygen --kid 2026-lab --out-dir ~/segb-keys

PYTHONPATH=apps/backend/src ./.venv/bin/python -m tools.generate_jwt \
  --private-key-file ~/segb-keys/2026-lab.key --kid 2026-lab \
  --username demo_admin \
  --role admin \
  --expires-in 3600 \
  --json
```

Copy only `2026-lab.pub` to the directory in `SEGB_LOCAL_PUBLIC_KEYS`; the private key stays off the server.
Paste the token in the UI `/session` page or pass it as a bearer token to API calls. Full guide:
[Authentication and JWT](../../docs/operations/authentication-and-jwt.md).

## Run

### With Docker Compose (recommended)

From repository root:

```bash
docker compose -f docker-compose.yaml up --build
```

### Local development (backend only)

```bash
PYTHONPATH=apps/backend/src ./.venv/bin/python -m uvicorn main:app --reload --port 5000
```

## Tests

Backend-specific tests are in `apps/backend/tests`.

```bash
# Unit
PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src ./.venv/bin/python -m unittest discover -s apps/backend/tests/unit -p 'test_*.py'

# Integration (backend API behavior)
PYTHONPATH=apps/backend/src:packages/semantic_log_generator/src ./.venv/bin/python -m unittest discover -s apps/backend/tests/integration -p 'test_*.py'
```

## Related Docs

- Shared-context internals: [`docs/backend/shared-context.md`](../../docs/backend/shared-context.md)
- Centralized deployment: [`docs/deployment/centralized.md`](../../docs/deployment/centralized.md)
