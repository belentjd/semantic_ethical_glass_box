# SEGB worked example: modeling, logs and audit

Versión en español: [`README.md`](README.md). Keep both versions in sync.

A lab to learn how to:

1. read the SEGB ontology and understand the semantic model,
2. generate the logs of an agent step by step,
3. load them into the graph (`POST /ttl`),
4. query them and audit a complete case (worked example).

Everything is **synthetic** (`example.org`, invented names). No script deletes data.

File, folder, variable and option names are in Spanish (for example `ttl/escenario/`, `publica_escenario.py`,
`--enviar`), and so are the messages the script prints. The commands are the same in both versions.

## Rules

- **Do not** run `POST /ttl/delete_all`: it clears the whole graph.
- `publica_escenario.py` only sends with `--enviar`. Without that option, it validates the files and publishes nothing.
- Send the scenario **once**. If you send it again, the audit trail gets duplicate entries (see `ejercicios.en.md`, M4).
- Use your own local SEGB, not a shared server.
- Do not paste tokens or the content of `.env` anywhere.

## Requirements

- Local stack running ([`docs/getting-started/quickstart.md`](../../docs/getting-started/quickstart.md)). Check:
  ```bash
  curl -s localhost:5000/healthz/ready
  ```
  It must return `true` in `ready`.
- `python3` (the standard library is enough: `publica_escenario.py` installs nothing).

## Authentication and roles

Check it with `curl -s localhost:5000/auth/mode`. Without authentication (`SECRET_KEY` empty) every request has
every role: it is only meant for an isolated local installation. With authentication, keep a token in the variable
`SEGB_TOKEN` and do not paste or print it.

| Action | Route | Roles |
|---|---|---|
| Validate Turtle | `POST /ttl/validate` | `admin` |
| Publish | `POST /ttl` | `logger` or `admin` |
| Query and audit | `GET /query`, `GET /history`, `GET /log` | `auditor` or `admin` |

Since `publica_escenario.py` validates before sending, with a `logger` token you have to add `--sin-validar`.

To generate a token in a local stack started with Docker (more details in
[`docs/operations/authentication-and-jwt.md`](../../docs/operations/authentication-and-jwt.md)):

```bash
docker exec -w /app/src segb-server /app/.venv/bin/python -m tools.generate_jwt \
  --username demo_user --role admin --expires-in 3600 --json
```

## Files

Each text file has an English version next to it (`*.en.md`). The data, the script and the queries are a single
file with comments in both languages.

| File | What it is | Does it write to the graph? |
|---|---|---|
| `README.en.md` / `README.md` | This guide | No |
| `ejercicios.en.md` / `ejercicios.md` | Modules M1–M9 in order | Only M4, with the script |
| `soluciones.en.md` / `soluciones.md` | Solutions of M4, M5, M7 and M8. Look at them only after trying | No |
| `conceptos.en.md` / `conceptos.md` | Glossary: RDF, Turtle, prefixes, PROV, SEGB, ML Schema, OpenRobots | No |
| `ttl/escenario/*.ttl` | María–ARI scenario in 4 files, in order | No (they are data) |
| `publica_escenario.py` | Validates and sends the files in `ttl/escenario/` (`--carpeta` for another subfolder of `ttl/`) | Only with `--enviar` |
| `consultas.sparql` | Read-only queries for `/query` | No |

## Sources

- [`ontology/segb.ttl`](../../ontology/segb.ttl) and [`ontology/example.ttl`](../../ontology/example.ttl) (in the repository).
- Original tutorial, no longer in the current tree: `git show 0.3.0:docs/SEGB_tutorial.rst` (tag `0.3.0`; run it inside the repository). It is the scenario this worked example starts from, with more steps (models, emotions, news).
- `https://www.gsi.upm.es/ontologies/` and `https://www.gsi.upm.es/ontologies/segb/examples/doc/index-en.html` (online).
- `https://github.com/alvarocarrera/openrobots-ontology` (`oro:` vocabulary).
