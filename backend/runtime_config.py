"""Small, typed environment readers used by production-facing modules.

Environment variables are strings.  Treating a non-empty value such as
``"false"`` as truthy is a common source of security and release-condition
bugs, so boolean parsing is deliberately strict and centralized here.
"""

from __future__ import annotations

import os
from typing import Iterable

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def env_bool(name: str, default: bool = False, *, strict: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return bool(default)
    value = str(raw).strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    if strict:
        raise RuntimeError(
            f"{name} must be one of: 1, 0, true, false, yes, no, on, off."
        )
    return bool(default)


def env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(name)
    try:
        value = int(str(default if raw is None else raw).strip())
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"{name} must be an integer.") from error
    if minimum is not None and value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise RuntimeError(f"{name} must be at most {maximum}.")
    return value


def env_csv(name: str, default: Iterable[str] = ()) -> tuple[str, ...]:
    raw = os.getenv(name)
    values = default if raw is None else str(raw).split(",")
    return tuple(item.strip() for item in values if str(item).strip())


def environment_name() -> str:
    return str(os.getenv("MAVERICK_ENV", "development")).strip().lower() or "development"


def is_production() -> bool:
    return environment_name() in {"production", "prod"}
