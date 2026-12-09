# Minimal glossary

## RDF and Turtle

- **Triple**: `subject – predicate – object`. Example: `ex:msg_demo_1 schema:text "Good morning"@en`.
- **Graph**: a set of triples. It has no order. Two files that use the same URI are merged into one node.
- **URI**: identifier of the resource. `ex:maria_demo` = `http://example.org#maria_demo`.
- **Blank node** (`[]`): a node without a URI. Avoid it: it cannot be referenced again and the validator reports `SEM_BLANK_NODES`.
- **Literal**: a value with a type or a language. `"0.3"^^xsd:float`, `"Maria"@es`.
- **`a`**: shortcut for `rdf:type` ("is a").
- **`;`** same subject, another predicate. **`,`** same subject and predicate, another object. **`.`** end of the statements about that subject.

## Prefixes (the ontologies used in this example)

| Prefix | Namespace | What it is for |
|---|---|---|
| `prov:` | `http://www.w3.org/ns/prov#` | Provenance: `prov:Activity`, `prov:Agent`, `prov:used`, `prov:wasGeneratedBy`, `prov:startedAtTime` |
| `segb:` | `http://www.gsi.upm.es/ontologies/segb/ns#` | Logged activities and their relations (see [`ontology/segb.ttl`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/ontology/segb.ttl)) |
| `mls:` | `http://www.w3.org/ns/mls#` | ML Schema: `mls:Run`, `mls:Model`, `mls:Algorithm`, `mls:Dataset` |
| `oro:` | `http://kb.openrobots.org#` | OpenRobots: `oro:Robot`, `oro:ListeningEvent`, `oro:DecisionMakingAction`, `oro:SpeechAction` (checked on 24/11/2026 in `share/ontologies/oro.ttl` of `alvarocarrera/openrobots-ontology`, together with `oro:Human`) |
| `schema:` | `http://schema.org/` | Messages, news, people |
| `foaf:` | `http://xmlns.com/foaf/0.1/` | People's names |
| `xsd:` | `http://www.w3.org/2001/XMLSchema#` | Data types (`xsd:dateTime`) |

## SEGB in 4 ideas

1. Everything that is logged is a `segb:LoggedActivity`, which is a `prov:Activity`.
2. `segb:wasPerformedBy` says **which agent** did it.
3. `segb:triggeredByActivity` says **what caused it**; `segb:usedMLModel` says **which model** it used; `segb:producedActivityResult` / `segb:producedEntityResult` say **what it produced**.
4. Dates go in `prov:startedAtTime` and `prov:endedAtTime`. An `xsd:dateTime` without a time zone is ambiguous when you compare systems.

## Roles

- `logger`: publishes (`POST /ttl`).
- `auditor`: queries and audits (`GET /query`, `GET /history`, `GET /log`).
- `admin`: everything the other two can do, plus administration (`POST /ttl/validate`, `GET /logs/server`, `POST /ttl/delete_all`). The web pages `/system/logs` and `/logs/insert` belong to the web UI, not to the API.
