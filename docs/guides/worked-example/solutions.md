# Solutions

Versión en español: [`soluciones.md`](soluciones.md). Keep both versions in sync.

Look at each one **only after trying** the exercise in `ejercicios.en.md`.

## M4. Send the scenario

<details>
<summary>See the solution of M4</summary>

- Each file is validated separately. A node can have its type declared in another file.
- `/query` queries the facts of the scenario. The audit trail lives in another graph and records each upload.
- The graph would not gain repeated triples (every node has a URI), but the audit trail would have new entries.
- Each step imitates a different moment: the robot records what is happening, and each upload stays in the audit
  trail.
- The final graph would be the same. Between one upload and the next, the decision would be half described
  (without type or agent) and the audit trail would show another order.

</details>

## M5. Check the merge by URI

<details>
<summary>See the solution of M5</summary>

- 8 rows come out: 6 from 03 (two types, who performed it, what triggered it, model and start) and 2 from 04 (end
  and result). If there are more, someone has sent other data with that same URI.
- You would not know when it ended or what it produced.
- They would be two different nodes and the decision would be split.
- What different files say about the same URI is joined into a single node of the graph.

</details>

## M7. Queries

<details>
<summary>See the solution of M7</summary>

The robot: three activities. Messages: two.

a.

```sparql
SELECT ?actividad ?inicio ?fin ?disparador WHERE {
  ?actividad <http://www.gsi.upm.es/ontologies/segb/ns#wasPerformedBy> <http://example.org#ari_demo> .
  OPTIONAL { ?actividad <http://www.w3.org/ns/prov#startedAtTime> ?inicio }
  OPTIONAL { ?actividad <http://www.w3.org/ns/prov#endedAtTime> ?fin }
  OPTIONAL { ?actividad <http://www.gsi.upm.es/ontologies/segb/ns#triggeredByActivity> ?disparador }
}
```

b.

```sparql
SELECT ?actividad ?modelo WHERE { ?actividad <http://www.gsi.upm.es/ontologies/segb/ns#usedMLModel> ?modelo }
```

In your graph, activities from other data may also come out.

- In RDF things are identified by their URI. The name is just another piece of data and can be repeated.
- `OPTIONAL` keeps the row even if that data is missing.
- The `FILTER` keeps only the messages of this example.
- No: the answer is Turtle and does not keep the order (issue #59).

</details>

## M8. Audit an answer

<details>
<summary>See the solution of M8</summary>

1. `ex:speech_demo_1`, a speech action (04).
2. `ex:decision_demo_1`, a decision (the link is in 04; the decision is described in 03 and 04).
3. `ex:llm_demo_1`, a model (03).
4. `ex:listening_demo_1`, a listening (the link is in 03; the listening is described in 02).
5. `ex:msg_demo_1`, sent by `ex:maria_demo` (02).

**Short audit query**, from the robot's message to the model:

```sparql
PREFIX segb: <http://www.gsi.upm.es/ontologies/segb/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX schema: <http://schema.org/>
SELECT ?msg ?respuesta ?decision ?modelo WHERE {
  ?msg a schema:Message ;
       schema:sender <http://example.org#ari_demo> ;
       prov:wasGeneratedBy ?respuesta .
  ?respuesta segb:triggeredByActivity ?decision .
  ?decision segb:usedMLModel ?modelo .
}
```

**Full audit query**, up to María's message:

```sparql
PREFIX segb: <http://www.gsi.upm.es/ontologies/segb/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX schema: <http://schema.org/>
SELECT ?msgRobot ?habla ?decision ?modelo ?escucha ?msgMaria WHERE {
  ?msgRobot a schema:Message ;
            schema:sender <http://example.org#ari_demo> ;
            prov:wasGeneratedBy ?habla .
  ?habla segb:triggeredByActivity ?decision .
  ?decision segb:usedMLModel ?modelo ;
            segb:triggeredByActivity ?escucha .
  ?msgMaria prov:wasGeneratedBy ?escucha .
}
```

</details>
