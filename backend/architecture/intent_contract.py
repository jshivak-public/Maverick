"""Legacy compatibility shim.

Prompt-specific architecture profiles were removed. Production generation now
uses a model-authored contract from :mod:`architecture.model_contract`.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple, List


def compile_intent_contract(user_prompt: str) -> Dict[str, Any]:
    """Return an empty legacy marker; no architecture is compiled in Python."""
    return {
        "deprecated": True,
        "contract_source": "model_planning_required",
        "source_prompt": str(user_prompt or ""),
        "required_roles": [],
        "required_connections": [],
    }


def evaluate_intent_contract(
    architecture: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Legacy no-op retained only for stale imports in external callers."""
    return [], {"deprecated": True, "profile_count": 0}


def prompt_contract_text(contract: Mapping[str, Any]) -> str:
    return "Prompt-specific Python architecture profiles are disabled; use the model-authored planning contract."
