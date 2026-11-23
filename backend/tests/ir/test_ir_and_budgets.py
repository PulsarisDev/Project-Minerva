from pathlib import Path

import pytest

from minerva.ir import IRError, parse_task
from minerva.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")


def test_structured_expression_emits_controlled_wolfram():
    task = parse_task(
        {
            "operator": "simplify",
            "inputs": {"expr": {"head": "Plus", "args": ["x", 1]}},
        },
        REGISTRY,
    )
    assert task.wolfram_form("expr") == "Plus[x, 1]"


def test_user_function_application_uses_the_same_name_rule_as_symbols():
    task = parse_task(
        {
            "operator": "simplify",
            "inputs": {"expr": {"head": "u", "args": ["x"]}},
        },
        REGISTRY,
    )
    assert task.wolfram_form("expr") == "u[x]"


def test_raw_wolfram_commands_are_rejected_before_execution():
    for head in ("Run", "Import", "ToExpression", "Get", "Needs"):
        with pytest.raises(IRError, match="whitelist"):
            parse_task(
                {"operator": "simplify", "inputs": {"expr": {"head": head, "args": ["x"]}}},
                REGISTRY,
            )


def test_unknown_operator_is_rejected():
    with pytest.raises(IRError, match="unknown operator"):
        parse_task({"operator": "teleport", "inputs": {}}, REGISTRY)


def test_working_precision_above_64_fails_before_execution():
    with pytest.raises(IRError, match="working_precision"):
        parse_task(
            {
                "operator": "simplify",
                "inputs": {"expr": "x"},
                "parameters": {"working_precision": 65},
            },
            REGISTRY,
        )


def test_matrix_larger_than_order_64_is_rejected():
    matrix = [[0] * 65 for _ in range(65)]
    with pytest.raises(IRError, match="matrix_order"):
        parse_task(
            {"operator": "eigensystem", "inputs": {"matrix": matrix}},
            REGISTRY,
        )


def test_expression_deeper_than_32_is_rejected():
    expr: object = "x"
    for _ in range(33):
        expr = {"head": "Sin", "args": [expr]}
    with pytest.raises(IRError, match="expression_depth"):
        parse_task({"operator": "simplify", "inputs": {"expr": expr}}, REGISTRY)


def test_record_references_stay_unresolved_until_the_harness_supplies_them():
    task = parse_task(
        {
            "operator": "simplify",
            "session_id": "s1",
            "inputs": {"expr": {"ref": "r1"}},
            "save_as": "simplified",
        },
        REGISTRY,
    )
    assert task.session_id == "s1"
    assert task.references() == {"expr": "r1"}
    assert task.save_as == "simplified"
