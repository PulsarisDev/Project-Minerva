"""Select only numeric settings actually implemented by an operator."""

from __future__ import annotations

from typing import Any

from minerva.compute.models import NumericPolicy
from minerva.registry import OperatorSpec


class UnsupportedConfiguration(ValueError):
    code = "unsupported_configuration"

    def __init__(self, message: str, *, field: str) -> None:
        super().__init__(message)
        self.field = field


def choose_numeric_policy(
    operator: OperatorSpec,
    evaluation: dict[str, Any],
    *,
    limits: dict[str, Any] | None = None,
    arguments: dict[str, Any] | None = None,
) -> NumericPolicy:
    if limits is not None and "memory_mb" in limits:
        raise UnsupportedConfiguration("memory_mb is not supported", field="memory_mb")
    supported = operator.numeric_policy.supported_overrides
    for name in ("working_precision", "tolerance", "seed"):
        if evaluation.get(name) is not None and name not in supported:
            raise UnsupportedConfiguration(f"{name} is not supported by {operator.id}", field=name)
    arithmetic = evaluation.get("arithmetic", operator.numeric_policy.default_arithmetic)
    if arithmetic not in operator.numeric_policy.supported_arithmetic:
        raise UnsupportedConfiguration(
            f"arithmetic={arithmetic} is not supported by {operator.id}", field="arithmetic",
        )
    return NumericPolicy(
        arithmetic=arithmetic,
        working_precision=evaluation.get("working_precision"),
        tolerance=evaluation.get("tolerance"),
        seed=evaluation.get("seed"),
        check_config=operator.numeric_policy.default_check_config,
    )
