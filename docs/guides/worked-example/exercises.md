# Exercises: modeling, logs and audit in SEGB

Each module has: **what to do**, **what you should get** and **what to explain in your own words**.
Do the modules in order. Rule: if your output does not match the expected one, write it down. It is useful data, not a mistake of yours.

Run the commands from `examples/worked-example/` in your copy of the repository (see the [Overview](index.md#requirements)):
they use paths relative to that folder.

---

## Before you start

### The idea
SEGB (Semantic Ethical Glass Box) keeps an auditable record of what a robot did, so it can be reviewed
later. In this made-up example, a person asks a robot (ARI) for news, and the robot decides and answers.

### What you need to know
The information is stored in a **graph** made of **triples**: subject, property and object. It is written in
Turtle files (`.ttl`):

```turtle
ex:notice_1 a schema:Message ;
    schema:sender ex:robot_example ;
    prov:wasGeneratedBy ex:speech_example .
```

- It reads: "`notice_1` is a message; `robot_example` sent it; `speech_example` generated it".
- `a` means "is a". The `;` repeats the subject and the `.` closes the block.
- Every thing has a unique address (**URI**). `ex:` abbreviates `http://example.org#`, so
  `ex:notice_1` is `<http://example.org#notice_1>`.
- An **activity** is something that happened (listening, deciding, speaking).
- **SPARQL** is the language to ask questions to the graph. Words with `?` are blanks that get filled in automatically.

### Prepare the environment

1. Start SEGB following steps 1 to 3 of the [Quickstart](../../getting-started/quickstart.md) (create `.env`, start the
   stack and wait until it is ready). **Do not load the UC-02 demo (steps 4 and 5):** it clears the graph.
2. Check that it is ready: `curl -s localhost:5000/healthz/ready` must return `"ready":true`.
3. Go back to the folder of this worked example (`cd examples/worked-example`). The four files are in
   `ttl/scenario/`, from `01_people.ttl` to `04_response.ttl`.

If SEGB has authentication enabled, see [Authentication and roles](index.md#authentication-and-roles).

### How to run a query

1. Save **a single** query in a file `query.rq`. It may have comment lines before it. In SEGB 1.3.1,
   two or more in a row make `/query` answer 422; later versions accept them (#58).
2. Send it:

```bash
curl -sG localhost:5000/query --data-urlencode query@query.rq
# With authentication, add: -H "Authorization: Bearer $SEGB_TOKEN"
```

The answer comes back in Turtle. Each row is an `ns:Result` block, and each `?blank` appears as `ns:blank`:

```turtle
[] a ns:Result ;
    ns:n 0 .
```

Here there is one row and `?n` is 0.

---

## M1. Read Turtle

Read `ttl/scenario/01_people.ttl` and answer without running anything:

1. How many distinct subjects are there?
2. Which types does `ex:maria_demo` have? Why does it have several?
3. What does `a` mean?

Then read [Concepts](concepts.md) (section RDF and Turtle) and check each answer.

**Explain:** what a triple is and where the subject, the predicate and the object are in the line `foaf:name "Maria Demo"@es`.

---

## M2. Read the ontology

Open [`ontology/segb.ttl`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/ontology/segb.ttl) (in the ontology the empty prefix `:` is `segb:`) and find:

- `:LoggedActivity` (which class is it a subclass of?),
- `:wasPerformedBy` (what are its `rdfs:domain` and `rdfs:range`?),
- `:triggeredByActivity` (which property is it a subproperty of?),
- `:producedActivityResult` and `:producedEntityResult`.

Fill in this table with what you find:

| Property | Domain (`domain`) | Range (`range`) | Superproperty |
|---|---|---|---|
| `segb:wasPerformedBy` | | | |
| `segb:triggeredByActivity` | | | |
| `segb:producedEntityResult` | | | |

**Explain:** why is `segb:triggeredBy` more general than `segb:triggeredByActivity`? What happens if you use `triggeredBy` instead of the child property?

Now open [`ontology/example.ttl`](https://github.com/gsi-upm/semantic_ethical_glass_box/blob/main/ontology/example.ttl): it contains examples of how these properties are used. Find one of each and note whether it fits your table.

---

## M3. Model a scenario of your own (without inserting it)

You already have the scenario in `ttl/scenario/`. Now, in a new file `ttl/my_scenario.ttl` (do not send it yet):

1. Create an agent (`prov:SoftwareAgent`) and a person (`prov:Person`), both invented.
2. Create a `segb:LoggedActivity` activity with `segb:wasPerformedBy` and `prov:startedAtTime`.
3. Create a message (`schema:Message`) with `schema:text` and `prov:wasGeneratedBy` pointing to the activity.
4. Create a second `segb:LoggedActivity`, also performed by your agent, and link it to the first one with
   `segb:triggeredByActivity`.

Validate the Turtle with the backend, which writes nothing (`POST /ttl/validate`). With the local stack running:

```bash
python3 -c 'import json,sys; print(json.dumps({"ttl_content": open(sys.argv[1]).read()}))' ttl/my_scenario.ttl \
  | curl -s -X POST localhost:5000/ttl/validate -H 'Content-Type: application/json' -d @-
```

If authentication is enabled, add `-H "Authorization: Bearer $SEGB_TOKEN"` with a token of role `admin` (this route requires it). The answer has `valid`, `triple_count` and `issues`. `HTTP 200` only means the backend answered: what counts is `valid`.

**Explain:** which part of the model is "who", "what", "when" and "why".

---

## M4. Send the scenario
**Goal:** check the files, publish them only once and see what trace the upload leaves. Do it after
M1 to M3.

> **Warning:** step 4 is done **only once**. Do not use `POST /ttl/delete_all`: it clears the whole graph.

**Step 1. Look at the graph before.** Count the scenario triples and write the number down:

```sparql
SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o . FILTER(STRSTARTS(STR(?s), "http://example.org#")) }
```

If it is not 0, the scenario (or other data with that prefix) is already there: ask before sending.

**Step 2. Rehearse.** This validates each file and publishes nothing (with authentication, validation needs an
`admin` token; if you only have `logger`, add `--skip-validation` here and in step 4):

```bash
python3 publish_scenario.py
```

**Step 3. Read the result.** An `error` prevents sending. A `warning` warns, but lets you send. Write down the
triples, errors and warnings of each file.

**Step 4. Publish:**

```bash
python3 publish_scenario.py --send
```

Write down the `log_id` of each file: it identifies that upload.

**Step 5. Check the change.** Repeat the query from step 1.

**Step 6. Look at the audit trail**, the record of who changed the graph (role `auditor` or `admin`):

```bash
curl -s localhost:5000/history
curl -s "localhost:5000/log?log_id=PUT_A_LOG_ID_HERE"
# With authentication, add to each command: -H "Authorization: Bearer $SEGB_TOKEN"
```

**Questions**

- Why can a file be valid and have a warning?
- How does the audit trail (`/history`) differ from the data you query with `/query`?
- **Without running it:** if you sent it twice, what would change in the graph and what in the audit trail?
- Why is the scenario sent in four steps and not in one?
- **Without running it:** what would happen if file 04 were sent before 03?

**Your answer:**

Check the [Solutions](solutions.md) only after trying.

---

## M5. Check the merge by URI
**Goal:** see that two files that use the same URI describe **the same thing**.

**Step 1.** Open `03_decision.ttl` and `04_response.ttl`. Write down what each one says **with `ex:decision_demo_1` as subject**.

**Step 2. Predict** how many rows the query will return. Count one per property and value: if a line has
two values separated by a comma, they are two.

**Step 3.** Run (it is query **C5** in `queries.sparql`):

```sparql
SELECT ?p ?o WHERE { <http://example.org#decision_demo_1> ?p ?o }
```

**Step 4.** Mark each row with the file it comes from (03 or 04).

**Questions**

- Does it match your prediction? If there are extra rows, where could they come from?
- What would you know about the decision if only 03 had been sent?
- What would happen if in 04 `ex:` stood for another address?
- Explain in your own words what the **merge by URI** is. Hint: a graph is a set of triples.

**Your answer:**

Check the [Solutions](solutions.md) only after trying.

---

## M6. Generate logs step by step (for a new scenario)

This is the module you need to master to write your own logs:

1. Decide the list of steps (e.g. listen → decide → speak).
2. For each step, one `.ttl` file with an activity (`segb:LoggedActivity`), its agent and its cause.
3. Use the same URI for the same resource in every file.
4. Add `prov:endedAtTime` when closing the activity, in a later file.

Validate each file as in M3. Then **check yourself** what the validator does not check:

- that the prefix `ex:` is the same namespace in every file (if it changes, the links between files break and the validator accepts it),
- that `prov:endedAtTime` is not earlier than `prov:startedAtTime`,
- that `segb:usedMLModel` points to a model (`mls:Model`) and not to something else,
- that you use `prov:wasGeneratedBy` for entities (messages) and `segb:triggeredByActivity` between activities.

The validator checks each file separately: a `SEM_SUBJECT_WITHOUT_TYPE` warning in a file that completes a resource defined in another one is expected.

**Explain:** why can you write the end of an activity in another file? What is the risk if you change the URI of an agent between two files?

---

## M7. Queries
**Goal:** ask the graph questions and write your own query.

### 1. The scenario queries
Run, one by one, queries **C1 to C4** in `queries.sparql`. For each one, write in one sentence which
question it answers.

### 2. What did the robot do?

```sparql
SELECT ?activity ?start ?end WHERE {
  ?activity <http://www.gsi.upm.es/ontologies/segb/ns#wasPerformedBy> <http://example.org#ari_demo> .
  OPTIONAL { ?activity <http://www.w3.org/ns/prov#startedAtTime> ?start }
  OPTIONAL { ?activity <http://www.w3.org/ns/prov#endedAtTime> ?end }
}
```

It reads: "find the activities that `ari_demo` performed and, if they have them, their start and their end". Predict how many will come out
before running it.

### 3. What was said?

```sparql
SELECT ?message ?sender ?text ?activity WHERE {
  ?message <http://schema.org/text> ?text ;
           <http://schema.org/sender> ?sender ;
           <http://www.w3.org/ns/prov#wasGeneratedBy> ?activity .
  FILTER(STRSTARTS(STR(?message), "http://example.org#"))
}
```

Identify what the person said and what the robot said.

### 4. Your turn
a. Extend the query of "What did the robot do?" to also see what triggered each activity
   (`<http://www.gsi.upm.es/ontologies/segb/ns#triggeredByActivity>`). Do not lose any row.

b. Write a query that returns the activities that used a model
   (`<http://www.gsi.upm.es/ontologies/segb/ns#usedMLModel>`) and which one they used.

**Questions**

- The query of "What did the robot do?" identifies the robot with `<http://example.org#ari_demo>`. Why not with its name?
- What is `OPTIONAL` for?
- What is the `FILTER` in the query of "What was said?" for?
- Can you trust the order of the rows?

**Your answer:**

Check the [Solutions](solutions.md) only after trying.

---

## M8. Audit an answer
**Goal:** find out where an answer of the robot came from by following the recorded links.

**The situation.** ARI answered: *"Here is some news. Stop being so sensitive."* That answer is
`ex:msg_demo_2`. You are asked to explain how it was reached.

### How to search
Choose one of the two ways (the basics are at the beginning of the document):

- **Reading** the files in `ttl/scenario/`. The same node can appear in more than one file.
- **Querying** (after M4). Put the full address of what you want to look at between `<...>`:

```sparql
SELECT ?p ?o WHERE { <http://example.org#msg_demo_2> ?p ?o }
```

**Following a link** means taking the object (`?o`) of a row and querying again with it as the subject.

### Step by step
Fill in one row before moving to the next: the answer of each hop is the starting point of the next one.

| Hop | Starts from | Question | Property | What you find |
|---|---|---|---|---|
| 1 | `ex:msg_demo_2` | Which activity generated the message? | `prov:wasGeneratedBy` | |
| 2 | answer 1 | What triggered it? | `segb:triggeredByActivity` | |
| 3 | answer 2 | Which model did it use? | `segb:usedMLModel` | |
| 4 | answer 2 | What triggered it? | `segb:triggeredByActivity` | |
| 5 | answer 4 | Which message did that activity generate and who sent it? | `prov:wasGeneratedBy`, `schema:sender` | |

**Hint for hop 5.** Here the arrow goes the other way: the activity does not point to the message, it is the
message that points to the activity. Look for what has your answer 4 as **object**. With a query:

```sparql
SELECT ?s ?p WHERE { ?s ?p <ADDRESS_OF_YOUR_ANSWER_4> }
```

Several rows may come out: keep the one that uses `prov:wasGeneratedBy` and then query who sent it.

### Join the chain

1. Write the path in one sentence, from ARI's answer to the original message.
2. Write the audit query yourself with what you have seen in **C2**, **C3** and **C4** of `queries.sparql`,
   plus `prov:wasGeneratedBy` from the table. Using the same variable (for example, `?activity`) in two lines
   joins them. Start by going from the robot's message to the model and then extend it to the person's message.
3. In your query, how do you state that the message is the robot's? Why with its URI and not with its name?

### Think like an auditor

- If the joined query returns no rows, how do you find out which link is missing?
- The graph does not say whether the message is ethical: it says **where it came from**. Does it say **why** ARI answered that way? Separate what is recorded from what you are assuming.
- What else would have to be recorded to audit that answer?
- About the model `llm_demo_1` we only know that it is a model. What else would you know if it were described with
  `mls:Run` (an execution), `mls:Implementation` (the software) and `mls:Dataset` (the data)?

The scenario is synthetic: you check traceability, not whether the robot behaved well. The original scenario, with
more steps, is in the tutorial of tag `0.3.0`: `git show 0.3.0:docs/SEGB_tutorial.rst` (run it inside the
repository), section "Retreving the global graph" (spelled like that, with the typo of the original).

**Your answer:**

Check the [Solutions](solutions.md) only after trying.

---

## M9. External sources (reading)

Read, in this order, and note what you do not understand (the [Concepts](concepts.md) page may help):

1. `https://www.gsi.upm.es/ontologies/` (index of GSI ontologies).
2. `https://www.gsi.upm.es/ontologies/segb/examples/doc/index-en.html` (Widoco documentation of the examples).
3. `https://github.com/alvarocarrera/openrobots-ontology` (where `oro:` comes from).

**Explain:** which prefix comes from which ontology, and which ontology defines `segb:`.

---

## Wrap-up

Write a short summary for yourself:

- which modules you did and what came out (what you verified),
- which assumptions remain unverified,
- what you want to ask the maintainers or open as an issue.
