"""Curated two-layer evidence-to-schematic regression suite.

Layer A is deterministic and CI-safe: all external HTTP/search/browser/component
providers are fake, while Maverick production orchestration remains real.
Layer B is opt-in and uses the public web with no paid API requirement.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

BACKEND = Path(__file__).resolve().parent

DETERMINISTIC_CI_NODE_IDS = [
    # Prompt 1: exact machine-readable failure stage diagnostics.
    "test_electrical_evidence_attempt_diagnostics.py",
    # Prompt 2: provider-neutral search/fetch/browser/parser behavior.
    "test_hardware_evidence_research_service.py",
    "test_hardware_evidence_research_promotion.py",
    # Prompt 3: durable promotion, monotonic state, exact-identity cache boundaries.
    "test_authoritative_evidence_promotion_durability.py",
    # Prompt 4: requirement selection, locks, replacement, composite splitting.
    "test_electrical_selection_requirements.py",
    # Prompt 5: proof-specific unresolved-only retries and no useless rediscovery.
    "test_electrical_proof_work_queue_recovery.py",
    # Prompt 6: progressive DAG/subgraph advancement with strict final release.
    "test_electrical_progressive_realization_dag.py",
    # Prompt 7: phase reservations/checkpoints/resumability under fake clock.
    "test_electrical_phase_budget_reservations.py",
    # Prompt 8: concrete implementation compatibility and localized repair.
    "test_electrical_compatibility_repair.py",
    # Prompt 9: terminal/support/netlist/ERC authority and convergence.
    "test_support_resolution_dispositions.py",
    "test_semantic_netlist_authority.py",
    "test_electrical_finding_dependency_model.py",
    "test_full_architecture_electrical_schematic_convergence.py",
    # Prompt 10: one release-contract fixture spanning selection/retry/repair/stream.
    "test_evidence_to_schematic_full_production_regression.py",
]

PRODUCTION_ORCHESTRATION_NODE_IDS = [
    "test_evidence_to_schematic_full_production_regression.py::test_full_production_contract_selection_retry_repair_to_complete_reviewable",
    "test_full_architecture_electrical_schematic_convergence.py::test_full_route_progressively_converges_0_of_5_to_complete_reviewable",
    "test_full_architecture_electrical_schematic_convergence.py::test_full_route_releases_through_actual_deterministic_schematic_compiler",
]

LIVE_INTEGRATION_NODE_IDS = ["test_evidence_to_schematic_live_integration.py"]


def _run(node_ids: list[str], *, extra_env: dict[str, str] | None = None) -> int:
    env = os.environ.copy()
    env.update(extra_env or {})
    command = [sys.executable, "-m", "pytest", "-q", *node_ids]
    return subprocess.run(command, cwd=BACKEND, env=env, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--layer", choices=("ci", "production", "live", "all"), default="ci")
    args = parser.parse_args(argv)
    if args.layer == "ci":
        return _run(DETERMINISTIC_CI_NODE_IDS)
    if args.layer == "production":
        return _run(PRODUCTION_ORCHESTRATION_NODE_IDS)
    if args.layer == "live":
        return _run(LIVE_INTEGRATION_NODE_IDS, extra_env={"MAVERICK_RUN_LIVE_HARDWARE_EVIDENCE_TESTS": "1"})
    code = _run(DETERMINISTIC_CI_NODE_IDS)
    if code:
        return code
    return _run(LIVE_INTEGRATION_NODE_IDS, extra_env={"MAVERICK_RUN_LIVE_HARDWARE_EVIDENCE_TESTS": "1"})


if __name__ == "__main__":
    raise SystemExit(main())
