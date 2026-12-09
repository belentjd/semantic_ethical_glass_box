# Solutions

Look at each one **only after trying** the exercise in [Exercises](exercises.md).

## M1. Read Turtle

<details markdown="1">
<summary>See the solution of M1</summary>

1. Two distinct subjects: `ex:maria_demo` and `ex:ari_demo`.
2. `ex:maria_demo` has three types: `prov:Person`, `foaf:Person` and `oro:Human`. Each vocabulary describes the same
   person from its own point of view, and one resource can have several types.
3. `a` is a shortcut for `rdf:type` ("is a").

In `foaf:name "Maria Demo"@es`, the subject is `ex:maria_demo` (the one that opens the block), the predicate is
`foaf:name` and the object is the literal `"Maria Demo"@es`.

</details>

## M2. Read the ontology

<details markdown="1">
<summary>See the solution of M2</summary>

`:LoggedActivity` is a subclass of `prov:Activity`.

| Property | Domain | Range | Superproperty |
|---|---|---|---|
| `segb:wasPerformedBy` | `segb:LoggedActivity` | `prov:Agent` | `prov:wasAssociatedWith` |
| `segb:triggeredByActivity` | `segb:LoggedActivity` | `prov:Activity` and `segb:Trigger` | `segb:triggeredBy` |
| `segb:producedEntityResult` | `segb:LoggedActivity` | `prov:Entity` and `segb:Result` | `segb:producedResult` and `prov:generated` |

`segb:producedActivityResult` is the same idea as `producedEntityResult`, but its range is `prov:Activity` and
`segb:Result` (the result is an activity), and its only superproperty is `segb:producedResult`.

`segb:triggeredBy` is more general: its range is any `segb:Trigger`, and `triggeredByActivity` narrows it to an
activity (`triggeredByEntity` narrows it to an entity). If you use `triggeredBy`, the data is still valid, but you lose
the information about what kind of thing caused the activity.

</details>

## M3. Model a scenario of your own

<details markdown="1">
<summary>See the solution of M3</summary>

Any valid scenario works. Check that:

- the answer of `/ttl/validate` has `"valid": true`,
- the activities have `segb:wasPerformedBy` and the first one has `prov:startedAtTime`,
- the message points to the first activity with `prov:wasGeneratedBy`,
- the second activity points to the first one with `segb:triggeredByActivity`.

"Who" is the agent or the person, "what" is the activity, "when" is `prov:startedAtTime` and "why" is what triggered
an activity (`segb:triggeredByActivity`): here, the first activity is the cause of the second one.

</details>

## M4. Send the scenario

<details markdown="1">
<summary>See the solution of M4</summary>

- Each file is validated separately. A node can have its type declared in another file.
- `/query` queries the facts of the scenario. The audit trail lives in another graph and records each upload.
- The graph would not gain repeated triples: a graph is a set of triples, so an identical triple sent twice is
  stored once. The audit trail would have new entries.
- Each step imitates a different moment: the robot records what is happening, and each upload stays in the audit
  trail.
- The final graph would be the same. Between one upload and the next, the decision would be half described
  (without type or agent) and the audit trail would show another order.

</details>

## M5. Check the merge by URI

<details markdown="1">
<summary>See the solution of M5</summary>

- 8 rows come out: 6 from 03 (two types, who performed it, what triggered it, model and start) and 2 from 04 (end
  and result). If there are more, someone has sent other data with that same URI.
- You would not know when it ended or what it produced.
- They would be two different nodes and the decision would be split.
- What different files say about the same URI is joined into a single node of the graph.

</details>

## M7. Queries

<details markdown="1">
<summary>See the solution of M7</summary>

The robot: three activities. Messages: two.

a.

```sparql
SELECT ?activity ?start ?end ?trigger WHERE {
  ?activity <http://www.gsi.upm.es/ontologies/segb/ns#wasPerformedBy> <http://example.org#ari_demo> .
  OPTIONAL { ?activity <http://www.w3.org/ns/prov#startedAtTime> ?start }
  OPTIONAL { ?activity <http://www.w3.org/ns/prov#endedAtTime> ?end }
  OPTIONAL { ?activity <http://www.gsi.upm.es/ontologies/segb/ns#triggeredByActivity> ?trigger }
}
```

b.

```sparql
SELECT ?activity ?model WHERE { ?activity <http://www.gsi.upm.es/ontologies/segb/ns#usedMLModel> ?model }
```

In your graph, activities from other data may also come out.

- In RDF things are identified by their URI. The name is just another piece of data and can be repeated.
- `OPTIONAL` keeps the row even if that data is missing.
- The `FILTER` keeps only the messages of this example.
- No: the answer is Turtle and does not keep the order (issue #59).

</details>

## M8. Audit an answer

<details markdown="1">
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
SELECT ?msg ?answer ?decision ?model WHERE {
  ?msg a schema:Message ;
       schema:sender <http://example.org#ari_demo> ;
       prov:wasGeneratedBy ?answer .
  ?answer segb:triggeredByActivity ?decision .
  ?decision segb:usedMLModel ?model .
}
```

**Full audit query**, up to María's message:

```sparql
PREFIX segb: <http://www.gsi.upm.es/ontologies/segb/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX schema: <http://schema.org/>
SELECT ?robotMsg ?speech ?decision ?model ?listening ?mariaMsg WHERE {
  ?robotMsg a schema:Message ;
            schema:sender <http://example.org#ari_demo> ;
            prov:wasGeneratedBy ?speech .
  ?speech segb:triggeredByActivity ?decision .
  ?decision segb:usedMLModel ?model ;
            segb:triggeredByActivity ?listening .
  ?mariaMsg prov:wasGeneratedBy ?listening .
}
```

</details>
