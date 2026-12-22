# Maverick

Maverick is a typed electronic-architecture generator, validator, repair engine,
and interactive graph workspace. It separates structural blockers from exact
part verification, pending build-time tests, advisories, and informational
support/tool notes.

## Run locally

```powershell
cd C:\Users\jimsh\maverick
backend\venv\Scripts\python.exe -m pip install -r backend\requirements.txt
backend\venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
npm.cmd install
```

Create a `.env` file in the repository root with the model settings below. Then
start the backend and frontend in separate PowerShell windows:

```powershell
backend\venv\Scripts\python.exe backend\main.py
```

```powershell
npm.cmd run dev
```

Open the Vite URL printed by the frontend (normally
`http://localhost:5173`). The API health endpoint is
`http://127.0.0.1:5000/health`.

The frontend uses `http://127.0.0.1:5000` by default. To point a development
session or production build at a different backend, set the Vite environment
variable before starting or building the frontend:

```dotenv
VITE_API_BASE_URL=https://api.example.com
```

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

```powershell
backend\venv\Scripts\python.exe -m compileall -q backend
backend\venv\Scripts\python.exe -m pytest -q backend\test_architecture_graph_cleanup.py backend\test_architecture_validation.py backend\test_architecture_validation_pipeline.py backend\test_electronic_engine_regression.py
backend\venv\Scripts\python.exe -m pytest -q backend
npm.cmd test
npm.cmd run build
```
