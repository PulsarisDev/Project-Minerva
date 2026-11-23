from pathlib import Path

import pytest

from minerva.registry import RegistryError, load_registry

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "registry" / "operators.yaml"

EXPECTED = (
    "simplify",
    "substitute",
    "differentiate",
    "integrate",
    "solve",
    "linear_solve",
    "eigensystem",
    "series",
    "limit",
    "ode",
    "extrema",
    "fourier",
    "pde",
)


def test_registry_exposes_exactly_the_thirteen_v1_operators():
    registry = load_registry(REGISTRY)
    assert tuple(operator.name for operator in registry.operators) == EXPECTED


def test_lookup_returns_the_operators_own_verification_configuration():
    registry = load_registry(REGISTRY)
    operator = registry.get("integrate")
    assert operator.verification.mode == "indefinite_differentiate_definite_numeric"
    assert operator.template == "integrate"
    assert {parameter.name for parameter in operator.parameters} >= {"expr", "var"}


def test_duplicate_operator_names_fail_before_the_registry_is_ready(tmp_path: Path):
    source = tmp_path / "operators.yaml"
    source.write_text(
        """
operators:
  - name: simplify
    description: a
    parameters: []
    template: simplify
    verification: {mode: symbolic_identity}
  - name: simplify
    description: b
    parameters: []
    template: simplify
    verification: {mode: symbolic_identity}
""",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="duplicate"):
        load_registry(source)


def test_missing_verification_configuration_fails_closed(tmp_path: Path):
    source = tmp_path / "operators.yaml"
    source.write_text(
        """
operators:
  - name: simplify
    description: a
    parameters: []
    template: simplify
""",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="verification"):
        load_registry(source)
