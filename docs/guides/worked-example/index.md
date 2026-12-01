# SEGB worked example: modeling, logs and audit

A lab to learn how to:

1. read the SEGB ontology and understand the semantic model,
2. generate the logs of an agent step by step,
3. load them into the graph (`POST /ttl`),
4. query them and audit a complete case (worked example).

Everything is **synthetic** (`example.org`, invented names). No script deletes data.

The pages of this example are [Exercises](exercises.md), [Solutions](solutions.md) and [Concepts](concepts.md).

## Rules

- **Do not** run `POST /ttl/delete_all`: it clears the whole graph.
- `publish_scenario.py` only sends with `--send`. Without that option, it validates the files and publishes nothing.
- Send the scenario **once**. If you send it again, the audit trail gets duplicate entries (see
  [Exercises](exercises.md), M4).
- Use your own local SEGB, not a shared server.
- Do not paste tokens or the content of `.env` anywhere.

## Requirements

- Local stack running ([Quickstart](../../getting-started/quickstart.md)). Check it with this command, which must
  return `true` in `ready`:

```bash
curl -s localhost:5000/healthz/ready
```

- A copy of the repository. The data, the queries and the script are in
  [`examples/worked-example/`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/examples/worked-example/README.md); run the commands of this example from that folder:

```bash
git clone https://github.com/gsi-upm/semantic_ethical_glass_box.git
cd semantic_ethical_glass_box/examples/worked-example
```

- `python3` (the standard library is enough: `publish_scenario.py` installs nothing).

## Authentication and roles

Check the active mode with `curl -s localhost:5000/auth/mode`. The backend takes it from `AUTH_MODE`:

- `none`: every request has every role. The Quickstart uses it. It is only meant for an isolated local installation.
- `local` or `oidc`: each request needs a token. Keep it in the variable `SEGB_TOKEN` and do not paste or print it.

| Action | Route | Roles |
|---|---|---|
| Validate Turtle | `POST /ttl/validate` | `admin` |
| Publish | `POST /ttl` | `logger` or `admin` |
| Query and audit | `GET /query`, `GET /history`, `GET /log` | `auditor` or `admin` |

Since `publish_scenario.py` validates before sending, with a `logger` token you have to add `--skip-validation`.

To get a token, see [Authentication and JWT](../../operations/authentication-and-jwt.md): in `local` mode you sign it
with your private key ([Generate A Token](../../operations/authentication-and-jwt.md#generate-a-token-local)), and in
`oidc` mode your identity provider issues it.

## Files

All paths are relative to `examples/worked-example/` in the repository.

| File | What it is | Does it write to the graph? |
|---|---|---|
| `ttl/scenario/*.ttl` | María–ARI scenario in 4 files, in order | No (they are data) |
| `publish_scenario.py` | Validates and sends the files in `ttl/scenario/` (`--folder` for another subfolder of `ttl/`) | Only with `--send` |
| `queries.sparql` | Read-only queries for `/query` | No |

## Sources

- [`ontology/segb.ttl`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/ontology/segb.ttl) and [`ontology/example.ttl`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/ontology/example.ttl).
- Original tutorial, no longer in the current tree: `git show 0.3.0:docs/SEGB_tutorial.rst` (tag `0.3.0`; run it inside the repository). It is the scenario this worked example starts from, with more steps (models, emotions, news).
- `https://www.gsi.upm.es/ontologies/` and `https://www.gsi.upm.es/ontologies/segb/examples/doc/index-en.html` (online).
- `https://github.com/alvarocarrera/openrobots-ontology` (`oro:` vocabulary).
