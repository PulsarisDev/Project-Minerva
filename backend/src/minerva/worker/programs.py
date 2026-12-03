from wolframclient.language.expression import WLSymbol

from minerva.ir.models import IRError
from minerva.ir.unparser import Compiler, compile_ast, compile_series, system
from minerva.worker.conditions import close_formula, compile_formula, existential_status, wl_implied_query, wl_status_query
from minerva.worker.derivative_check import derivative_outcome, precision_cap

RESIDUAL = system("Rational")(1, 1_000_000)
VERIFICATION = {
    "algebra.simplify": "symbolic_identity",
    "algebra.substitute": "symbolic_identity",
    "algebra.solve": "residual",
    "calculus.differentiate": "numeric_derivative",
    "calculus.integrate": "integral_check",
    "calculus.series": "series_remainder",
    "calculus.limit": "limit_probe",
    "calculus.extrema": "residual",
    "linalg.linear_solve": "residual",
    "linalg.eigensystem": "residual",
    "diffeq.ode": "residual",
    "diffeq.pde": "residual",
    "transform.fourier": "inverse_transform",
}


def build_program(
    *,
    compiler: Compiler,
    operator_id: str,
    arguments: dict,
    consistency,
    validity,
    assumptions,
    query_seconds: float,
    symbols: dict,
    symbol_domains: dict | None = None,
    wall_seconds: int = 120,
    condition_total_seconds: float = 15,
):
    del symbols
    domains = symbol_domains or {}
    consistency_expr = _decided(consistency, compiler, query_seconds, domains, implied=False)
    validity_expr = _decided(validity, compiler, query_seconds, domains, implied=True)
    computation = _operator_value(operator_id, arguments, compiler, assumptions)
    assumptions_wl = True if assumptions in (None, {"const": "true"}) else compile_formula(assumptions, compiler)
    value = WLSymbol("value")
    residual = _verification(
        operator_id,
        arguments,
        compiler,
        value,
        assumptions_wl,
        query_seconds,
        domains,
        wall_seconds,
    )
    blocked = _envelope(
        execution="precondition_blocked",
        solver="unevaluated",
        ports=system("Association")(),
        checks=system("List")(),
        generated="unevaluated",
    )
    finished = _envelope(
        execution="succeeded",
        solver=_solver(operator_id, value),
        ports=_port(operator_id, arguments, value),
        checks=system("List")(_check_record(operator_id, residual)),
        generated=WLSymbol("generated"),
    )
    return system("Block")(
        system("List")(
            WLSymbol("consistency"),
            WLSymbol("validity"),
            WLSymbol("res"),
            value,
            WLSymbol("cond"),
            WLSymbol("conds"),
            WLSymbol("generated"),
            WLSymbol("minervaStarted"),
            WLSymbol("minervaConditionSpent"),
            WLSymbol("minervaConditionTotal"),
            WLSymbol("minervaConditionExhausted"),
            WLSymbol("$Assumptions"),
        ),
        system("CompoundExpression")(
            system("Set")(WLSymbol("$Assumptions"), True),
            system("Set")(WLSymbol("minervaStarted"), system("AbsoluteTime")()),
            system("Set")(WLSymbol("minervaConditionSpent"), 0),
            system("Set")(WLSymbol("minervaConditionTotal"), condition_total_seconds),
            system("Set")(WLSymbol("minervaConditionExhausted"), False),
            system("Set")(WLSymbol("consistency"), consistency_expr),
            system("Set")(WLSymbol("validity"), validity_expr),
            system("If")(
                system("Or")(
                    system("UnsameQ")(WLSymbol("consistency"), "satisfiable"),
                    system("UnsameQ")(WLSymbol("validity"), "implied"),
                ),
                blocked,
                system("CompoundExpression")(
                    system("Set")(WLSymbol("res"), computation),
                    system("Set")(WLSymbol("conds"), _all_conditions(WLSymbol("res"))),
                    system("Set")(WLSymbol("generated"), _scoped_status(WLSymbol("conds"), assumptions_wl, compiler, domains, query_seconds)),
                    system("Set")(value, _without_condition(WLSymbol("res"))),
                    system("Set")(WLSymbol("cond"), _top_condition(WLSymbol("res"))),
                    finished,
                ),
            ),
        ),
    )


def _decided(verdict, compiler: Compiler, query_seconds: int, domains: dict, *, implied: bool):
    if isinstance(verdict, str):
        return verdict
    if implied:
        return wl_implied_query(
            compile_formula(verdict.get("assumptions", {"const": "true"}), compiler),
            compile_formula(verdict["obligation"], compiler),
            query_seconds,
            compiler,
            domains,
        )
    return existential_status(compile_formula(verdict["formula"], compiler), compiler, domains, query_seconds)


def _operator_value(operator_id: str, arguments: dict, compiler: Compiler, assumptions):
    compiled = {key: _compile_argument(value, compiler) for key, value in arguments.items() if not str(key).startswith("_")}
    call = _call(operator_id, compiled, arguments, compiler)
    if assumptions in (None, {"const": "true"}):
        return call
    return system("Assuming")(compile_formula(assumptions, compiler), call)


def _function_parts(expr):
    head = getattr(expr, "head", None)
    name = getattr(head, "name", "") or ""
    args = getattr(expr, "args", None)
    if name.endswith("Function") and args and len(args) >= 2:
        return args[0], args[1]
    return None


def _defined_symbol(record: dict, compiler: Compiler):
    defines = record.get("defines_symbol")
    if not isinstance(defines, str) or not defines.startswith("sym_"):
        raise IRError("reconstruction dependency must define a sym_ symbol")
    return compiler.symbol(defines)


def _close_over(expr, reconstructions: list, compiler: Compiler):
    bindings = [
        system("Set")(_defined_symbol(record, compiler), _compile_reconstruction(record, compiler))
        for record in reconstructions
    ]
    parts = _function_parts(expr)
    body = parts[1] if parts else expr
    environment = system("With")(system("List")(*bindings), body)
    if parts is None:
        return environment
    return system("Function")(parts[0], environment)


def _compile_reconstruction(record: dict, compiler: Compiler):
    payload = record["payload"]
    if record.get("kind") == "series":
        return compile_series(payload, compiler)
    if isinstance(payload, dict) and "parameters" in payload and "body" in payload:
        return compile_ast(payload, compiler)
    node = payload.get("value", payload) if isinstance(payload, dict) else payload
    return compile_ast(node, compiler)


def _compile_argument(value, compiler: Compiler):
    if isinstance(value, dict) and "_reconstruction" in value:
        compiled = _compile_argument(value["_value"], compiler)
        return _close_over(compiled, value["_reconstruction"], compiler)
    if isinstance(value, dict) and value.get("kind") == "series":
        return compile_series(value["payload"], compiler)
    if isinstance(value, dict) and "apply" in value:
        func = _compile_argument(value["apply"]["func"], compiler)
        args = [_compile_argument(arg, compiler) for arg in value["apply"]["args"]]
        return func(*args)
    if isinstance(value, dict) and "parameters" in value and "body" in value:
        return compile_ast(value, compiler)
    if isinstance(value, dict) and any(key in value for key in ("call", "sym", "int", "matrix", "vector", "piecewise", "rational")):
        return compile_ast(value, compiler)
    if isinstance(value, str) and value.startswith("sym_"):
        return compiler.symbol(value)
    if isinstance(value, list) and value and isinstance(value[0], dict) and "target_sym" in value[0]:
        return system("List")(
            *[system("Rule")(compiler.symbol(rule["target_sym"]), compile_ast(rule["replacement"], compiler)) for rule in value]
        )
    if isinstance(value, list) and value and isinstance(value[0], str):
        return system("List")(*[compiler.symbol(item) for item in value])
    if isinstance(value, int):
        return value
    return value


def _call(operator_id: str, compiled: dict, arguments: dict, compiler: Compiler):
    if operator_id == "algebra.simplify" and isinstance(arguments.get("expression"), dict) and arguments["expression"].get("kind") == "series":
        series = compiled["expression"]
        return system("SeriesData")(
            system("Part")(series, 1),
            system("Part")(series, 2),
            system("Map")(system("Function")(WLSymbol("c"), system("Expand")(WLSymbol("c"))), system("Part")(series, 3)),
            system("Part")(series, 4),
            system("Part")(series, 5),
            system("Part")(series, 6),
        )
    if operator_id == "algebra.simplify":
        return system("Simplify")(compiled["expression"])
    if operator_id == "algebra.substitute":
        return system("ReplaceAll")(compiled["expression"], compiled["rules"])
    if operator_id == "algebra.solve":
        return system("Solve")(compiled["equations"], compiled["variables"], system("Reals"))
    if operator_id == "calculus.differentiate":
        return system("D")(compiled["expression"], system("List")(compiled["variable"], compiled.get("order", 1)))
    if operator_id == "calculus.integrate":
        if "lower" in compiled and "upper" in compiled:
            return system("Integrate")(compiled["expression"], system("List")(compiled["variable"], compiled["lower"], compiled["upper"]))
        return system("Integrate")(compiled["expression"], compiled["variable"])
    if operator_id == "calculus.series":
        return _series_expansion(compiled["expression"], compiled["variable"], compiled["point"], compiled["max_power"])
    if operator_id == "calculus.limit":
        return _limit_call(compiled, arguments)
    if operator_id == "calculus.extrema":
        return system("Solve")(_gradient_equation(compiled["expression"], compiled["variables"]), compiled["variables"], system("Reals"))
    if operator_id == "linalg.linear_solve":
        return system("LinearSolve")(compiled["matrix"], compiled["rhs"])
    if operator_id == "linalg.eigensystem":
        return system("Eigensystem")(compiled["matrix"])
    if operator_id == "diffeq.ode":
        equation = compiled["equation"] if "conditions" not in compiled else system("List")(compiled["equation"], compiled["conditions"])
        return system("DSolve")(equation, compiled["function_symbol"], compiled["variable"], system("Rule")(system("GeneratedParameters"), WLSymbol(f"{compiler.scope}G`g")))
    if operator_id == "diffeq.pde":
        return system("DSolve")(
            system("List")(compiled["equation"], compiled["conditions"]),
            compiled["function_symbol"],
            compiled["variables"],
            system("Rule")(system("GeneratedParameters"), WLSymbol(f"{compiler.scope}G`g")),
        )
    if operator_id == "transform.fourier":
        convention = compiled.get("fourier_parameters", system("List")(1, 1))
        return system("FourierTransform")(
            compiled["expression"],
            compiled["variable"],
            compiled["frequency_variable"],
            system("Rule")(system("FourierParameters"), convention),
        )
    raise KeyError(operator_id)


def _series_input(arguments: dict) -> bool:
    expression = arguments.get("expression")
    return isinstance(expression, dict) and expression.get("kind") == "series"


def _verdict(status: str, evidence: str):
    return system("Association")(
        system("Rule")("status", status),
        system("Rule")("evidence_kind", evidence),
    )


def _verification(operator_id: str, arguments: dict, compiler: Compiler, value, assumptions_wl, query_seconds: int, domains: dict, wall_seconds: int):
    mode = VERIFICATION[operator_id]
    if mode == "none":
        return _verdict("not_run", "symbolic")
    compiled = {key: _compile_argument(item, compiler) for key, item in arguments.items() if not str(key).startswith("_")}
    if operator_id == "algebra.simplify" and _series_input(arguments):
        return _series_coefficient_check(compiled["expression"], value)
    if mode == "symbolic_identity":
        original = compiled["expression"]
        if operator_id == "algebra.substitute":
            original = system("ReplaceAll")(compiled["expression"], compiled["rules"])
        return _identity(system("Subtract")(value, original), assumptions_wl, compiler, domains, query_seconds)
    if mode == "numeric_derivative":
        order = arguments.get("order", 1)
        if isinstance(order, bool) or not isinstance(order, int):
            order = 1
        symbols = [WLSymbol(full) for (bucket, _key), full in compiler.forward.items() if bucket == "S"]
        return derivative_outcome(
            compiled["expression"],
            compiled["variable"],
            order,
            value,
            assumptions_wl,
            wall_seconds,
            variables=symbols,
            cap=precision_cap(arguments.get("expression")),
            own_clock=False,
        )
    if mode == "integral_check":
        if "lower" in compiled and "upper" in compiled:
            numeric = system("Quiet")(system("Check")(
                system("NIntegrate")(compiled["expression"], system("List")(compiled["variable"], compiled["lower"], compiled["upper"])),
                WLSymbol("$Failed"),
            ))
            return system("If")(
                system("SameQ")(numeric, WLSymbol("$Failed")),
                _verdict("unknown", "numeric"),
                _near_zero(system("Subtract")(system("N")(value), numeric)),
            )
        derivative = system("D")(value, compiled["variable"])
        return system("If")(
            system("FreeQ")(value, system("Integrate")),
            _near_zero(system("Expand")(system("Subtract")(derivative, compiled["expression"]))),
            _verdict("unknown", "symbolic"),
        )
    if mode == "series_remainder":
        coefficient = system("Subtract")(
            system("SeriesCoefficient")(compiled["expression"], system("List")(compiled["variable"], compiled["point"], _SERIES_INDEX)),
            system("SeriesCoefficient")(value, system("List")(compiled["variable"], compiled["point"], _SERIES_INDEX)),
        )
        differences = system("Table")(coefficient, system("List")(_SERIES_INDEX, 0, compiled["max_power"]))
        return system("If")(
            system("SameQ")(system("Head")(value), system("SeriesData")),
            _near_zero(system("Max")(system("Abs")(differences))),
            _verdict("failed", "numeric"),
        )
    if mode == "limit_probe":
        return _limit_probe(compiled["expression"], compiled["variable"], compiled["point"], arguments.get("direction"), arguments.get("point"), value)
    if mode == "inverse_transform":
        convention = compiled.get("fourier_parameters", system("List")(1, 1))
        inverse = system("InverseFourierTransform")(
            value,
            compiled["frequency_variable"],
            compiled["variable"],
            system("Rule")(system("FourierParameters"), convention),
        )
        return _near_zero(system("Expand")(system("Subtract")(inverse, compiled["expression"])))
    if operator_id == "linalg.linear_solve":
        difference = system("Subtract")(system("Dot")(compiled["matrix"], value), compiled["rhs"])
        return _near_zero(system("Max")(system("Abs")(system("Flatten")(system("List")(difference)))))
    if operator_id == "linalg.eigensystem":
        residual = system("MapThread")(
            system("Function")(
                system("List")(WLSymbol("val"), WLSymbol("vec")),
                system("Max")(system("Abs")(system("Flatten")(system("List")(
                    system("Subtract")(system("Dot")(compiled["matrix"], WLSymbol("vec")), system("Times")(WLSymbol("val"), WLSymbol("vec")))
                )))),
            ),
            system("List")(system("Part")(value, 1), system("Part")(value, 2)),
        )
        return _near_zero(system("Max")(residual))
    if operator_id in {"algebra.solve", "calculus.extrema", "diffeq.ode", "diffeq.pde"}:
        return _solution_residual(operator_id, compiled, value)
    return _verdict("not_run", "symbolic")


def _identity(difference, assumptions_wl, compiler: Compiler, domains: dict, seconds: int):
    exact = system("Expand")(difference)
    statement = close_formula(system("Implies")(assumptions_wl, system("Equal")(exact, 0)), compiler, domains, universal=True)
    proved = wl_status_query(statement, seconds)
    return system("If")(
        system("SameQ")(exact, 0),
        _verdict("passed", "symbolic"),
        system("Replace")(
            proved,
            system("List")(
                system("Rule")("satisfiable", _verdict("passed", "symbolic")),
                system("Rule")("inconsistent", _verdict("failed", "symbolic")),
                system("Rule")("timeout", _verdict("unknown", "symbolic")),
                system("Rule")("unevaluated", _verdict("unknown", "symbolic")),
            ),
        ),
    )


def _near_zero(difference):
    numeric = system("Quiet")(system("Check")(system("N")(difference), WLSymbol("$Failed")))
    return system("Which")(
        system("SameQ")(difference, 0),
        _verdict("passed", "symbolic"),
        system("And")(system("NumericQ")(numeric), system("LessEqual")(system("Abs")(numeric), RESIDUAL)),
        _verdict("passed", "numeric"),
        system("SameQ")(numeric, WLSymbol("$Failed")),
        _verdict("unknown", "numeric"),
        True,
        _verdict("failed", "numeric"),
    )


_SERIES_INDEX = WLSymbol("Minerva`Index`k")


def _series_expansion(expr, variable, point, max_power):
    coefficient = system("SeriesCoefficient")(expr, system("List")(variable, point, _SERIES_INDEX))
    coefficients = system("Table")(coefficient, system("List")(_SERIES_INDEX, 0, max_power))
    return system("SeriesData")(variable, point, coefficients, 0, system("Plus")(max_power, 1), 1)


def _limit_call(compiled: dict, arguments: dict):
    call = [compiled["expression"], system("Rule")(compiled["variable"], compiled["point"])]
    direction = arguments.get("direction")
    if direction == "right":
        call.append(system("Rule")(system("Direction"), "FromAbove"))
    elif direction == "left":
        call.append(system("Rule")(system("Direction"), "FromBelow"))
    return system("Limit")(*call)


def _approach_locations(point_node, point, direction):
    if isinstance(point_node, dict) and point_node.get("const") in {"inf", "neg_inf"}:
        magnitude = system("Power")(10, 8)
        return [magnitude if point_node["const"] == "inf" else system("Times")(-1, magnitude)]
    step = system("Rational")(1, 100_000_000)
    right = system("Plus")(point, step)
    left = system("Subtract")(point, step)
    if direction == "right":
        return [right]
    if direction == "left":
        return [left]
    return [right, left]


def _limit_probe(expr, variable, point, direction, point_node, value):
    samples = [system("ReplaceAll")(expr, system("Rule")(variable, location)) for location in _approach_locations(point_node, point, direction)]
    sample = WLSymbol("sample")
    residual = system("Max")(
        system("Abs")(
            system("Map")(
                system("Function")(system("List")(sample), system("Subtract")(system("N")(sample), system("N")(value))),
                system("List")(*samples),
            )
        )
    )
    usable = system("VectorQ")(system("N")(system("List")(value, *samples)), system("NumericQ"))
    return system("If")(
        system("Or")(system("SameQ")(system("Head")(value), system("Limit")), system("Not")(usable)),
        _verdict("unknown", "numeric"),
        _near_zero(residual),
    )


def _series_coefficient_check(series, value):
    coefficient = WLSymbol("c")
    difference = system("Subtract")(system("Part")(value, 3), system("Part")(series, 3))
    expanded = system("Map")(system("Function")(system("List")(coefficient), system("Expand")(coefficient)), difference)
    return system("If")(
        system("SameQ")(system("Head")(value), system("SeriesData")),
        _near_zero(system("Max")(system("Abs")(system("Flatten")(system("List")(expanded))))),
        _verdict("failed", "numeric"),
    )


def _equation_magnitude(expr):
    term = WLSymbol("term")
    scalar = system("Function")(
        system("List")(term),
        system("Which")(
            system("SameQ")(term, True),
            0,
            system("SameQ")(term, False),
            1,
            system("SameQ")(system("Head")(term), system("Equal")),
            system("Expand")(system("Subtract")(system("Part")(term, 1), system("Part")(term, 2))),
            True,
            system("Expand")(term),
        ),
    )
    return system("Max")(
        system("Abs")(
            system("Flatten")(
                system("List")(
                    system("If")(
                        system("SameQ")(system("Head")(expr), system("List")),
                        system("Map")(scalar, expr),
                        scalar(expr),
                    )
                )
            )
        )
    )


def _residual_of_solutions(equation, value):
    sol = WLSymbol("sol")
    return system("Max")(
        system("Map")(
            system("Function")(system("List")(sol), _equation_magnitude(system("ReplaceAll")(equation, sol))),
            value,
        )
    )


def _gradient_equation(expression, variables):
    gradient = system("D")(expression, system("List")(variables))
    zero = system("ConstantArray")(0, system("Length")(variables))
    return system("Equal")(gradient, zero)


def _solution_equation(operator_id: str, compiled: dict):
    if operator_id == "algebra.solve":
        return compiled["equations"]
    if operator_id == "calculus.extrema":
        return _gradient_equation(compiled["expression"], compiled["variables"])
    if "conditions" in compiled:
        return system("List")(compiled["equation"], compiled["conditions"])
    return compiled["equation"]


def _solution_residual(operator_id: str, compiled: dict, value):
    unevaluated = system("DSolve") if operator_id in {"diffeq.ode", "diffeq.pde"} else system("Solve")
    return system("Which")(
        system("SameQ")(value, system("List")()),
        _verdict("passed", "symbolic"),
        system("SameQ")(system("Head")(value), unevaluated),
        _verdict("unknown", "symbolic"),
        True,
        _near_zero(_residual_of_solutions(_solution_equation(operator_id, compiled), value)),
    )


def _condition_pattern():
    expr = system("Pattern")(WLSymbol("expr"), system("Blank")())
    cond = system("Pattern")(WLSymbol("cond"), system("Blank")())
    return system("ConditionalExpression")(expr, cond), expr, cond


def _without_condition(result):
    return system("If")(
        system("SameQ")(system("Head")(result), system("ConditionalExpression")),
        system("Part")(result, 1),
        result,
    )


def _top_condition(result):
    return system("If")(
        system("SameQ")(system("Head")(result), system("ConditionalExpression")),
        system("Part")(result, 2),
        True,
    )


def _all_conditions(result):
    pattern, _expr, cond = _condition_pattern()
    return system("Cases")(result, system("RuleDelayed")(pattern, cond), system("List")(0, system("Infinity")))


def _scoped_status(conditions, assumptions_wl, compiler: Compiler, domains: dict, seconds: int):
    one = existential_status(system("And")(assumptions_wl, WLSymbol("c")), compiler, domains, seconds)
    statuses = system("Map")(system("Function")(system("List")(WLSymbol("c")), one), conditions)
    return system("If")(
        system("SameQ")(conditions, system("List")()),
        "satisfiable",
        system("Which")(
            system("MemberQ")(statuses, "inconsistent"),
            "inconsistent",
            system("MemberQ")(statuses, "timeout"),
            "timeout",
            system("MemberQ")(statuses, "unevaluated"),
            "unevaluated",
            system("MemberQ")(statuses, "unknown"),
            "unknown",
            True,
            "satisfiable",
        ),
    )


def _solver(operator_id: str, value):
    if operator_id in {"algebra.solve", "calculus.extrema", "diffeq.ode", "diffeq.pde"}:
        unevaluated = system("Solve") if operator_id in {"algebra.solve", "calculus.extrema"} else system("DSolve")
        return system("Which")(
            system("SameQ")(system("Head")(value), unevaluated),
            "no_symbolic_solution_found",
            system("SameQ")(value, system("List")()),
            "empty_solution_set",
            True,
            "computed",
        )
    return "computed"


def _port(operator_id: str, arguments: dict, value):
    kind, relation = _kind(operator_id, arguments)
    return system("Association")(
        system("Rule")(
            _port_name(operator_id),
            system("Association")(
                system("Rule")("kind", kind),
                system("Rule")("relation", relation),
                system("Rule")("value", value),
                system("Rule")("series_semantics", _series_semantics(operator_id, arguments)),
                system("Rule")(
                    "generated_conditions",
                    system("If")(system("SameQ")(WLSymbol("cond"), True), system("List")(), system("List")(WLSymbol("cond"))),
                ),
            ),
        )
    )


def _check_record(operator_id: str, outcome):
    version = "2" if operator_id == "calculus.differentiate" else "1"
    meta = system("Association")(
        system("Rule")("method", VERIFICATION[operator_id]),
        system("Rule")("method_version", version),
        system("Rule")("scope", operator_id),
    )
    return system("Join")(meta, outcome)


def _envelope(*, execution, solver, ports, checks, generated):
    return system("Association")(
        system("Rule")("execution", execution),
        system("Rule")("solver", solver),
        system("Rule")("ports", ports),
        system("Rule")("checks", checks),
        system("Rule")(
            "conditions",
            system("Association")(
                system("Rule")("consistency", WLSymbol("consistency")),
                system("Rule")("input_validity", WLSymbol("validity")),
                system("Rule")("generated", generated),
                system("Rule")("budget_reason", system("If")(
                    WLSymbol("minervaConditionExhausted"), "condition_total_exhausted", "none")),
            ),
        ),
    )


def _kind(operator_id: str, arguments: dict | None = None) -> tuple[str, str]:
    if operator_id == "calculus.series" or (operator_id == "algebra.simplify" and _series_input(arguments or {})):
        return "series", "asymptotic_expansion"
    if operator_id == "linalg.eigensystem":
        return "eigensystem", "eigensystem"
    if operator_id in {"algebra.solve", "calculus.extrema", "diffeq.ode", "diffeq.pde"}:
        return "solution_set", "solution_set"
    return "expression", "equivalent"


def _port_name(operator_id: str) -> str:
    return {
        "algebra.simplify": "result",
        "algebra.substitute": "result",
        "algebra.solve": "solutions",
        "calculus.differentiate": "derivative",
        "calculus.integrate": "integral",
        "calculus.series": "series",
        "calculus.limit": "limit",
        "calculus.extrema": "critical_points",
        "linalg.linear_solve": "solution",
        "linalg.eigensystem": "eigensystem",
        "diffeq.ode": "solutions",
        "diffeq.pde": "solutions",
        "transform.fourier": "transform",
    }[operator_id]


def _series_semantics(operator_id: str, arguments: dict) -> str:
    if operator_id == "algebra.simplify" and _series_input(arguments):
        payload = arguments["expression"].get("payload") or {}
        return payload.get("series_semantics") or "asymptotic_big_o"
    if operator_id != "calculus.series":
        return ""
    if arguments.get("_analytic_taylor") is True:
        return "analytic_taylor"
    return "asymptotic_big_o"
