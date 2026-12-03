# API And Roles

## What This Page Is

This is the compact reference for the backend routes and the UI access model.

## Authentication Rule

SEGB behaves differently depending on `AUTH_MODE`, which is required.

- `none`: auth is disabled and the backend grants all roles locally (open demos only),
- `local`: the backend expects a valid JWT signed with a private key whose public key is in its keyring, and enforces
  roles,
- `oidc`: the backend expects an access token from an external OIDC provider (for example EGI Check-in) and maps the
  provider's entitlements to roles.

See [Authentication and JWT](../operations/authentication-and-jwt.md) for the configuration of each mode.

## Backend Endpoints

| Method | Path | Role when auth is enabled | Purpose |
|---|---|---|---|
| `GET` | `/healthz/live` | public | Liveness probe |
| `GET` | `/healthz/ready` | public | Readiness probe, including Virtuoso status |
| `GET` | `/auth/mode` | public | Reports the active auth mode (`auth_mode`) and whether auth is enabled (`auth_enabled`) |
| `POST` | `/ttl/validate` | `admin` | Validate Turtle before insertion |
| `POST` | `/ttl` | `logger` or `admin` | Insert Turtle into the graph |
| `GET` | `/events` | `auditor` or `admin` | Export the current graph as Turtle |
| `GET` | `/query` | `auditor` or `admin` | Execute a read-only SPARQL query over the events graph; queries that reach other graphs, `SERVICE` or non-XSD functions get `422`. Turtle by default; see [Run Query](#run-query) for ordered JSON results |
| `POST` | `/query/validate` | `auditor` or `admin` | Validate a read-only SPARQL query |
| `POST` | `/ttl/delete_all` | `admin` | Delete graph content (the removed graph is kept in the audit trail) |
| `POST` | `/log` | `logger` or `admin` | **Deprecated** (0.4.x): insert Turtle sent as the raw body; see [Legacy API](legacy-api.md) |
| `GET` | `/health` | public | **Deprecated** (0.4.x): plain-text status with the version |
| `GET` | `/legacy/usage` | `admin` | How often the deprecated `POST /log` was used |
| `GET` | `/history` | `auditor` or `admin` | List the audit entries, oldest first |
| `GET` | `/log?log_id=<id>` | `auditor` or `admin` | One audit entry with the uploaded or deleted Turtle |
| `GET` | `/logs/server` | `admin` | Read backend server logs |
| `POST` | `/shared-context/resolve` | `logger` or `admin` | Resolve or create a shared context |
| `POST` | `/shared-context/reconcile` | `admin` | Re-run backend-side shared-context reconciliation |
| `GET` | `/shared-context/stats` | `auditor` or `admin` | Shared-context summary metrics |
| `GET` | `/shared-context/review/pending` | `admin` | Pending review queue |
| `POST` | `/shared-context/review/{case_id}/accept` | `admin` | Accept a shared-context merge |
| `POST` | `/shared-context/review/{case_id}/reject` | `admin` | Reject a shared-context merge |

## UI Routes

| Route | Role when auth is enabled | Purpose |
|---|---|---|
| `/reports` | `auditor` or `admin` | Dashboards and summaries |
| `/kg-graph` | `auditor` or `admin` | Visual graph exploration |
| `/query` | `auditor` or `admin` | Read-only SPARQL workbench |
| `/logs/insert` | `admin` | Manual Turtle validation and insert |
| `/logs/delete` | `admin` | Graph deletion from the UI |
| `/shared-context` | `admin` | Shared-context review console |
| `/system/logs` | `admin` | Backend system logs in the UI |
| `/health` | public | Browser-side live and ready checks |
| `/session` | public | JWT session management |

## Request Shape Cheatsheet

These are the request shapes you will use most often.

### Validate Turtle

`POST /ttl/validate`

```json
{
  "ttl_content": "@prefix ex: <https://example.org/> .",
  "user": "robot_or_operator"
}
```

The response lists `issues`, each with a `severity` of `error` or `warning`. Only errors make `valid` false.

#### Blank nodes

Blank nodes (`[]`, `[ ex:p 1 ]`, `_:label`, and the nodes that make up a list `( 1 2 )`) are **not skolemized**. Uploading
the same Turtle twice stores its blank nodes twice, as new nodes, so the triples that involve them are duplicated; a
triple with only URIs is stored once however many times it is uploaded. The validator reports this as the warning
`SEM_BLANK_NODES`, with the number of blank nodes found, and the Turtle stays valid. Use URIs for any resource that
may be uploaded more than once, for example for each log entry or measurement.

### Insert Turtle

`POST /ttl`

Send individual events as separate logs rather than accumulating a whole session in one upload. Uploads of around
5,000 triples or more are not supported: the pinned Virtuoso version can exhaust its SPARQL compiler memory when
inserting a large log and its audit entry together. This is an approximate threshold, not a guaranteed safe maximum;
the audit entry and the shape of the data also affect the limit. Smaller uploads can fail, and the API does not
currently enforce a fixed triple-count limit or return a specific error for oversized logs.

In an isolated test of the pinned Virtuoso 7.2.16 image, a single direct `INSERT DATA` with 4,900 synthetic triples
succeeded, while 5,000, 10,000, and 20,000 failed with `SP030` at the same point. Raising Virtuoso's
`MaxMemPoolSize` at runtime to 1,000,000,000 bytes did not change those results. The test did not include the API's
audit triples, so 4,900 is not a supported maximum for an API upload. The test does not establish the exact internal
limit or prove that memory settings can never affect other data or Virtuoso versions.

```json
{
  "ttl_content": "...",
  "user": "robot_or_operator"
}
```

### Validate Query

`POST /query/validate`

```json
{
  "query": "SELECT * WHERE { ?s ?p ?o } LIMIT 10"
}
```

### Run Query

`GET /query?query=...`

The response is Turtle (`text/turtle`) by default. Each `SELECT` row becomes a blank node of type
`http://example.org/Result` with one property per variable. Turtle has no row order, so `ORDER BY` only decides which
rows `LIMIT` and `OFFSET` keep, not the order in which they come back.

To keep the order, ask for SPARQL JSON results:

```bash
curl -G "http://localhost:5000/query" \
  -H "Accept: application/sparql-results+json" \
  --data-urlencode "query=SELECT ?t WHERE { ?m <http://schema.org/text> ?t } ORDER BY ?t LIMIT 5"
```

With that header a `SELECT` or `ASK` returns
[SPARQL 1.1 Query Results JSON](https://www.w3.org/TR/sparql11-results-json/) as Virtuoso produces it, rows in query
order. `CONSTRUCT` and `DESCRIBE` return Turtle whatever the header says. Any other `Accept` value, such as
`application/json`, keeps the Turtle default. Add `-H "Authorization: Bearer $TOKEN"` when authentication is enabled.

### Delete Graph Content

`POST /ttl/delete_all`

```json
{
  "user": "operator"
}
```

## Common Permission Patterns

Use these simple rules when deciding which role you need:

- If you publish logs, use `logger`
- If you inspect and query data, use `auditor`
- If you operate, validate, delete, or review, use `admin`

## Related Pages

- [Authentication and JWT](../operations/authentication-and-jwt.md)
- [Explore the Web UI](../guides/explore-the-web-ui.md)
- [Shared Context Workflow](../guides/shared-context-workflow.md)
