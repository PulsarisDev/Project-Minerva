"""Validated millisecond limits and cumulative condition accounting."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from minerva.compute.canonical import DEFAULT_LIMITS
from minerva.compute.models import EffectiveLimits


class BudgetError(ValueError):
    pass


def resolve_limits(
    requested: Mapping[str, Any],
    *,
    server_caps: Mapping[str, int] = DEFAULT_LIMITS,
) -> EffectiveLimits:
    if "memory_mb" in requested:
        raise BudgetError("memory_mb is unsupported")
    unknown = set(requested) - set(DEFAULT_LIMITS)
    if unknown:
        raise BudgetError(f"unknown limits: {', '.join(sorted(unknown))}")
    for name in DEFAULT_LIMITS:
        cap = server_caps[name]
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            raise BudgetError(f"invalid server cap: {name}")
        value = requested.get(name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > cap):
            raise BudgetError(f"{name} must be a positive integer no greater than {cap}")
    values = {
        name: requested[name] if requested.get(name) is not None else server_caps[name]
        for name in DEFAULT_LIMITS
    }
    if requested.get("condition_total_ms") is None:
        values["condition_total_ms"] = min(values["condition_total_ms"], values["wall_time_ms"])
    elif values["condition_total_ms"] > values["wall_time_ms"]:
        raise BudgetError("condition_total_ms exceeds wall_time_ms")
    if requested.get("condition_query_ms") is None:
        values["condition_query_ms"] = min(values["condition_query_ms"], values["condition_total_ms"])
    elif values["condition_query_ms"] > values["condition_total_ms"]:
        raise BudgetError("condition_query_ms exceeds condition_total_ms")
    return EffectiveLimits.model_validate(values)


class ConditionBudget:
    def __init__(self, *, total_ms: int, query_ms: int, clock: Callable[[], float] = time.monotonic) -> None:
        if isinstance(total_ms, bool) or isinstance(query_ms, bool) or total_ms <= 0 or query_ms <= 0 or query_ms > total_ms:
            raise BudgetError("invalid condition budget")
        self.total_ms = total_ms
        self.query_ms = query_ms
        self.clock = clock
        self.spent_ms = 0.0
        self._started: float | None = None

    def begin_query(self) -> float | None:
        if self._started is not None:
            raise BudgetError("condition query already active")
        remaining_ms = self.total_ms - self.spent_ms
        if remaining_ms <= 0:
            return None
        self._started = self.clock()
        return min(self.query_ms, remaining_ms) / 1000.0

    def end_query(self) -> None:
        if self._started is None:
            raise BudgetError("condition query not active")
        elapsed_ms = max(0.0, (self.clock() - self._started) * 1000.0)
        self.spent_ms += elapsed_ms
        self._started = None
