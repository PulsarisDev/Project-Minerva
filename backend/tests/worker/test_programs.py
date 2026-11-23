from pathlib import Path

from minerva.ir import parse_task
from minerva.worker.programs import build_program
from minerva.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")


def test_simplify_program_checks_symbolic_identity():
    task = parse_task(
        {"operator": "simplify", "inputs": {"expr": {"head": "Plus", "args": ["x", 1]}}},
        REGISTRY,
    )
    program = build_program(task, assumptions=[], definitions=[])
    assert "FullSimplify[Plus[x, 1]" in program
    assert "FullSimplify[res - (Plus[x, 1])" in program
    assert '"verified"' in program
    assert '"failed"' in program


def test_pde_program_stays_symbolic_and_reports_no_closed_form():
    task = parse_task(
        {
            "operator": "pde",
            "inputs": {
                "equation": {"head": "Equal", "args": ["u", 0]},
                "func": "u",
                "vars": ["x", "t"],
                "conditions": {"head": "Equal", "args": ["u", 0]},
            },
        },
        REGISTRY,
    )
    program = build_program(task, assumptions=[], definitions=[])
    assert "DSolve[" in program
    assert "NDSolve" not in program
    assert "no_closed_form" in program
    assert "insufficient_parameters" not in program


def test_referenced_definition_is_injected_and_assumptions_are_attached():
    task = parse_task(
        {"operator": "simplify", "inputs": {"expr": {"ref": "f1"}}},
        REGISTRY,
    )
    program = build_program(
        task,
        assumptions=['Greater[m, 0]'],
        definitions=["f[x_] := x^2"],
        resolved={"f1": "f[x]"},
    )
    assert "f[x_] := x^2" in program
    assert "Greater[m, 0]" in program
    assert "f[x]" in program
