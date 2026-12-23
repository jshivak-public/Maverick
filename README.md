# Maverick

Maverick is an AI-assisted hardware architecture workspace that turns design intent into structured electronic systems and evaluates their connectivity, interface compatibility, and evidence requirements. The core is a Python/Flask engineering pipeline with a React/Three.js frontend.

<p align="center"><img src="https://raw.githubusercontent.com/jshivak-public/james-shivak-portfolio/main/public/projects/maverick/system-architecture.webp" alt="Maverick electronic system architecture graph and engineering workspace" width="760"></p>

[Product landing page source](https://github.com/jshivak-public/maverick-website) · [Engineering portfolio](https://james-shivak-portfolio.vercel.app)

## How the system works

```mermaid
flowchart LR
  R["Design requirements"] --> G["Reference-grounded generation"]
  G --> N["Normalize typed graph"]
  N --> P["Deterministic repair"]
  P --> V["Electrical validation"]
  V --> Gate["Release / issue classification"]
  Gate --> UI["Graph, BOM and inspectors"]
```

The validation path distinguishes structural blockers from unresolved part evidence, pending build-time tests, advisories and informational notes. A generated architecture is not proof that real hardware is electrically safe or ready to manufacture.

| Area | Source |
|---|---|
| API and orchestration | [backend/main.py](backend/main.py) |
| Typed architecture, normalization and validation | [backend/architecture/](backend/architecture/) |
| Part evidence and electrical realization | [backend/electrical_design/](backend/electrical_design/) |
| Evidence and identity resolution | [backend/hardware_knowledge/](backend/hardware_knowledge/) |
| Frontend graph, workspace and schematic views | [src/](src/) |

## Archived validation

The checked-in [role/gate test report](TEST_RESULTS.txt) records 47 focused backend tests and 491 frontend tests passing. The [reference-constrained report](REFERENCE_CONSTRAINED_TEST_RESULTS.txt) records 32 focused backend tests and 13 frontend source/integration tests passing. These are historical, focused suites (not a new full CI run); live Azure-backed generation and some Flask-dependent tests were not exercised in those environments.

## Run locally

Requires Python 3, a supported Node version for the locked Vite dependencies (use modern Node 22+), and Azure OpenAI credentials for live generation. From the repository root:

```bash
python -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
npm ci
```

Create a root `.env` using [the example](.env.example) and the settings below. Keep credentials out of Git. Start the backend and frontend in separate terminals:

```bash
python backend/main.py
```

```bash
npm run dev
```

Open Vite's local URL (normally http://localhost:5173). The API health endpoint is http://127.0.0.1:5000/health. Set `VITE_API_BASE_URL` before starting or building the frontend if the API runs at a different URL.

## Backend LLM setup

The backend uses Azure OpenAI for architecture and wiring generation. Configure these environment variables before starting Flask:

```dotenv
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_BASE_URL=https://<resource>.openai.azure.com/openai/v1/
AZURE_OPENAI_MODEL=...
```

Optional neutral tuning variables:

```dotenv
LLM_MAX_RETRIES=2
LLM_TEMPERATURE=0
ARCHITECTURE_MAX_OUTPUT_TOKENS=6000
JSON_RETRY_MAX_TOKENS=3600
AZURE_OPENAI_MAX_OUTPUT_TOKENS=0
JSON_MIN_OUTPUT_TOKENS=0
ARCHITECTURE_STAGED_GENERATION=true
ENABLE_ARCHITECTURE_VALIDATION_REPAIR=true
MAX_READY_REPAIR_ATTEMPTS=1
```

The repair pass is bounded and patch-only. It cannot invent a part identity,
rating, pinout, voltage, current limit, measurement, or verified status.

## Production validation path

Architecture responses use one authoritative electrical path: legacy-shape
compatibility normalization, deterministic graph repair, support/tool pruning,
typed graph normalization and validation, one design gate, and finally display
derivation. If pruning changes the graph, typed validation is rerun for that
exact graph instead of merging reports from two graph versions. Public issue
buckets contain structured issue objects and use stable semantic identifiers
for deduplication.

## What is included

- React + Vite app
- Typed components, interfaces, electrical connections, rails, nets, and buses
- Capability-driven power, protocol, driver/load, and compatibility rules
- Deterministic normalization and provenance-recorded graph repair
- Structural, verification, build-test, advisory, and informational issue gates
- Deterministic layered layout with exact boundary ports and orthogonal routes
- Macro/micro semantic zoom, accessible wire styles, legend, and inspectors
- A declarative 75-archetype canonical and mutation regression matrix

## Verify the repository

With the Python environment active:

```bash
python -m compileall -q backend
python -m pytest -q backend/test_architecture_graph_cleanup.py backend/test_architecture_validation.py backend/test_architecture_validation_pipeline.py backend/test_electronic_engine_regression.py
python -m pytest -q backend
npm test
npm run build
```

These commands exercise the repository; live model calls require configured credentials. Use the engineering workspace as a design aid, and independently verify datasheets, wiring, electrical ratings and physical behavior before building hardware.
