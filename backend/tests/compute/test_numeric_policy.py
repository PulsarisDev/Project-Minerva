from pathlib import Path

import pytest

from minerva.compute.numeric_policy import UnsupportedConfiguration, choose_numeric_policy
from minerva.registry import load_registry


REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")


def test_each_operator_declares_default_numeric_policy_and_unsupported_overrides():
    assert len(REGISTRY.operators) == 13
    for operator in REGISTRY.operators:
        assert operator.numeric_policy.default_arithmetic in operator.numeric_policy.supported_arithmetic
        assert operator.numeric_policy.supported_overrides == []
        if operator.verification.evidence_kind == "numeric":
            assert operator.numeric_policy.default_check_config
        selected = choose_numeric_policy(operator, {"arithmetic": operator.numeric_policy.default_arithmetic})
        assert selected.arithmetic == operator.numeric_policy.default_arithmetic
        for field, value in (("working_precision", 30), ("tolerance", "1e-8"), ("seed", 42)):
            with pytest.raises(UnsupportedConfiguration, match=field):
                choose_numeric_policy(operator, {"arithmetic": operator.numeric_policy.default_arithmetic, field: value})


def test_memory_budget_is_rejected_even_when_null_and_approximate_literal_is_preserved():
    operator = REGISTRY.get("algebra.simplify")
    for value in (None, 512):
        with pytest.raises(UnsupportedConfiguration, match="memory_mb"):
            choose_numeric_policy(operator, {"arithmetic": "exact"}, limits={"memory_mb": value})
    selected = choose_numeric_policy(operator, {"arithmetic": "exact"},
                                     arguments={"expression": {"approx": {"value": "1.2345", "precision": "5"}}})
    assert selected.arithmetic == "exact"
