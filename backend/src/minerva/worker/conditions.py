from wolframclient.language.expression import WLSymbol

from minerva.ir.models import parse_ast
from minerva.ir.unparser import Compiler, compile_ast, system
from minerva.ir.validator import extract_domain


def check_satisfiable(formula: dict | None) -> dict:
    if formula is None or _is_true(formula):
        return {"status": "satisfiable", "method": "structural"}
    if _is_false(formula) or any(_is_false(item) for item in _conjuncts(formula)) or _integer_bounds_conflict(formula):
        return {"status": "inconsistent", "method": "structural"}
    return {"status": "unknown", "reason": "needs_cas", "method": "structural"}


def check_implied(assumptions: dict | None, obligation: dict | None) -> dict:
    if _is_true(obligation) or obligation is None:
        return {"status": "implied", "method": "structural"}
    compared = _compare_ground(obligation)
    if compared is True:
        return {"status": "implied", "method": "structural"}
    if compared is False:
        return {"status": "not_implied", "method": "structural"}
    if any(item == obligation for item in _conjuncts(assumptions or {"const": "true"})):
        return {"status": "implied", "method": "structural"}
    return {"status": "unknown", "reason": "needs_cas", "method": "structural"}


def close_formula(formula, compiler: Compiler, domains: dict[str, str] | None, *, universal: bool):
    pairs = []
    for (bucket, key), full in compiler.forward.items():
        if bucket != "S":
            continue
        domain = (domains or {}).get(key, "reals")
        pairs.append((WLSymbol(full), system({"reals": "Reals", "complexes": "Complexes", "integers": "Integers"}.get(domain, "Reals"))))
    if not pairs:
        return formula
    symbols = [symbol for symbol, _domain in pairs]
    membership = system("And")(*(system("Element")(symbol, domain) for symbol, domain in pairs))
    if universal:
        return system("ForAll")(system("List")(*symbols), system("Implies")(membership, formula))
    return system("Exists")(system("List")(*symbols), system("And")(membership, formula))


def compile_formula(node: dict, compiler: Compiler):
    if "forall" in node:
        return system("ForAll")(
            system("List")(_quantified_symbol(node["forall"]["var"], compiler)),
            compile_formula(node["forall"]["body"], compiler),
        )
    if "exists" in node:
        return system("Exists")(
            system("List")(_quantified_symbol(node["exists"]["var"], compiler)),
            compile_formula(node["exists"]["body"], compiler),
        )
    if node.get("call") == "implies":
        return system("Implies")(*(compile_formula(arg, compiler) for arg in node["args"]))
    return compile_ast(node, compiler)


def _boolean_status(symbol):
    return [
        system("SameQ")(symbol, "timeout"),
        "timeout",
        system("SameQ")(symbol, True),
        "satisfiable",
        system("SameQ")(symbol, False),
        "inconsistent",
    ]


def _budgeted_query(expression, seconds: float):
    start = WLSymbol("conditionStart")
    remaining = WLSymbol("conditionRemaining")
    result = WLSymbol("conditionResult")
    spent = WLSymbol("minervaConditionSpent")
    total = WLSymbol("minervaConditionTotal")
    exhausted = WLSymbol("minervaConditionExhausted")
    return system("Module")(
        system("List")(start, remaining, result),
        system("CompoundExpression")(
            system("Set")(start, system("AbsoluteTime")()),
            system("Set")(remaining, system("Min")(seconds, system("Max")(0, system("Subtract")(total, spent)))),
            system("Set")(result, system("If")(
                system("LessEqual")(remaining, 0), "timeout",
                system("TimeConstrained")(expression, remaining, "timeout"),
            )),
            system("Set")(spent, system("Plus")(spent, system("Max")(0, system("Subtract")(system("AbsoluteTime")(), start)))),
            system("Set")(exhausted, system("Or")(
                exhausted,
                system("And")(system("SameQ")(result, "timeout"),
                              system("LessEqual")(total, spent)),
            )),
            result,
        ),
    )


def wl_status_query(formula, seconds: float, *, witness=None, witness_variables=None):
    query = WLSymbol("query")
    reduced = WLSymbol("reduced")
    found = WLSymbol("found")
    resolve = system("Set")(query, _budgeted_query(system("Resolve")(formula), seconds))
    reduce = system("Set")(reduced, _budgeted_query(system("Reduce")(formula), seconds))
    if witness is None:
        names = system("List")(query, reduced)
        after_reduce = "unevaluated"
    else:
        variables = witness_variables if witness_variables is not None else system("List")()
        probe = system("Set")(
            found,
            _budgeted_query(system("FindInstance")(witness, variables, system("Reals"), 1), seconds),
        )
        after_reduce = system("CompoundExpression")(
            probe,
            system("Which")(
                system("SameQ")(found, "timeout"),
                "timeout",
                system("SameQ")(found, system("List")()),
                "inconsistent",
                system("SameQ")(system("Head")(found), system("List")),
                "satisfiable",
                True,
                "unevaluated",
            ),
        )
        names = system("List")(query, reduced, found)
    decision = system("Which")(
        *_boolean_status(query),
        True,
        system("CompoundExpression")(reduce, system("Which")(*_boolean_status(reduced), True, after_reduce)),
    )
    return system("Block")(
        system("List")(system("Set")(WLSymbol("$Assumptions"), True)),
        system("Module")(names, system("CompoundExpression")(resolve, decision)),
    )


def existential_status(formula, compiler: Compiler, domains: dict | None, seconds: int):
    variables = system("List")(*(WLSymbol(full) for (bucket, _key), full in compiler.forward.items() if bucket == "S"))
    return wl_status_query(
        close_formula(formula, compiler, domains, universal=False),
        seconds,
        witness=formula,
        witness_variables=variables,
    )


def wl_implied_query(assumptions, obligation, seconds: int, compiler: Compiler, domains: dict | None):
    query = existential_status(system("And")(assumptions, system("Not")(obligation)), compiler, domains, seconds)
    return system("Replace")(
        query,
        system("List")(
            system("Rule")("satisfiable", "not_implied"),
            system("Rule")("inconsistent", "implied"),
        ),
    )


def build_condition_obligations(operator_id: str, inputs: dict, arguments: dict, assumptions: dict | None) -> dict:
    obligations = []
    for slot, record in inputs.items():
        validity = record.get("validity") or []
        if not validity:
            continue
        condition = validity[0] if len(validity) == 1 else {"call": "and", "args": validity}
        formula = _obligation_formula(operator_id, condition, arguments)
        if isinstance(formula, dict) and set(formula) == {"unknown"}:
            obligations.append({"slot": slot, "status": "unknown", "reason": formula["unknown"]})
        else:
            obligations.append({"slot": slot, "formula": formula})
    joint = _and_all([assumptions or {"const": "true"}, *[item["formula"] for item in obligations if "formula" in item]])
    return {"obligations": obligations, "joint": joint}


def _obligation_formula(operator_id: str, condition: dict, arguments: dict):
    if operator_id == "algebra.substitute":
        rules = {rule["target_sym"]: parse_ast(rule["replacement"]) for rule in arguments["rules"]}
        parts = [_replace(condition, rules)]
        for replacement in rules.values():
            report = extract_domain(replacement)
            if not report.known():
                return {"unknown": report.reason or "unsupported_fragment"}
            parts.extend(report.constraints)
        return _and_all(parts)
    if operator_id == "calculus.integrate" and "lower" in arguments and "upper" in arguments:
        variable = arguments["variable"]
        return {
            "forall": {
                "var": variable,
                "body": {
                    "call": "implies",
                    "args": [
                        {
                            "call": "and",
                            "args": [
                                {"call": "ge", "args": [{"sym": variable}, arguments["lower"]]},
                                {"call": "le", "args": [{"sym": variable}, arguments["upper"]]},
                            ],
                        },
                        condition,
                    ],
                },
            }
        }
    if operator_id in {"calculus.limit", "calculus.series"}:
        return _approach_obligation(arguments.get("direction"), arguments["variable"], arguments["point"], condition)
    return condition


def _approach_obligation(direction: str | None, variable: str, point: dict, condition: dict):
    epsilon = "__eps"

    def side(positive: bool) -> dict:
        delta = {"call": "sub", "args": [{"sym": variable}, point]} if positive else {"call": "sub", "args": [point, {"sym": variable}]}
        return {
            "call": "and",
            "args": [
                {"call": "gt", "args": [delta, {"int": "0"}]},
                {"call": "lt", "args": [delta, {"sym": epsilon}]},
            ],
        }

    if direction == "right":
        neighborhood = side(True)
    elif direction == "left":
        neighborhood = side(False)
    else:
        neighborhood = {"call": "or", "args": [side(True), side(False)]}
    return {
        "exists": {
            "var": epsilon,
            "body": {
                "call": "and",
                "args": [
                    {"call": "gt", "args": [{"sym": epsilon}, {"int": "0"}]},
                    {"forall": {"var": variable, "body": {"call": "implies", "args": [neighborhood, condition]}}},
                ],
            },
        }
    }


def _quantified_symbol(name: str, compiler: Compiler):
    if name.startswith("__"):
        return compiler.quantifier(name)
    return compiler.symbol(name)


def analytic_taylor_supported(expr: dict, variable: str, point: dict) -> bool:
    if not _polynomial(expr, variable) and not _safe_analytic(expr, variable, point):
        return False
    if "int" not in point:
        return _safe_analytic(expr, variable, point)
    return _denominator_clear(expr, variable, int(point["int"]))


def series_share_local_neighborhood(left: dict, right: dict) -> bool:
    if left.get("variable") != right.get("variable") or left.get("point") != right.get("point"):
        return False
    if left.get("direction") != right.get("direction"):
        return False
    return _neighborhood_allows(left.get("validity") or [], left["variable"], left["point"], left.get("direction")) and _neighborhood_allows(
        right.get("validity") or [], right["variable"], right["point"], right.get("direction")
    )


def _neighborhood_allows(validity: list, variable: str, point: dict, direction: str | None) -> bool:
    if "int" not in point:
        return validity == []
    pivot = int(point["int"])
    for constraint in validity:
        if not isinstance(constraint, dict) or constraint.get("call") not in {"gt", "ge", "lt", "le"}:
            continue
        left, right = constraint["args"]
        if left.get("sym") != variable or "int" not in right:
            continue
        bound = int(right["int"])
        if direction in {None, "two_sided", "right"} and constraint["call"] in {"gt", "ge"} and bound > pivot:
            return False
        if direction in {None, "two_sided", "left"} and constraint["call"] in {"lt", "le"} and bound < pivot:
            return False
        if direction in {None, "two_sided"} and constraint["call"] == "gt" and bound >= pivot:
            return False
        if direction == "left" and constraint["call"] in {"gt", "ge"} and bound >= pivot:
            return False
    return True


def _and_all(items: list) -> dict:
    flat = [item for item in items if item and not _is_true(item)]
    if not flat:
        return {"const": "true"}
    if len(flat) == 1:
        return flat[0]
    return {"call": "and", "args": flat}


def _replace(node: dict, rules: dict[str, dict]) -> dict:
    if "sym" in node and node["sym"] in rules:
        return rules[node["sym"]]
    if "call" in node:
        return {"call": node["call"], "args": [_replace(arg, rules) for arg in node["args"]]}
    if "piecewise" in node:
        return node
    copied = {}
    for key, value in node.items():
        if isinstance(value, dict):
            copied[key] = _replace(value, rules)
        elif isinstance(value, list):
            copied[key] = [_replace(item, rules) if isinstance(item, dict) else item for item in value]
        else:
            copied[key] = value
    return copied


def _conjuncts(node: dict) -> list[dict]:
    if isinstance(node, dict) and node.get("call") == "and":
        found = []
        for arg in node["args"]:
            found.extend(_conjuncts(arg))
        return found
    return [node]


def _is_true(node: dict | None) -> bool:
    return node == {"const": "true"}


def _is_false(node: dict | None) -> bool:
    return node == {"const": "false"}


def _compare_ground(node: dict | None) -> bool | None:
    if not isinstance(node, dict) or node.get("call") not in {"gt", "ge", "lt", "le", "eq"}:
        return None
    left, right = node["args"]
    if "int" not in left or "int" not in right:
        return None
    first, second = int(left["int"]), int(right["int"])
    return {"gt": first > second, "ge": first >= second, "lt": first < second, "le": first <= second, "eq": first == second}[node["call"]]


def _integer_bounds_conflict(formula: dict | None) -> bool:
    if not isinstance(formula, dict):
        return False
    bounds: dict[str, list[tuple[str, int]]] = {}
    for item in _conjuncts(formula):
        if item.get("call") not in {"gt", "ge", "lt", "le"}:
            continue
        left, right = item["args"]
        if not left.get("sym") or "int" not in right:
            continue
        bounds.setdefault(left["sym"], []).append((item["call"], int(right["int"])))
    for pairs in bounds.values():
        lowers = [(operator, bound) for operator, bound in pairs if operator in {"gt", "ge"}]
        uppers = [(operator, bound) for operator, bound in pairs if operator in {"lt", "le"}]
        if not lowers or not uppers:
            continue
        lower_bound = max(bound for _operator, bound in lowers)
        upper_bound = min(bound for _operator, bound in uppers)
        lower_open = any(operator == "gt" for operator, bound in lowers if bound == lower_bound)
        upper_open = any(operator == "lt" for operator, bound in uppers if bound == upper_bound)
        if lower_bound > upper_bound or (lower_bound == upper_bound and (lower_open or upper_open)):
            return True
    return False


def _polynomial(expr: dict, variable: str) -> bool:
    if "int" in expr or "rational" in expr or "const" in expr:
        return True
    if "sym" in expr:
        return True
    if expr.get("call") in {"add", "sub", "mul", "neg"}:
        return all(_polynomial(arg, variable) for arg in expr["args"])
    if expr.get("call") == "pow":
        return _polynomial(expr["args"][0], variable) and "int" in expr["args"][1] and not expr["args"][1]["int"].startswith("-")
    return False


def _safe_analytic(expr: dict, variable: str, point: dict) -> bool:
    if _polynomial(expr, variable):
        return True
    if expr.get("call") in {"exp", "sin", "cos"}:
        return _safe_analytic(expr["args"][0], variable, point)
    if expr.get("call") in {"add", "mul"}:
        return all(_safe_analytic(arg, variable, point) for arg in expr["args"])
    return False


def _denominator_clear(expr: dict, variable: str, point: int) -> bool:
    if expr.get("call") == "div":
        value = _eval_number(expr["args"][1], variable, point)
        return value not in {None, 0} and _denominator_clear(expr["args"][0], variable, point)
    if expr.get("call") == "log":
        return False
    if "call" in expr:
        return all(_denominator_clear(arg, variable, point) for arg in expr["args"])
    return True


def _eval_number(expr: dict, variable: str, point: int) -> int | None:
    if "int" in expr:
        return int(expr["int"])
    if expr.get("sym") == variable:
        return point
    if "sym" in expr:
        return None
    if expr.get("call") == "add":
        values = [_eval_number(arg, variable, point) for arg in expr["args"]]
        if any(value is None for value in values):
            return None
        return sum(values)
    if expr.get("call") == "mul":
        values = [_eval_number(arg, variable, point) for arg in expr["args"]]
        if any(value is None for value in values):
            return None
        result = 1
        for value in values:
            result *= value
        return result
    return None


def referenced_symbols(node: dict, found: set[str] | None = None) -> set[str]:
    found = found if found is not None else set()
    if isinstance(node, dict):
        if "sym" in node:
            found.add(node["sym"])
        for value in node.values():
            if isinstance(value, (dict, list)):
                referenced_symbols(value, found)
    elif isinstance(node, list):
        for item in node:
            referenced_symbols(item, found)
    return found
