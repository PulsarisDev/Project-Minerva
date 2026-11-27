from pathlib import Path

import pytest

from minerva.ir.models import IRError, TaskRequest, parse_ast
from minerva.ir.validator import extract_domain, validate_task
from minerva.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
SYMBOLS = {
    "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    "sym_y": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    "sym_u": {"display_name": "u", "kind": "function_symbol", "arity": 2, "domain": "reals"},
}


def _request(operator: str, arguments: dict, **overrides):
    payload = {
        "ir_version": "minerva.task/2",
        "operator": {"id": operator, "version": "1"},
        "arguments": arguments,
        "publish": {"ports": [REGISTRY.get(operator).ports[0].name]},
        "context": {"symbols": SYMBOLS},
    }
    payload.update(overrides)
    return TaskRequest.model_validate(payload)


def test_registered_call_is_accepted_and_raw_wolfram_heads_are_rejected():
    node = parse_ast({"call": "add", "args": [{"sym": "sym_x"}, {"int": "1"}]})
    assert node["call"] == "add"
    for name in ("Run", "Import", "ToExpression", "Get", "Needs"):
        with pytest.raises(IRError, match="whitelist"):
            parse_ast({"call": name, "args": [{"sym": "sym_x"}]})


def test_working_precision_matrix_order_and_depth_fail_before_execution():
    with pytest.raises(IRError, match="working_precision"):
        validate_task(
            _request("algebra.simplify", {"expression": {"sym": "sym_x"}}, evaluation={"working_precision": 65}),
            REGISTRY.get("algebra.simplify"),
            symbols=SYMBOLS,
        )
    matrix = [[{"int": "0"} for _ in range(65)] for _ in range(65)]
    with pytest.raises(IRError, match="matrix_order"):
        validate_task(
            _request("linalg.eigensystem", {"matrix": {"matrix": matrix}}),
            REGISTRY.get("linalg.eigensystem"),
            symbols=SYMBOLS,
        )
    expr: object = {"sym": "sym_x"}
    for _ in range(33):
        expr = {"call": "sin", "args": [expr]}
    with pytest.raises(IRError, match="expression_depth"):
        validate_task(
            _request("algebra.simplify", {"expression": expr}),
            REGISTRY.get("algebra.simplify"),
            symbols=SYMBOLS,
        )


def test_space_conflict_is_rejected_even_when_bases_are_unknown():
    left = {"vector": [{"int": "1"}], "space_id": "spin"}
    right = {"vector": [{"int": "1"}], "space_id": "orbital"}
    with pytest.raises(IRError, match="space_id"):
        validate_task(
            _request("algebra.simplify", {"expression": {"call": "add", "args": [left, right]}}),
            REGISTRY.get("algebra.simplify"),
            symbols=SYMBOLS,
        )


def test_unknown_basis_is_not_compatible_with_a_declared_basis():
    left = {"matrix": [[{"int": "1"}]], "space_id": "space", "basis": "sz"}
    right = {"vector": [{"int": "1"}], "space_id": "space"}
    with pytest.raises(IRError, match="basis"):
        validate_task(
            _request("linalg.linear_solve", {"matrix": left, "rhs": right}),
            REGISTRY.get("linalg.linear_solve"),
            symbols=SYMBOLS,
        )


def test_piecewise_domain_stays_on_its_branch():
    node = parse_ast(
        {
            "piecewise": {
                "branches": [
                    {
                        "expr": {"call": "div", "args": [{"int": "1"}, {"sym": "sym_x"}]},
                        "condition": {"call": "neq", "args": [{"sym": "sym_x"}, {"int": "0"}]},
                    }
                ],
                "default": {"int": "0"},
            }
        }
    )
    report = extract_domain(node)
    assert report.known()
    assert report.constraints == []
    assert report.branches[0]["constraints"][0]["call"] == "neq"


def test_negative_power_keeps_principal_power_and_nonzero_constraint():
    node = parse_ast({"call": "pow", "args": [{"sym": "sym_x"}, {"int": "-1"}]})
    report = extract_domain(node)
    assert node["call"] == "pow"
    assert report.constraints == [{"call": "neq", "args": [{"sym": "sym_x"}, {"int": "0"}]}]


def test_series_inputs_follow_the_operator_whitelist():
    record = {"record_id": "rec_series", "kind": "series", "series_semantics": "formal_power_series"}
    request = _request(
        "calculus.limit",
        {"expression": {"input": "expression"}, "variable": "sym_x", "point": {"int": "0"}},
        inputs={"expression": {"record_id": "rec_series"}},
    )
    with pytest.raises(IRError, match="series"):
        validate_task(request, REGISTRY.get("calculus.limit"), symbols=SYMBOLS, input_records={"expression": record})
    diff = _request(
        "calculus.differentiate",
        {"expression": {"input": "expression"}, "variable": "sym_x"},
        inputs={"expression": {"record_id": "rec_series"}},
    )
    with pytest.raises(IRError, match="series"):
        validate_task(
            diff,
            REGISTRY.get("calculus.differentiate"),
            symbols=SYMBOLS,
            input_records={"expression": record},
        )


def test_limits_can_be_tightened_but_not_raised_above_the_server_cap():
    with pytest.raises(IRError, match="wall_time_ms"):
        validate_task(
            _request("algebra.simplify", {"expression": {"sym": "sym_x"}}, limits={"wall_time_ms": 120001}),
            REGISTRY.get("algebra.simplify"),
            symbols=SYMBOLS,
        )
    result = validate_task(
        _request("algebra.simplify", {"expression": {"sym": "sym_x"}}, limits={"wall_time_ms": 1000}),
        REGISTRY.get("algebra.simplify"),
        symbols=SYMBOLS,
    )
    assert result["limits"]["wall_time_ms"] == 1000


def test_two_symbols_may_share_a_display_name_when_their_ids_differ():
    validate_task(
        _request("algebra.simplify", {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_y"}]}}),
        REGISTRY.get("algebra.simplify"),
        symbols=SYMBOLS,
    )


def test_derivative_at_is_distinct_from_expression_diff():
    node = parse_ast(
        {"derivative_at": {"func": {"sym": "sym_u"}, "orders": [1, 0], "args": [{"int": "0"}, {"sym": "sym_x"}]}}
    )
    validate_task(
        _request("diffeq.pde", {
            "equation": node,
            "function_symbol": "sym_u",
            "variables": ["sym_x", "sym_y"],
            "conditions": {"call": "eq", "args": [{"sym": "sym_u"}, {"int": "0"}]},
        }),
        REGISTRY.get("diffeq.pde"),
        symbols=SYMBOLS,
    )
