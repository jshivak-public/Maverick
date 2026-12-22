# Maverick Reference-Constrained Architecture and Schematic Gates

Implemented: 2026-08-05

## Scope

This change replaces the normal production architecture contract with a reference-constrained workflow and closes two release-gating defects:

1. Common architectures are grounded in a curated reference index rather than authored from an unconstrained model response.
2. An architecture with structural blockers is never returned as a completed/released architecture.
3. Schematic generation accepts only an immutable, zero-blocker architecture revision in production.
4. ESC input bulk-capacitor requirements are materialized deterministically into the live graph.

The implementation deliberately does **not** crawl arbitrary search results at request time. Only source-controlled, approved references are eligible.

## Production architecture flow

```text
Locked design intent
    -> classify common/reference-supported domain
    -> retrieve and rank approved reference contracts
    -> fail safely when a common topology lacks grounding
    -> compile a known deterministic pattern or generate a bounded adaptation
    -> deterministically complete power, return, interface, and support topology
    -> validate
    -> bounded repair
    -> alternate-reference/subsystem retry after a blocked fixed point
    -> release only when structural blocker count is zero
    -> immutable canonical architecture revision
```

A blocker-bearing graph may be streamed and displayed as a temporary working candidate while generation is active. It is not returned as the successful final architecture and does not replace the active canonical project revision.

## Curated reference retrieval

### Files

- `backend/architecture/reference_retrieval.py`
- `backend/architecture/reference_sources.json`
- `backend/tools/build_reference_index.py`

### Behavior

- Loads only references explicitly approved in `reference_sources.json`.
- Validates HTTPS sources and approved hostnames before optional network refresh.
- Rejects local/private network targets.
- Stores provenance, retrieval time, content hash, license metadata, limitations, topology patterns, safety rules, and support-component rules.
- Ranks references by domain/requirement overlap, topology relevance, source authority, and trust.
- Filters out authoritative but irrelevant documents; trust alone cannot ground a design.
- Passes compact topology contracts to generation rather than raw web pages.
- Stamps selected reference IDs and source metadata into architecture provenance.
- Supports exclusions during retry so a failed reference set can be replaced with another approved set.

### Included starter references

The initial manifest includes approved contracts for:

- RP2040 hardware design guidance
- ESP32 hardware design guidance
- Arduino UNO Rev3 open hardware
- PX4 open hardware
- ExpressLRS receiver wiring
- Analog FPV camera/flight-controller/VTX video topology
- ESC high-current battery input and bulk capacitance
- Low-power sensor logger topology

The manifest is intentionally small. It is a production mechanism and starter corpus, not a claim of broad design coverage.

### Refreshing the approved index

From the repository root:

```bash
PYTHONPATH=backend python backend/tools/build_reference_index.py
```

Live refresh is disabled by default. Enable it only in a controlled indexing job, not necessarily on each user request:

```env
ENABLE_LIVE_ARCHITECTURE_REFERENCE_REFRESH=true
```

## Architecture release contract

### New defaults

```env
ARCHITECTURE_SYNTHESIS_MODE=reference_constrained
ENABLE_REFERENCE_ARCHITECTURE_RETRIEVAL=true
REQUIRE_REFERENCE_GROUNDING_FOR_COMMON_SYSTEMS=true
ALLOW_UNGROUNDED_TOPOLOGY_CREATION=false
ENABLE_ARCHITECTURE_PATTERN_COMPILER=true
ARCHITECTURE_REFERENCE_RESULT_LIMIT=6
ARCHITECTURE_REFERENCE_RETRY_MAX_ATTEMPTS=2
```

### Final-result behavior

When blockers remain after deterministic closure, bounded model repair, and alternate-reference recovery:

- The request returns `generation_failed`.
- The final/released architecture contains no components or connections.
- The last candidate is retained only as diagnostic/working-candidate metadata.
- The previously active canonical revision is not replaced.
- Downstream artifact generation remains locked.

This prevents `working_architecture` from being mistaken for a completed architecture while retaining progressive visibility during generation.

### Reference-grounding failure

For a common mature system domain, when no relevant approved reference can be retrieved and ungrounded generation is disabled, generation fails before asking the model to invent the topology.

Novel systems can still be supported through an explicit policy/configuration decision rather than an accidental fallback.

## Alternate-reference recovery

When repair reaches a blocked fixed point:

1. Current reference IDs are excluded.
2. Another approved relevant reference set is retrieved.
3. The deterministic pattern compiler is rerun when it owns topology; otherwise the affected topology is regenerated as a bounded reference-based adaptation.
4. Deterministic completion and validation run again.
5. A candidate is accepted only when it monotonically reduces root causes/findings or reaches zero blockers.

This prevents endless repair against a bad initial topology and avoids preserving a substantial-but-invalid graph as the final result.

## Schematic generation gate

Production schematic generation now requires the canonical architecture access gate to pass.

A request payload can no longer bypass the gate merely by setting:

```json
{"allow_working_architecture": true}
```

Working-candidate schematic conversion is available only when both conditions are present:

```env
ENABLE_WORKING_ARCHITECTURE_SCHEMATIC_DEBUG=true
```

and the request explicitly asks for the working-draft mode. The default is `false` and the frontend normal flow does not request it.

The UI now redirects users to architecture repair rather than converting a blocker-bearing candidate.

## ESC bulk-capacitor deterministic materialization

The support-part matcher now recognizes ordinary engineering wording such as:

- bulk capacitor
- bulk capacitance
- low-ESR electrolytic capacitor
- ESC input capacitor
- battery-input capacitor

The first-pass order is now:

1. Resolve BOM selections.
2. Normalize series power switches.
3. Repair unambiguous positive/return harnesses.
4. Materialize required passives.
5. Derive the provisional power budget.
6. Rerun the idempotent harness repair.

For an ESC input-capacitor obligation, Maverick creates a live capacitor component and:

- connects `+` to the actual ESC/battery-input positive net;
- connects `-` to the actual ESC return net;
- associates the part with the target ESC/driver;
- records the nets it spans;
- adds a placement constraint adjacent to the ESC battery pads with minimal loop area;
- records capacitance, voltage, ESR, ripple-current, and temperature grade as evidence/provisional obligations rather than inventing unsupported values.

This repair is deterministic and does not require an LLM call.

## Main modified files

### Backend

- `backend/architecture/service.py`
- `backend/architecture/generation_policy.py`
- `backend/architecture/first_pass_defaults.py`
- `backend/architecture/streaming_fallback.py`
- `backend/architecture/reference_retrieval.py`
- `backend/architecture/reference_sources.json`
- `backend/chatbot_backend.py`
- `backend/schematic_generation.py`
- `backend/tools/build_reference_index.py`
- `backend/.env.example`

### Frontend

- `src/App.jsx`
- `src/ArchitectureAssistant.jsx`
- `src/ArtifactGenerationGate.jsx`

### Tests

- `backend/test_reference_retrieval.py`
- architecture release/streaming/pattern-authority regressions
- ESC first-pass engineering regression
- schematic working-architecture gate regression
- schematic payload and agent integration source tests

## Verification performed

Python compilation succeeded for all changed backend modules.

Focused backend tests:

```text
32 passed
```

Frontend source-level Node tests:

```text
13 passed
```

### Environment limitations

- Flask is not installed in the execution environment, so Flask-dependent endpoint suites could not be collected here.
- The extracted repository contained Windows/incomplete frontend dependencies. A clean `npm ci` was blocked by the available package mirror returning a 404 for the requested Vite package, so a full production Vite build was not rerun.
- The direct Node source/integration tests listed above did run and pass.

## Deployment notes

- Copy the new variables from `backend/.env.example` into the deployment environment.
- Keep `ENABLE_WORKING_ARCHITECTURE_SCHEMATIC_DEBUG=false` in production.
- Run the approved reference-index refresh as a periodic controlled job if live source updates are needed.
- Expand `reference_sources.json` carefully, recording source authority, license, known limitations, and typed topology/support rules.
- Do not add arbitrary search results directly to the production index.
