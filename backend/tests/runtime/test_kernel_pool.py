import pytest


def _evaluate(expr: object, *, wall_ms: int = 30_000):
    from minerva.ir.wxf_reader import read_wxf, unwrap_transport
    from minerva.runtime.wolfram_kernel import WolframKernel
    from wolframclient.serializers import export

    kernel = WolframKernel()
    try:
        raw = kernel.evaluate(export(expr, target_format="wxf"), timeout_ms=wall_ms)
        return unwrap_transport(read_wxf(raw))
    finally:
        kernel.terminate(timeout_ms=5_000)


def _status(node):
    if hasattr(node, "rules"):
        for rule in node.rules:
            if getattr(rule.lhs, "value", None) == "status":
                return getattr(rule.rhs, "value", None)
    return getattr(node, "value", None)


@pytest.mark.wolfram
def test_residual_above_one_millionth_is_rejected():
    from minerva.compute.acceptance import assess_output
    from minerva.ir.unparser import system
    from minerva.worker.programs import _near_zero

    failed = _evaluate(_near_zero(system("Rational")(1, 1000)))
    assert _status(failed) == "failed"
    decision, _support = assess_output(
        check_status="failed", evidence_kind="symbolic", generated_status="satisfiable",
        solver_outcome="computed", check_ids=["residual"], upstream=[],
    )
    assert (decision.status, decision.basis) == ("rejected", "verification_passed")
    passed = _evaluate(_near_zero(0))
    assert _status(passed) == "passed"


@pytest.mark.wolfram
def test_exact_and_approximate_values_round_trip_through_the_kernel():
    from minerva.ir.parser import parse_output
    from minerva.ir.unparser import Compiler, compile_ast

    big = "1" + "0" * 40
    expr = compile_ast(
        {
            "vector": [
                {"int": big},
                {"rational": ["1", "3"]},
                {"approx": {"value": "1.250", "precision": "16.5"}},
                {"approx": {"value": "1.25", "accuracy": "0"}},
            ]
        },
        Compiler(),
    )
    parsed = parse_output(_evaluate(expr, wall_ms=60_000), Compiler())
    values = parsed["payload"]["vector"]
    assert values[0] == {"int": big}
    assert values[1] == {"rational": ["1", "3"]}
    assert values[2]["approx"]["precision"] == "16.5"
    assert values[3]["approx"]["value"].startswith("1.25")
    assert float(values[3]["approx"]["precision"]) == pytest.approx(0.09691001300805642, abs=1e-8)
