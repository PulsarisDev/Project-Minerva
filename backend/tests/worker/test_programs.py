from minerva.ir.unparser import Compiler
from minerva.worker.conditions import (
    analytic_taylor_supported,
    build_condition_obligations,
    check_implied,
    check_satisfiable,
    series_share_local_neighborhood,
)
from minerva.worker.programs import build_program
from minerva.worker.conditions import wl_status_query
from minerva.ir.unparser import system


def _dump(expr) -> str:
    if hasattr(expr, "head"):
        return _dump(expr.head) + "(" + ",".join(_dump(arg) for arg in expr.args) + ")"
    return str(expr)


def test_condition_query_preserves_subsecond_limit_and_shared_spending():
    expression = wl_status_query(system("Equal")(1, 1), 0.25)
    rendered = _dump(expression)
    assert "0.25" in rendered
    assert "minervaConditionSpent" in rendered
    assert "minervaConditionTotal" in rendered
    assert "minervaConditionExhausted" in rendered


def test_program_initializes_one_cumulative_condition_budget():
    program = build_program(
        compiler=Compiler(), operator_id="algebra.simplify",
        arguments={"expression": {"int": "1"}}, consistency="satisfiable",
        validity="implied", assumptions={"const": "true"}, query_seconds=0.05,
        condition_total_seconds=0.1, symbols={},
    )
    rendered = _dump(program)
    assert "minervaConditionSpent" in rendered
    assert "minervaConditionTotal" in rendered
    assert "0.1" in rendered
    assert "condition_total_exhausted" in rendered


def test_structural_rules_do_not_treat_a_disjunct_as_implied():
    assert check_satisfiable({"const": "true"})["status"] == "satisfiable"
    assert check_satisfiable({"const": "false"})["status"] == "inconsistent"
    assumptions = {"call": "or", "args": [{"sym": "sym_p"}, {"sym": "sym_q"}]}
    assert check_implied(assumptions, {"sym": "sym_p"})["status"] == "unknown"
    conjunction = {"call": "and", "args": [{"sym": "sym_p"}, {"sym": "sym_q"}]}
    assert check_implied(conjunction, {"sym": "sym_p"})["status"] == "implied"
    assert check_implied({"const": "true"}, {"call": "gt", "args": [{"int": "-1"}, {"int": "0"}]})["status"] == "not_implied"


def test_integer_bounds_conflict_and_series_rules():
    contradiction = {
        "call": "and",
        "args": [
            {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]},
            {"call": "lt", "args": [{"sym": "sym_x"}, {"int": "0"}]},
        ],
    }
    assert check_satisfiable(contradiction)["status"] == "inconsistent"
    closed = {
        "call": "and",
        "args": [
            {"call": "ge", "args": [{"sym": "sym_x"}, {"int": "0"}]},
            {"call": "le", "args": [{"sym": "sym_x"}, {"int": "0"}]},
        ],
    }
    assert check_satisfiable(closed)["status"] != "inconsistent"
    point = {
        "call": "and",
        "args": [
            {"call": "ge", "args": [{"sym": "sym_x"}, {"int": "1"}]},
            {"call": "le", "args": [{"sym": "sym_x"}, {"int": "1"}]},
        ],
    }
    assert check_satisfiable(point)["status"] != "inconsistent"
    half_open = {
        "call": "and",
        "args": [
            {"call": "ge", "args": [{"sym": "sym_x"}, {"int": "1"}]},
            {"call": "lt", "args": [{"sym": "sym_x"}, {"int": "1"}]},
        ],
    }
    assert check_satisfiable(half_open)["status"] == "inconsistent"
    strict_lower = {
        "call": "and",
        "args": [
            {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "1"}]},
            {"call": "le", "args": [{"sym": "sym_x"}, {"int": "1"}]},
            {"call": "ge", "args": [{"sym": "sym_x"}, {"int": "1"}]},
        ],
    }
    assert check_satisfiable(strict_lower)["status"] == "inconsistent"
    separated = {
        "call": "and",
        "args": [
            {"call": "ge", "args": [{"sym": "sym_x"}, {"int": "2"}]},
            {"call": "le", "args": [{"sym": "sym_x"}, {"int": "1"}]},
        ],
    }
    assert check_satisfiable(separated)["status"] == "inconsistent"
    open_interval = {
        "call": "and",
        "args": [
            {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]},
            {"call": "lt", "args": [{"sym": "sym_x"}, {"int": "1"}]},
        ],
    }
    assert check_satisfiable(open_interval)["status"] != "inconsistent"


def test_precision_cap_keeps_significant_digits_separate_from_accuracy():
    from minerva.worker.derivative_check import precision_cap

    huge = "1" + "0" * 20
    assert precision_cap({"int": "1"}) == "exact"
    assert precision_cap({"approx": {"value": "1.0", "precision": "machine"}}) == "machine"
    assert precision_cap({"approx": {"value": huge, "precision": 30}}) == 30
    assert precision_cap({"approx": {"value": huge, "precision": 30, "accuracy": "10"}}) == 30
    assert precision_cap({"approx": {"value": huge, "accuracy": "10"}}) >= 29
    polynomial = {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}
    assert analytic_taylor_supported(polynomial, "sym_x", {"int": "0"}) is True
    assert analytic_taylor_supported({"call": "log", "args": [{"sym": "sym_x"}]}, "sym_x", {"int": "1"}) is False
    left = {"variable": "sym_x", "point": {"int": "0"}, "direction": "right", "validity": [{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}]}
    right = {"variable": "sym_x", "point": {"int": "0"}, "direction": "left", "validity": []}
    assert series_share_local_neighborhood(left, right) is False


def test_program_uses_series_and_avoids_fullsimplify_and_numerical_pde():
    compiler = Compiler()
    compiler.symbol("sym_x")
    simplify = build_program(
        compiler=compiler,
        operator_id="algebra.simplify",
        arguments={"expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_x"}]}},
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    text = _dump(simplify)
    assert "Simplify" in text
    assert "FullSimplify" not in text
    series = build_program(
        compiler=compiler,
        operator_id="calculus.series",
        arguments={"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}, "max_power": 2},
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    assert "Series" in _dump(series)
    assert "Normal" not in _dump(series)
    pde = build_program(
        compiler=compiler,
        operator_id="diffeq.pde",
        arguments={
            "equation": {"call": "eq", "args": [{"sym": "sym_x"}, {"int": "0"}]},
            "function_symbol": "sym_x",
            "variables": ["sym_x"],
            "conditions": {"call": "eq", "args": [{"sym": "sym_x"}, {"int": "0"}]},
        },
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    rendered = _dump(pde)
    assert "DSolve" in rendered
    assert "NDSolve" not in rendered
    assert "no_symbolic_solution_found" in rendered
    assert "Expand" in text
    assert "FullSimplify" not in text
    linear = build_program(
        compiler=compiler,
        operator_id="linalg.linear_solve",
        arguments={
            "matrix": {"matrix": [[{"int": "1"}]]},
            "rhs": {"vector": [{"int": "1"}]},
        },
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    assert "1000000" in _dump(linear)
    assert "ReplaceAll" in rendered
    assert "FindInstance" in text
    assert "Reduce" in text
    assert "Cases" in text
    assert "MemberQ" in text
    assert "ConditionalExpression" in text
    limit = build_program(
        compiler=compiler,
        operator_id="calculus.limit",
        arguments={"expression": {"sym": "sym_x"}, "variable": "sym_x", "point": {"int": "0"}, "direction": "right"},
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    probed = _dump(limit)
    assert "100000000" in probed
    assert "FromAbove" in probed
    assert "FreeQ" not in probed
    series_input = {
        "kind": "series",
        "payload": {
            "variable": "sym_x",
            "point": {"int": "0"},
            "series_semantics": "asymptotic_big_o",
            "terms": [{"power": {"int": "0"}, "coefficient": {"call": "add", "args": [{"int": "1"}, {"int": "1"}]}}],
            "remainder_order": 1,
        },
    }
    simplified = build_program(
        compiler=Compiler(),
        operator_id="algebra.simplify",
        arguments={"expression": series_input},
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    series_text = _dump(simplified)
    assert "SeriesData" in series_text
    assert "Simplify" not in series_text


def test_unconfigured_verification_is_not_run(monkeypatch):
    from minerva.worker import programs

    monkeypatch.setitem(programs.VERIFICATION, "algebra.simplify", "none")
    compiler = Compiler()
    compiler.symbol("sym_x")
    program = build_program(
        compiler=compiler,
        operator_id="algebra.simplify",
        arguments={"expression": {"sym": "sym_x"}},
        consistency="satisfiable",
        validity="implied",
        assumptions={"const": "true"},
        query_seconds=5,
        symbols={},
    )
    assert "not_run" in _dump(program)


def test_bound_operators_prove_the_transformed_condition():
    obligations = build_condition_obligations(
        "calculus.integrate",
        {"integrand": {"validity": [{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}], "kind": "expression"}},
        {"variable": "sym_x", "lower": {"int": "0"}, "upper": {"int": "1"}},
        {"const": "true"},
    )
    formula = obligations["obligations"][0]["formula"]
    assert "forall" in formula
    assert formula["forall"]["body"]["call"] == "implies"
