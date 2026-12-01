# Worked example: runnable material

Data, queries and publish script for the SEGB worked example. Everything is synthetic.

Read the guide first: [Worked example](https://semantic-ethical-black-box-segb.readthedocs.io/en/latest/guides/worked-example/) (source in
[`docs/guides/worked-example/`](../../docs/guides/worked-example/index.md)). Run its commands from this folder.

| Path | Content |
|---|---|
| `ttl/scenario/` | The scenario, in four Turtle files sent in order |
| `publish_scenario.py` | Validates the files and, only with `--send`, publishes them |
| `queries.sparql` | Read-only queries for `GET /query` |
