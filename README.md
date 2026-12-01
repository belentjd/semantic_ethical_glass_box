# Semantic Ethical Glass Box (SEGB)

<p align="center">
  <img src="docs/assets/segb-logo.png" alt="SEGB logo" width="520" />
</p>

SEGB is a semantic logging stack for human-robot interaction. It captures interaction evidence as connected RDF
knowledge so you can inspect not only what happened, but also who was involved, which component or model acted, and
how the full trace fits together. This repository contains the full stack in one place: the reusable
`semantic_log_generator` package, the backend API, the web UI, the demo simulations, and the documentation.

In practice, a robot or simulator builds semantic logs, the backend receives them and manages the graph behind the
scenes, and the UI turns that data into reports, graph views, queries, and audit workflows.

Send small logs for individual events instead of uploading a whole session as one log. Large Turtle uploads can exceed
Virtuoso's SPARQL compiler limits; see [Turtle insertion limits](docs/reference/api-and-roles.md#insert-turtle).

## Demo video
<p align="center">
  <a href="https://youtu.be/75dqJFtUymc">
    <img src="https://img.youtube.com/vi/75dqJFtUymc/maxresdefault.jpg" alt="Demo video" width="720" />
  </a>
</p>

## How to cite

If you use SEGB in your research, please cite the following paper:

```bibtex
@article{BENITEZ2026102849,
  title   = {Semantic ethical glass box (SEGB): A knowledge graph--based framework for transparent robot behaviour analysis in social robotics},
  journal = {SoftwareX},
  volume  = {35},
  pages   = {102849},
  year    = {2026},
  issn    = {2352-7110},
  doi     = {10.1016/j.softx.2026.102849},
  url     = {https://www.sciencedirect.com/science/article/pii/S2352711026003419},
  author  = {Ben{\'i}tez, Jos{\'e} L. and Carrera, {\'A}lvaro and Mu{\~n}oz, Sergio and Araque, {\'O}scar and Iglesias, Carlos {\'A}.}
}
```

## Quickstart

For the shortest meaningful run, this is the right path. It starts the centralized stack, loads the UC-02 demo
dataset, and opens the UI with real interaction data already prepared for reports and graph exploration.

### 1. Clone the repository and enter it

```bash
git clone https://github.com/gsi-upm/semantic_ethical_glass_box.git
cd semantic_ethical_glass_box
```

### 2. Create the local environment file

```bash
cp .env.example .env
```

For a first run, set only:

```env
VIRTUOSO_PASSWORD=change-this-password
VIRTUOSO_READER_PASSWORD=change-this-reader-password
AUTH_MODE=none
```

`AUTH_MODE=none` disables authentication for the demo. Do not use it on a shared or public deployment.

### 3. Start the stack

`GET /query` runs on a dedicated read-only Virtuoso account. Compose provisions it before the backend starts and
refuses it unless its [SQL privileges match the reviewed manifest](docs/operations/centralized-deployment.md#query-account-isolation).

```bash
docker compose -f docker-compose.yaml pull
docker compose -f docker-compose.yaml up -d
```

### 4. Create a small Python environment for the demo loader

```bash
python3 -m venv .segb_env
./.segb_env/bin/python -m pip install -U pip
./.segb_env/bin/python -m pip install -e packages/semantic_log_generator
./.segb_env/bin/python -m pip install pydantic
```

### 5. Load the UC-02 report-ready dataset

```bash
./.segb_env/bin/python -m examples.simulations.run_use_case_02_report_ready_dataset \
  --publish-url http://localhost:5000 \
  --no-print-ttl
```

This loader clears the configured graph before inserting the demo dataset.

### 6. Open the main entry points

- Reports: `http://localhost:8080/reports`
- Graph view: `http://localhost:8080/kg-graph`
- Backend API docs: `http://localhost:5000/docs`

If `/reports` shows populated cards and `/kg-graph` shows connected nodes, you have completed the full SEGB loop.

## Documentation

The full documentation is available on Read the Docs:
[semantic-ethical-black-box-segb.readthedocs.io/en/latest](https://semantic-ethical-black-box-segb.readthedocs.io/en/latest/)

Use these pages as the main reading path:

- First overview: [Home](docs/index.md)
- Package-first onboarding: [Package Overview](docs/package/index.md), [Install `semantic_log_generator`](docs/package/installation.md), [API Reference](docs/package/api-reference.md), [Use `semantic_log_generator`](docs/package/usage.md)
- First full run: [Quickstart](docs/getting-started/quickstart.md)
- Conceptual model: [Core Concepts and Roles](docs/getting-started/core-concepts-and-roles.md)
- First integration: [Publish Your First Log](docs/guides/publish-your-first-log.md)
- UI walkthrough: [Explore the Web UI](docs/guides/explore-the-web-ui.md)
- Shared context flow: [Shared Context Workflow](docs/guides/shared-context-workflow.md)
- ROS integration: [ROS4HRI Integration](docs/guides/ros4hri-integration.md)
- Deployment and operation: [Centralized Deployment](docs/operations/centralized-deployment.md), [Authentication and JWT](docs/operations/authentication-and-jwt.md)
- Protocol and data reference: [API and Roles](docs/reference/api-and-roles.md), [Ontology](docs/reference/ontology.md)
- Learn the basics step by step: [Worked example](docs/guides/worked-example/index.md) (exercises on a synthetic scenario: read Turtle, publish, query and audit)

If you prefer to browse the docs from the repository, start at [docs/index.md](docs/index.md).

## Evaluation

SEGB has been evaluated with real robot interaction traces, covering log ingestion latency, concurrent logging from
multiple robots, Knowledge Graph growth, report queries, and graph structure. 

For the full methodology and final quantitative results, as well as a step-by-step reproducibility guide, raw metrics, and limitations, see the
[SEGB evaluation guide](eval/README.md).

## History

This repository holds two release lines:

- **0.x (0.1.0 to 0.4.11)**: the original MongoDB-based implementation, used by the AMOR deployment. It continues in the
  [`legacy-0.4`](../../tree/legacy-0.4) branch for bug fixes; its documentation is at
  [segb.readthedocs.io](https://segb.readthedocs.io/).
- **1.x (1.0.1 onwards)**: the Virtuoso-based stack described in the SoftwareX paper above. It started from the
  `rag-beta` branch and was developed in a separate repository, whose full history was imported here by merge commit
  `84ae207` without rewriting any commit. Tags `1.0.1` to `1.1.1` keep their original commits.

Use `git describe --tags --match '1.*'` to see the position of a commit relative to the 1.x releases.
