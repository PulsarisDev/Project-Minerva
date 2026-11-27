import uuid

import pytest

pytestmark = pytest.mark.wolfram

SYMBOLS = {
    "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    "sym_y": {"display_name": "y", "kind": "scalar", "domain": "reals"},
    "sym_u": {"display_name": "u", "kind": "function_symbol", "arity": 1, "domain": "reals"},
}


def run(worker, operator: str, arguments: dict, port: str):
    result = worker.run(
        {
            "ir_version": "minerva.task/2",
            "context": {"symbols": SYMBOLS},
            "operator": {"id": operator, "version": "1"},
            "arguments": arguments,
            "publish": {"ports": [port]},
        }
    )
    assert result["execution_status"] == "succeeded", result
    assert result["outputs"][port]["acceptance_status"] == "accepted", result
    return result


def test_simplify_substitute_and_solve(worker):
    simplified = run(worker, "algebra.simplify", {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}}, "result")
    assert simplified["solver_outcome"] == "computed"
    run(
        worker,
        "algebra.substitute",
        {
            "expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]},
            "rules": [{"target_sym": "sym_x", "replacement": {"int": "3"}}],
        },
        "result",
    )
    empty = run(
        worker,
        "algebra.solve",
        {
            "equations": {"call": "eq", "args": [{"call": "add", "args": [{"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, {"int": "1"}]}, {"int": "0"}]},
            "variables": ["sym_x"],
        },
        "solutions",
    )
    assert empty["solver_outcome"] == "empty_solution_set"


def test_calculus_operators(worker):
    run(worker, "calculus.differentiate", {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x"}, "derivative")
    run(worker, "calculus.integrate", {"expression": "sym_x", "variable": "sym_x"}, "integral")
    definite = run(
        worker,
        "calculus.integrate",
        {"expression": {"int": "1"}, "variable": "sym_x", "lower": {"int": "0"}, "upper": {"int": "1"}},
        "integral",
    )
    assert definite["outputs"]["integral"]["acceptance_status"] == "accepted"
    series = run(
        worker,
        "calculus.series",
        {"expression": {"call": "exp", "args": [{"sym": "sym_x"}]}, "variable": "sym_x", "point": {"int": "0"}, "max_power": 2},
        "series",
    )
    assert series["outputs"]["series"]["kind"] == "series"
    run(worker, "calculus.limit", {"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}}, "limit")
    run(worker, "calculus.extrema", {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variables": ["sym_x"]}, "critical_points")


def test_series_limit_of_formal_series_is_rejected_before_execution(worker):
    result = worker.run(
        {
            "ir_version": "minerva.task/2",
            "context": {"symbols": SYMBOLS},
            "operator": {"id": "calculus.limit", "version": "1"},
            "inputs": {"expression": {"record_id": "missing"}},
            "arguments": {"expression": {"input": "expression"}, "variable": "sym_x", "point": {"int": "0"}},
            "publish": {"ports": ["limit"]},
        }
    )
    assert result["execution_status"] == "validation_failed"


CASES = [
    ("algebra.simplify", {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"int": "0"}]}}, "result"),
    ("algebra.simplify", {"expression": {"call": "mul", "args": [{"int": "1"}, {"sym": "sym_x"}]}}, "result"),
    ("algebra.substitute", {"expression": {"sym": "sym_x"}, "rules": [{"target_sym": "sym_x", "replacement": {"int": "0"}}]}, "result"),
    (
        "algebra.substitute",
        {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}, "rules": [{"target_sym": "sym_x", "replacement": {"int": "2"}}]},
        "result",
    ),
    (
        "algebra.solve",
        {"equations": {"call": "eq", "args": [{"sym": "sym_x"}, {"int": "1"}]}, "variables": ["sym_x"]},
        "solutions",
    ),
    (
        "algebra.solve",
        {"equations": {"call": "eq", "args": [{"call": "add", "args": [{"sym": "sym_x"}, {"int": "1"}]}, {"int": "2"}]}, "variables": ["sym_x"]},
        "solutions",
    ),
    ("calculus.differentiate", {"expression": {"sym": "sym_x"}, "variable": "sym_x"}, "derivative"),
    ("calculus.differentiate", {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}, "variable": "sym_x"}, "derivative"),
    ("calculus.integrate", {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x"}, "integral"),
    ("calculus.series", {"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}, "max_power": 2}, "series"),
    ("calculus.series", {"expression": {"int": "1"}, "variable": "sym_x", "point": {"int": "0"}, "max_power": 1}, "series"),
    ("calculus.limit", {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x", "point": {"int": "0"}}, "limit"),
    ("calculus.limit", {"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}, "direction": "right"}, "limit"),
    ("calculus.extrema", {"expression": {"call": "pow", "args": [{"call": "sub", "args": [{"sym": "sym_x"}, {"int": "1"}]}, {"int": "2"}]}, "variables": ["sym_x"]}, "critical_points"),
    (
        "calculus.extrema",
        {
            "expression": {"call": "add", "args": [{"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, {"call": "pow", "args": [{"sym": "sym_y"}, {"int": "2"}]}]},
            "variables": ["sym_x", "sym_y"],
        },
        "critical_points",
    ),
]


@pytest.mark.parametrize(("operator", "arguments", "port"), CASES)
def test_each_algebra_and_calculus_operator_has_several_accepted_results(worker, operator, arguments, port):
    run(worker, operator, arguments, port)


def _session(worker):
    session = worker.harness.create_session()
    worker.harness.create_context_revision(session, expected_revision=0, symbols=SYMBOLS, shared_assumptions=[])
    return session


def test_function_body_uses_the_reconstruction_symbol(worker):
    session = worker.harness.create_session()
    symbols = {**SYMBOLS, "sym_k": {"display_name": "k", "kind": "scalar", "domain": "reals"}}
    worker.harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[])
    source = worker.harness.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"defines": "sym_k", "value": {"int": "10"}},
    )
    function = worker.harness.register_record(
        session,
        context_revision=1,
        kind="function",
        payload={"parameters": [{"id": "u", "type": "scalar"}], "body": {"call": "add", "args": [{"param": "u"}, {"sym": "sym_k"}]}},
        reconstruction_dependencies=[source.record_id],
    )
    result = worker.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": f"use-k-{uuid.uuid4().hex[:8]}",
            "session_id": session,
            "context": {"revision": 1},
            "operator": {"id": "algebra.simplify", "version": "1"},
            "inputs": {"expression": {"record_id": function.record_id}},
            "arguments": {"expression": {"apply": {"func": {"input": "expression"}, "args": [{"int": "2"}]}}},
            "publish": {"ports": ["result"]},
        }
    )
    assert result["execution_status"] == "succeeded", result
    stored = worker.harness.read_record(session, result["outputs"]["result"]["record_id"], role="premise")
    assert stored.payload == {"int": "12"}


def test_simplify_of_a_series_keeps_the_series_and_blocks_direct_calculus(worker):
    session = _session(worker)
    series = worker.harness.register_record(
        session,
        context_revision=1,
        kind="series",
        payload={
            "variable": "sym_x",
            "point": {"int": "0"},
            "series_semantics": "formal_power_series",
            "order": 1,
            "terms": [{"power": {"int": "0"}, "coefficient": {"call": "add", "args": [{"int": "1"}, {"int": "1"}]}}],
            "remainder_order": 1,
        },
    )
    simplified = worker.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": f"series-simplify-{uuid.uuid4().hex[:8]}",
            "session_id": session,
            "context": {"revision": 1},
            "operator": {"id": "algebra.simplify", "version": "1"},
            "inputs": {"expression": {"record_id": series.record_id}},
            "arguments": {"expression": {"input": "expression"}},
            "publish": {"ports": ["result"]},
        }
    )
    assert simplified["execution_status"] == "succeeded", simplified
    stored = worker.harness.read_record(session, simplified["outputs"]["result"]["record_id"], role="verification_subject")
    assert stored.kind == "series"
    assert stored.series_semantics == "formal_power_series"
    assert stored.payload["remainder_order"] == 1
    blocked = worker.run(
        {
            "ir_version": "minerva.task/2",
            "session_id": session,
            "context": {"revision": 1},
            "operator": {"id": "calculus.differentiate", "version": "1"},
            "inputs": {"expression": {"record_id": series.record_id}},
            "arguments": {"expression": {"input": "expression"}, "variable": "sym_x"},
            "publish": {"ports": ["derivative"]},
        }
    )
    assert blocked["execution_status"] == "validation_failed"
    limited = worker.run(
        {
            "ir_version": "minerva.task/2",
            "session_id": session,
            "context": {"revision": 1},
            "operator": {"id": "calculus.limit", "version": "1"},
            "inputs": {"expression": {"record_id": series.record_id}},
            "arguments": {"expression": {"input": "expression"}, "variable": "sym_x", "point": {"int": "0"}},
            "publish": {"ports": ["limit"]},
        }
    )
    assert limited["execution_status"] == "validation_failed"
