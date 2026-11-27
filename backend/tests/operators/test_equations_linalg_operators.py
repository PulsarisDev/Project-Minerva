import uuid

import pytest

from minerva.worker import Worker

pytestmark = pytest.mark.wolfram

SYMBOLS = {
    "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    "sym_t": {"display_name": "t", "kind": "scalar", "domain": "reals"},
    "sym_u": {"display_name": "u", "kind": "function_symbol", "arity": 2, "domain": "reals"},
}


def run(worker: Worker, operator: str, arguments: dict, port: str):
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
    return result


def test_linear_algebra_and_transforms(worker: Worker):
    solved = run(
        worker,
        "linalg.linear_solve",
        {"matrix": {"matrix": [[{"int": "1"}, {"int": "0"}], [{"int": "0"}, {"int": "1"}]]}, "rhs": {"vector": [{"int": "2"}, {"int": "3"}]}},
        "solution",
    )
    assert solved["outputs"]["solution"]["acceptance_status"] == "accepted"
    spectrum = run(worker, "linalg.eigensystem", {"matrix": {"matrix": [[{"int": "2"}, {"int": "0"}], [{"int": "0"}, {"int": "2"}]]}}, "eigensystem")
    assert spectrum["outputs"]["eigensystem"]["kind"] == "eigensystem"
    assert spectrum["outputs"]["eigensystem"]["relation"] == "eigensystem"
    run(
        worker,
        "transform.fourier",
        {"expression": {"call": "exp", "args": [{"call": "neg", "args": [{"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}]}]}, "variable": "sym_x", "frequency_variable": "sym_t"},
        "transform",
    )


def _gaussian(scale: dict) -> dict:
    return {"call": "exp", "args": [{"call": "neg", "args": [{"call": "mul", "args": [scale, {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}]}]}]}


CASES = [
    (
        "linalg.linear_solve",
        {"matrix": {"matrix": [[{"int": "2"}]]}, "rhs": {"vector": [{"int": "4"}]}},
        "solution",
    ),
    (
        "linalg.linear_solve",
        {"matrix": {"matrix": [[{"int": "1"}, {"int": "1"}], [{"int": "0"}, {"int": "1"}]]}, "rhs": {"vector": [{"int": "3"}, {"int": "1"}]}},
        "solution",
    ),
    ("linalg.eigensystem", {"matrix": {"matrix": [[{"int": "1"}, {"int": "0"}], [{"int": "0"}, {"int": "3"}]]}}, "eigensystem"),
    ("linalg.eigensystem", {"matrix": {"matrix": [[{"int": "1"}, {"int": "1"}], [{"int": "0"}, {"int": "2"}]]}}, "eigensystem"),
    ("transform.fourier", {"expression": _gaussian({"int": "2"}), "variable": "sym_x", "frequency_variable": "sym_t"}, "transform"),
    ("transform.fourier", {"expression": _gaussian({"rational": ["1", "2"]}), "variable": "sym_x", "frequency_variable": "sym_t"}, "transform"),
]


@pytest.mark.parametrize(("operator", "arguments", "port"), CASES)
def test_each_equation_operator_has_several_accepted_results(worker: Worker, operator, arguments, port):
    result = run(worker, operator, arguments, port)
    assert result["outputs"][port]["acceptance_status"] == "accepted", result


def _ode(equation: dict, conditions: dict | None = None) -> dict:
    arguments = {"equation": equation, "function_symbol": "sym_u", "variable": "sym_x"}
    if conditions is not None:
        arguments["conditions"] = conditions
    return arguments


def _derivative(orders: list[int], args: list[dict]) -> dict:
    return {"derivative_at": {"func": {"sym": "sym_u"}, "orders": orders, "args": args}}


def _apply(args: list[dict]) -> dict:
    return {"apply": {"func": {"sym": "sym_u"}, "args": args}}


def _eq(left: dict, right: dict) -> dict:
    return {"call": "eq", "args": [left, right]}


def _session_task(worker: Worker, operator: str, arguments: dict, port: str, limits: dict | None = None):
    session = worker.harness.create_session()
    worker.harness.create_context_revision(session, expected_revision=0, symbols=SYMBOLS, shared_assumptions=[])
    payload = {
        "ir_version": "minerva.task/2",
        "task_id": uuid.uuid4().hex,
        "session_id": session,
        "context": {"revision": 1},
        "operator": {"id": operator, "version": "1"},
        "arguments": arguments,
        "publish": {"ports": [port]},
    }
    if limits is not None:
        payload["limits"] = limits
    return worker.run(payload), session


def test_ode_and_pde_back_substitution(worker: Worker):
    growth, growth_session = _session_task(
        worker,
        "diffeq.ode",
        _ode(_eq(_derivative([1], [{"sym": "sym_x"}]), _apply([{"sym": "sym_x"}]))),
        "solutions",
    )
    assert growth["execution_status"] == "succeeded", growth
    assert growth["solver_outcome"] == "computed", growth
    assert growth["outputs"]["solutions"]["acceptance_status"] == "accepted", growth
    record = worker.harness.read_record(growth_session, growth["outputs"]["solutions"]["record_id"], role="premise")
    assert record.kind == "solution_set"
    assert any(parameter["kind"] == "integration_constant" for branch in record.payload["branches"] for parameter in branch["parameters"])
    initial, _session = _session_task(
        worker,
        "diffeq.ode",
        _ode(
            _eq(_derivative([1], [{"sym": "sym_x"}]), {"int": "0"}),
            _eq(_apply([{"int": "0"}]), {"int": "1"}),
        ),
        "solutions",
    )
    assert initial["solver_outcome"] == "computed", initial
    assert initial["outputs"]["solutions"]["acceptance_status"] == "accepted", initial
    resting = run(worker, "diffeq.ode", _ode(_eq(_derivative([1], [{"sym": "sym_x"}]), {"int": "0"})), "solutions")
    assert resting["solver_outcome"] == "computed"
    assert resting["outputs"]["solutions"]["acceptance_status"] == "accepted"
    determined, _determined = _session_task(
        worker,
        "diffeq.pde",
        {
            "equation": _eq(_derivative([1, 0], [{"sym": "sym_x"}, {"sym": "sym_t"}]), {"int": "0"}),
            "function_symbol": "sym_u",
            "variables": ["sym_x", "sym_t"],
            "conditions": _eq(_apply([{"int": "0"}, {"sym": "sym_t"}]), {"int": "0"}),
        },
        "solutions",
    )
    assert determined["solver_outcome"] == "computed", determined
    assert determined["outputs"]["solutions"]["acceptance_status"] == "accepted", determined
    arbitrary, arbitrary_session = _session_task(
        worker,
        "diffeq.pde",
        {
            "equation": _eq(_derivative([1, 0], [{"sym": "sym_x"}, {"sym": "sym_t"}]), {"int": "0"}),
            "function_symbol": "sym_u",
            "variables": ["sym_x", "sym_t"],
            "conditions": _eq(_apply([{"int": "1"}, {"sym": "sym_t"}]), _apply([{"int": "0"}, {"sym": "sym_t"}])),
        },
        "solutions",
    )
    assert arbitrary["solver_outcome"] == "computed", arbitrary
    assert arbitrary["outputs"]["solutions"]["acceptance_status"] == "accepted", arbitrary
    arbitrary_record = worker.harness.read_record(arbitrary_session, arbitrary["outputs"]["solutions"]["record_id"], role="premise")
    assert any(parameter["kind"] == "arbitrary_function" for branch in arbitrary_record.payload["branches"] for parameter in branch["parameters"])
    unsolved, _unsolved = _session_task(
        worker,
        "diffeq.pde",
        {
            "equation": _eq(
                _derivative([1, 1], [{"sym": "sym_x"}, {"sym": "sym_t"}]),
                {"call": "pow", "args": [_apply([{"sym": "sym_x"}, {"sym": "sym_t"}]), {"int": "2"}]},
            ),
            "function_symbol": "sym_u",
            "variables": ["sym_x", "sym_t"],
            "conditions": _eq(_apply([{"int": "0"}, {"sym": "sym_t"}]), {"int": "0"}),
        },
        "solutions",
    )
    assert unsolved["execution_status"] == "succeeded", unsolved
    assert unsolved["solver_outcome"] == "no_symbolic_solution_found", unsolved
    assert unsolved["output_commit_status"] == "not_committed"
    missing = worker.run(
        {
            "ir_version": "minerva.task/2",
            "context": {"symbols": SYMBOLS},
            "operator": {"id": "diffeq.pde", "version": "1"},
            "arguments": {"equation": {"sym": "sym_u"}, "function_symbol": "sym_u", "variables": ["sym_x", "sym_t"]},
            "publish": {"ports": ["solutions"]},
        }
    )
    assert missing["execution_status"] == "validation_failed"
    assert missing["reason_code"] == "insufficient_parameters"
    assert missing["output_commit_status"] == "not_committed"
