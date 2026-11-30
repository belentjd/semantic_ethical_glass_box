# Exercises: modeling, logs and audit in SEGB

Versión en español: [`ejercicios.md`](ejercicios.md). Keep both versions in sync.

Each module has: **what to do**, **what you should get** and **what to explain in your own words**.
Do the modules in order. Rule: if your output does not match the expected one, write it down. It is useful data, not a mistake of yours.

Start from the folder of this worked example, the one that contains `ejercicios.md` (the commands use paths relative to it).

---

## Before you start

### The idea
SEGB is a "black box" for robots: it stores what happened so it can be reviewed later. In this made-up
example, a person asks a robot (ARI) for news, and the robot decides and answers.

### What you need to know
The information is stored in a **graph** made of **triples**: subject, property and object. It is written in
Turtle files (`.ttl`):

```turtle
ex:aviso_1 a schema:Message ;
    schema:sender ex:robot_ejemplo ;
    prov:wasGeneratedBy ex:habla_ejemplo .
```

- It reads: "`aviso_1` is a message; `robot_ejemplo` sent it; `habla_ejemplo` generated it".
- `a` means "is a". The `;` repeats the subject and the `.` closes the block.
- Every thing has a unique address (**URI**). `ex:` abbreviates `http://example.org#`, so
  `ex:aviso_1` is `<http://example.org#aviso_1>`.
- An **activity** is something that happened (listening, deciding, speaking).
- **SPARQL** is the language to ask questions to the graph. Words with `?` are blanks that get filled in automatically.

### Prepare the environment
1. Start SEGB following steps 1 to 3 of `docs/getting-started/quickstart.md` (create `.env`, start the
   stack and wait until it is ready). **Do not load the UC-02 demo (steps 4 and 5):** it clears the graph.
2. Check that it is ready: `curl -s localhost:5000/healthz/ready` must return `"ready":true`.
3. Go back to the folder of this worked example (`cd examples/worked-example`). The four files are in
   `ttl/escenario/`, from `01_personas.ttl` to `04_respuesta.ttl`.

If SEGB has authentication enabled, see "Authentication and roles" in `README.en.md`.

### How to run a query
1. Save **a single** query in a file `consulta.rq`. It may have at most one comment line before it:
   with two, SEGB 1.3.1 rejects it.
2. Send it:

```bash
curl -sG localhost:5000/query --data-urlencode query@consulta.rq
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

Read `ttl/escenario/01_personas.ttl` and answer without running anything:

1. How many distinct subjects are there?
2. Which types does `ex:maria_demo` have? Why does it have several?
3. What does `a` mean?

Then read `conceptos.en.md` (section RDF and Turtle) and check each answer.

**Explain:** what a triple is and where the subject, the predicate and the object are in the line `foaf:name "Maria Demo"@es`.

---

## M2. Read the ontology

Open `ontology/segb.ttl` (at the repository root; in the ontology the empty prefix `:` is `segb:`) and find:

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

Now open `ontology/example.ttl`: it contains examples of how these properties are used. Find one of each and note whether it fits your table.

---

## M3. Model a scenario of your own (without inserting it)

You already have the scenario in `ttl/escenario/`. Now, in a new file `ttl/mi_escenario.ttl` (do not send it yet):

1. Create an agent (`prov:SoftwareAgent`) and a person (`prov:Person`), both invented.
2. Create a `segb:LoggedActivity` activity with `segb:wasPerformedBy` and `prov:startedAtTime`.
3. Create a message (`schema:Message`) with `schema:text` and `prov:wasGeneratedBy` pointing to the activity.

Validate the Turtle with the backend, which writes nothing (`POST /ttl/validate`). With the local stack running:

```bash
python3 -c 'import json,sys; print(json.dumps({"ttl_content": open(sys.argv[1]).read()}))' ttl/mi_escenario.ttl \
  | curl -s -X POST localhost:5000/ttl/validate -H 'Content-Type: application/json' -d @-
```

If authentication is enabled, add `-H "Authorization: Bearer $SEGB_TOKEN"` with a token of role `admin` (this route requires it). The answer has `valid`, `triple_count` and `issues`. `HTTP 200` only means the backend answered: what counts is `valid`.

**Explain:** which part of the model is "who", "what", "when" and "why".

---

<!-- M4-M9, "Cierre" and the rest: translate from ejercicios.md and append here (Belén's part). -->
