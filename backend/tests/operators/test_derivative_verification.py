import uuid
from decimal import Decimal

import psycopg
import pytest
from wolframclient.language.expression import WLSymbol

from minerva.ir.unparser import export_wxf, system
from minerva.ir.wxf_reader import WLAssociation, WLFunction, WLString, read_wxf, unwrap_transport
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.derivative_check import VERIFICATION_BUDGET_SECONDS, derivative_outcome
from minerva.worker.programs import _check_record, _near_zero

pytestmark = [pytest.mark.wolfram, pytest.mark.postgres]

SYMBOLS = {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}


def _assoc(node):
    if isinstance(node, WLAssociation):
        return {rule.lhs.value: _assoc(rule.rhs) for rule in node.rules}
    if isinstance(node, WLString):
        return node.value
    if isinstance(node, WLFunction) and node.head.full == "System`List":
        return [_assoc(arg) for arg in node.args]
    return node


_ENGINE: WolframKernel | None = None


def _engine() -> WolframKernel:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = WolframKernel()
    return _ENGINE


@pytest.fixture(scope="module", autouse=True)
def _close_engine():
    yield
    if _ENGINE is not None:
        _ENGINE.terminate(timeout_ms=5_000)


def _kernel(expr, seconds: int = 110):
    raw = _engine().evaluate(export_wxf(expr), timeout_ms=seconds * 1000)
    return _assoc(unwrap_transport(read_wxf(raw)))


def _task(worker, operator: str, arguments: dict, port: str, assumptions: list | None = None) -> dict:
    if not hasattr(worker, "_deriv_session"):
        session = worker.harness.create_session()
        worker.harness.create_context_revision(
            session,
            expected_revision=0,
            symbols=SYMBOLS,
            shared_assumptions=[],
        )
        worker._deriv_session = session
    return {
        "ir_version": "minerva.task/2",
        "task_id": uuid.uuid4().hex,
        "session_id": worker._deriv_session,
        "context": {"revision": 1, "symbols": SYMBOLS, "local_assumptions": assumptions or []},
        "operator": {"id": operator, "version": "1"},
        "arguments": arguments,
        "publish": {"ports": [port]},
    }


def _number(node: dict) -> Decimal:
    return Decimal(str(node["value"]))


def _confirms(config: dict) -> None:
    gap = abs(_number(config["a_half"]) - _number(config["a_quarter"]))
    allowance = _number(config["e_trunc"]) + _number(config["e_round_half"]) + _number(config["e_round_quarter"])
    assert gap <= allowance + Decimal("1e-18")
    for key in ("a_h", "a_half", "a_quarter", "e_round_h", "e_round_half", "e_round_quarter", "d", "e"):
        assert "\n" not in config[key]["value"]


def _row(worker, check_id: str):
    with psycopg.connect(worker.harness.dsn) as conn:
        return conn.execute(
            f'''
            SELECT evidence_kind, method_version, numeric_config_json, diagnostics_json
            FROM "{worker.harness.schema}".verification_checks WHERE check_id = %s
            ''',
            (check_id,),
        ).fetchone()


def test_large_scale_and_rapid_derivatives_pass_and_keep_three_step_metadata(worker):
    cubic = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"call": "mul", "args": [{"int": "1000000"}, {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}]},
                "variable": "sym_x",
            },
            "derivative",
        )
    )
    assert cubic["outputs"]["derivative"]["acceptance_status"] == "accepted", cubic
    check = cubic["checks"][0]
    assert check["evidence_kind"] == "numeric"
    assert check["status"] == "passed"
    _confirms(check["numeric_config"])
    stored = _row(worker, check["check_id"])
    assert stored[0] == "numeric"
    assert stored[1] == "2"
    assert stored[2]["a_h"]["value"] == check["numeric_config"]["a_h"]["value"]

    second = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"call": "mul", "args": [{"int": "1000000"}, {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}]},
                "variable": "sym_x",
                "order": 2,
            },
            "derivative",
        )
    )
    assert second["outputs"]["derivative"]["acceptance_status"] == "accepted", second

    rapid = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"call": "sin", "args": [{"call": "mul", "args": [{"int": "1000"}, {"sym": "sym_x"}]}]},
                "variable": "sym_x",
            },
            "derivative",
        )
    )
    assert rapid["outputs"]["derivative"]["acceptance_status"] == "accepted", rapid
    assert rapid["checks"][0]["evidence_kind"] == "numeric"
    assert Decimal(rapid["checks"][0]["numeric_config"]["h"]["value"]) < Decimal("0.0025")


def test_wrong_candidate_and_nonsmooth_centers_do_not_pass():
    x = WLSymbol("x")
    step = system("Rational")(1, 100)
    polynomial = system("Plus")(
        x,
        system("Times")(-20, system("Power")(x, 3), system("Power")(step, -2)),
        system("Times")(64, system("Power")(x, 5), system("Power")(step, -4)),
    )
    rejected = _kernel(derivative_outcome(polynomial, x, 1, 0, True, 120, centers=[0]))
    assert rejected["status"] == "failed"
    assert rejected["evidence_kind"] == "numeric"
    accepted = _kernel(derivative_outcome(polynomial, x, 1, 1, True, 120, centers=[0]))
    assert accepted["status"] == "passed"
    kink = _kernel(derivative_outcome(system("Abs")(x), x, 1, 0, True, 120, centers=[0]))
    assert kink["status"] == "unknown"
    singular = _kernel(
        derivative_outcome(system("Power")(x, -1), x, 1, system("Times")(-1, system("Power")(x, -2)), True, 120, centers=[0])
    )
    assert singular["status"] == "unknown"


def test_low_precision_is_unknown_and_large_magnitude_keeps_its_digits(worker):
    vague = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {
                    "call": "mul",
                    "args": [
                        {"approx": {"value": "1.25", "precision": 4}},
                        {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]},
                    ],
                },
                "variable": "sym_x",
            },
            "derivative",
        )
    )
    assert vague["execution_status"] == "succeeded", vague
    assert vague["outputs"]["derivative"]["acceptance_status"] == "needs_review"
    assert "insufficient_precision" in vague["checks"][0]["diagnostics"]

    huge = "1" + "0" * 20
    sharp = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"call": "mul", "args": [{"approx": {"value": huge, "precision": 30}}, {"sym": "sym_x"}]},
                "variable": "sym_x",
            },
            "derivative",
        )
    )
    assert sharp["outputs"]["derivative"]["acceptance_status"] == "accepted", sharp
    assert sharp["checks"][0]["numeric_config"]["working_precision"].startswith("30")


def test_internal_budget_keeps_the_derivative_candidate(worker, monkeypatch):
    monkeypatch.setattr("minerva.worker.derivative_check.VERIFICATION_BUDGET_SECONDS", 0)
    result = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x"},
            "derivative",
        )
    )
    assert result["execution_status"] == "succeeded", result
    assert result["outputs"]["derivative"]["acceptance_status"] == "needs_review"
    assert "verification_budget_exhausted" in result["checks"][0]["diagnostics"]
    assert VERIFICATION_BUDGET_SECONDS == 10


def test_restricted_domain_and_unsupported_order(worker):
    restricted = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x"},
            "derivative",
            assumptions=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "2"}]}],
        )
    )
    assert restricted["outputs"]["derivative"]["acceptance_status"] == "accepted", restricted
    assert Decimal(restricted["checks"][0]["numeric_config"]["center"]["value"]) > 2

    pinned = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {"expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}, "variable": "sym_x"},
            "derivative",
            assumptions=[{"call": "eq", "args": [{"sym": "sym_x"}, {"int": "5"}]}],
        )
    )
    assert pinned["outputs"]["derivative"]["acceptance_status"] == "needs_review", pinned

    high = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]},
                "variable": "sym_x",
                "order": 7,
            },
            "derivative",
        )
    )
    assert high["execution_status"] == "succeeded", high
    assert "unsupported_order" in high["checks"][0]["diagnostics"]
    assert high["outputs"]["derivative"]["acceptance_status"] == "needs_review"
    low = worker.run(
        _task(worker, 
            "calculus.differentiate",
            {
                "expression": {"sym": "sym_x"},
                "variable": "sym_x",
                "order": 0,
            },
            "derivative",
        )
    )
    assert low["execution_status"] == "validation_failed"


def test_exact_and_tolerance_evidence_are_distinct():
    exact, tolerant, rejected = _kernel(
        system("List")(
            _near_zero(0),
            _near_zero(system("Rational")(1, 10**8)),
            _near_zero(system("Rational")(1, 100)),
        )
    )
    assert exact["status"] == "passed" and exact["evidence_kind"] == "symbolic"
    assert tolerant["status"] == "passed" and tolerant["evidence_kind"] == "numeric"
    assert rejected["status"] == "failed" and rejected["evidence_kind"] == "numeric"


def test_other_numeric_operators_still_accept_without_derivative_metadata(worker):
    definite = worker.run(
        _task(worker, 
            "calculus.integrate",
            {"expression": {"int": "1"}, "variable": "sym_x", "lower": {"int": "0"}, "upper": {"int": "1"}},
            "integral",
        )
    )
    assert definite["outputs"]["integral"]["acceptance_status"] == "accepted", definite
    assert definite["checks"][0]["evidence_kind"] in {"symbolic", "numeric"}
    assert "numeric_config" not in definite["checks"][0]

    limit = worker.run(
        _task(worker, 
            "calculus.limit",
            {"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}},
            "limit",
        )
    )
    assert limit["outputs"]["limit"]["acceptance_status"] == "accepted", limit

    solved = worker.run(
        _task(worker, 
            "linalg.linear_solve",
            {"matrix": {"matrix": [[{"int": "2"}]]}, "rhs": {"vector": [{"int": "4"}]}},
            "solution",
        )
    )
    assert solved["outputs"]["solution"]["acceptance_status"] == "accepted", solved
    assert solved["checks"][0]["evidence_kind"] == "symbolic"
    assert "numeric_config" not in solved["checks"][0]

    simplified = worker.run(
        _task(worker, "algebra.simplify", {"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}}, "result")
    )
    assert simplified["outputs"]["result"]["acceptance_status"] == "accepted", simplified
    assert simplified["checks"][0]["evidence_kind"] == "symbolic"
    row = _row(worker, simplified["checks"][0]["check_id"])
    assert row[0] == "symbolic"
    assert row[2] is None


def test_tolerance_branch_is_parsed_and_can_be_joined():
    recorded = _kernel(_check_record("algebra.simplify", _near_zero(system("Rational")(1, 10**8))))
    assert recorded["status"] == "passed"
    assert recorded["evidence_kind"] == "numeric"
    assert recorded["method"] == "symbolic_identity"
