from pathlib import Path

import pytest

from minerva.registry import RegistryError, load_registry

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "registry" / "operators.yaml"

EXPECTED = (
    "algebra.simplify",
    "algebra.substitute",
    "algebra.solve",
    "calculus.differentiate",
    "calculus.integrate",
    "calculus.series",
    "calculus.limit",
    "calculus.extrema",
    "linalg.linear_solve",
    "linalg.eigensystem",
    "diffeq.ode",
    "diffeq.pde",
    "transform.fourier",
)


def test_registry_exposes_exactly_the_thirteen_namespaced_operators():
    registry = load_registry(REGISTRY)
    assert tuple(operator.id for operator in registry.operators) == EXPECTED
    assert {operator.version for operator in registry.operators} == {"1"}
    assert all(operator.engine_object_adapters == [] for operator in registry.operators)


def test_lookup_returns_ports_series_rules_and_verification():
    registry = load_registry(REGISTRY)
    series = registry.get("calculus.series", "1")
    assert series.verification.method == "series_coefficients"
    assert series.ports[0].name == "series"
    assert series.ports[0].kinds == ["series"]
    assert series.conditions.kind == "series"
    simplify = registry.get("algebra.simplify")
    assert simplify.series.admits is True
    assert "mul" in simplify.series.operations
    assert registry.get("calculus.differentiate").series.admits is False
    eigensystem = registry.get("linalg.eigensystem")
    assert eigensystem.ports[0].relation == "eigensystem"


def test_duplicate_operator_ids_fail_before_the_registry_is_ready(tmp_path: Path):
    source = tmp_path / "operators.yaml"
    source.write_text(
        """
operators:
  - id: algebra.simplify
    version: "1"
    description: a
    arguments: []
    ports: [{name: result, kinds: [expression], relation: equivalent}]
    template: simplify
    conditions: {kind: inherit}
    series: {admits: false, semantics: [], operations: []}
    verification: {mode: symbolic_identity, method: symbolic_identity, method_version: "1", evidence_kind: symbolic, scope: full}
    engine_object_adapters: []
  - id: algebra.simplify
    version: "1"
    description: b
    arguments: []
    ports: [{name: result, kinds: [expression], relation: equivalent}]
    template: simplify
    conditions: {kind: inherit}
    series: {admits: false, semantics: [], operations: []}
    verification: {mode: symbolic_identity, method: symbolic_identity, method_version: "1", evidence_kind: symbolic, scope: full}
    engine_object_adapters: []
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
  - id: algebra.simplify
    version: "1"
    description: a
    arguments: []
    ports: []
    template: simplify
    conditions: {kind: inherit}
    series: {admits: false}
""",
        encoding="utf-8",
    )
    with pytest.raises(RegistryError, match="verification"):
        load_registry(source)
