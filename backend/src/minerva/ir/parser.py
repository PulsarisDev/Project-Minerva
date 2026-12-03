from minerva.ir.canonical import payload_hash_bytes
from minerva.ir.unparser import Compiler
from minerva.ir.wxf_reader import (
    WLAssociation,
    WLBigInteger,
    WLBigReal,
    WLFunction,
    WLInt,
    WLReal,
    WLRule,
    WLString,
    WLSymbol,
    read_wxf,
    read_wxf_with_spans,
    symbol_full,
    unwrap_transport,
)

CONSTANTS = {
    "System`Pi": "pi",
    "System`E": "e",
    "System`I": "i",
    "System`Infinity": "inf",
    "System`ComplexInfinity": "complex_inf",
    "System`True": "true",
    "System`False": "false",
}
HEADS = {
    "System`Plus": "add",
    "System`Times": "mul",
    "System`Subtract": "sub",
    "System`Divide": "div",
    "System`Power": "pow",
    "System`Surd": "surd",
    "System`Sqrt": "sqrt",
    "System`Abs": "abs",
    "System`Sign": "sign",
    "System`Re": "re",
    "System`Im": "im",
    "System`Conjugate": "conjugate",
    "System`Factorial": "factorial",
    "System`Dot": "matmul",
    "System`Transpose": "transpose",
    "System`ConjugateTranspose": "dagger",
    "System`Sin": "sin",
    "System`Cos": "cos",
    "System`Tan": "tan",
    "System`Sec": "sec",
    "System`Csc": "csc",
    "System`Cot": "cot",
    "System`ArcSin": "asin",
    "System`ArcCos": "acos",
    "System`ArcTan": "atan",
    "System`Sinh": "sinh",
    "System`Cosh": "cosh",
    "System`Tanh": "tanh",
    "System`Sech": "sech",
    "System`Csch": "csch",
    "System`Coth": "coth",
    "System`Exp": "exp",
    "System`Log": "log",
    "System`Gamma": "gamma",
    "System`BesselJ": "bessel_j",
    "System`DiracDelta": "dirac_delta",
    "System`HeavisideTheta": "heaviside_theta",
    "System`UnitStep": "unit_step",
    "System`Equal": "eq",
    "System`Unequal": "neq",
    "System`Greater": "gt",
    "System`GreaterEqual": "ge",
    "System`Less": "lt",
    "System`LessEqual": "le",
    "System`Element": "element",
    "System`And": "and",
    "System`Or": "or",
    "System`Not": "not",
}
DOMAINS = {"System`Reals": "reals", "System`Complexes": "complexes", "System`Integers": "integers"}


class UnknownHead(Exception):
    def __init__(self, heads: list[str]) -> None:
        super().__init__(", ".join(heads))
        self.heads = heads


def parse_transport(payload: bytes, compiler: Compiler | None = None) -> dict:
    compiler = compiler or Compiler()
    envelope, spans = read_wxf_with_spans(payload)
    node = unwrap_transport(envelope)
    return parse_output(node, compiler, raw=payload, spans=spans)


def parse_output(node: object, compiler: Compiler, *, raw: bytes = b"", spans: dict[int, tuple[int, int]] | None = None) -> dict:
    mapping = _mapping(node)
    if mapping is not None and "execution" in mapping:
        return _envelope(mapping, compiler, raw, spans)
    try:
        return _math_output(node, compiler)
    except UnknownHead as exc:
        return _engine_object(raw, exc.heads, node=node, spans=spans)


def parse_math(node: object, compiler: Compiler) -> dict:
    if isinstance(node, (WLInt, WLBigInteger)):
        return {"int": str(node.value if isinstance(node, WLInt) else node.text)}
    if isinstance(node, WLReal):
        return {"approx": {"value": repr(node.value), "precision": "machine"}}
    if isinstance(node, WLBigReal):
        return {"approx": _split_bigreal(node.text)}
    if isinstance(node, WLSymbol):
        return _symbol(node, compiler)
    if isinstance(node, WLString):
        raise UnknownHead(["String"])
    if not isinstance(node, WLFunction):
        raise UnknownHead([type(node).__name__])
    head = symbol_full(node.head)
    if head == "System`Rational" and len(node.args) == 2:
        left = parse_math(node.args[0], compiler)
        right = parse_math(node.args[1], compiler)
        return {"rational": [left["int"], right["int"]]}
    if head == "System`DirectedInfinity":
        return {"const": "neg_inf"}
    if head == "System`SetPrecision" and len(node.args) == 2:
        return _approx_from_set_precision(node, compiler)
    if head == "System`N" and len(node.args) == 1:
        inner = parse_math(node.args[0], compiler)
        if "rational" in inner or "int" in inner:
            return {"approx": {"value": _number_text(inner), "precision": "machine"}}
    if head == "System`ConditionalExpression" and len(node.args) == 2:
        return {
            "piecewise": {
                "branches": [
                    {
                        "expr": parse_math(node.args[0], compiler),
                        "condition": parse_math(node.args[1], compiler),
                    }
                ],
                "default": {"const": "complex_inf"},
            }
        }
    if head == "System`Piecewise":
        return _piecewise(node, compiler)
    if head == "System`SeriesData":
        raise UnknownHead(["SeriesData"])
    if head == "System`List":
        return {"vector": [parse_math(arg, compiler) for arg in node.args]}
    if head == "System`D" and len(node.args) == 2:
        return {"call": "diff", "args": [parse_math(node.args[0], compiler), *_diff_spec(node.args[1], compiler)]}
    if head == "System`Derivative":
        raise UnknownHead(["Derivative"])
    if isinstance(node.head, WLFunction) and symbol_full(node.head.head) == "System`Derivative":
        return _derivative_at(node, compiler)
    if head == f"{compiler.scope}G`g" and node.args:
        identifier = f"g_{_int(node.args[0])}"
        compiler.dynamic_map[f"G:{identifier}"] = f"{compiler.scope}G`g[{_int(node.args[0])}]"
        return {"branch_param": identifier}
    if isinstance(node.head, WLFunction) and symbol_full(node.head.head) == f"{compiler.scope}G`g" and node.head.args:
        identifier = f"g_{_int(node.head.args[0])}"
        compiler.dynamic_map[f"G:{identifier}"] = f"{compiler.scope}G`g[{_int(node.head.args[0])}]"
        return {
            "apply": {
                "func": {"branch_param": identifier},
                "args": [parse_math(arg, compiler) for arg in node.args],
            }
        }
    name = HEADS.get(head or "")
    if name is None:
        if head == "System`Minus" and len(node.args) == 1:
            return {"call": "neg", "args": [parse_math(node.args[0], compiler)]}
        raise UnknownHead([head or "compound"])
    return {"call": name, "args": [parse_math(arg, compiler) for arg in node.args]}


def _math_output(node: object, compiler: Compiler) -> dict:
    if isinstance(node, WLFunction) and symbol_full(node.head) == "System`SeriesData":
        return {"kind": "series", "payload": _series(node, compiler), "generated_conditions": [], "relation": "asymptotic_expansion"}
    generated: list[dict] = []
    current = node
    if isinstance(current, WLFunction) and symbol_full(current.head) == "System`ConditionalExpression":
        generated.append(parse_math(current.args[1], compiler))
        current = current.args[0]
    return {
        "kind": "expression",
        "payload": parse_math(current, compiler),
        "generated_conditions": generated,
        "relation": "equivalent",
    }


def _envelope(mapping: dict, compiler: Compiler, raw: bytes, spans: dict[int, tuple[int, int]] | None = None) -> dict:
    ports = {}
    port_map = _mapping(mapping.get("ports")) or {}
    for name, value in port_map.items():
        body = _mapping(value) or {}
        kind = _text(body.get("kind")) or "expression"
        relation = _text(body.get("relation"))
        semantics = _text(body.get("series_semantics"))
        try:
            if kind == "solution_set":
                parsed = {"kind": "solution_set", "payload": _solution_set(body.get("value"), compiler), "generated_conditions": [], "relation": relation}
            elif kind == "eigensystem":
                parsed = {"kind": "eigensystem", "payload": _eigensystem(body.get("value"), compiler), "generated_conditions": [], "relation": relation}
            else:
                parsed = _math_output(body.get("value"), compiler)
        except UnknownHead as exc:
            parsed = _engine_object(raw, exc.heads, node=body.get("value"), spans=spans)
            parsed["relation"] = relation
            ports[name] = parsed
            continue
        if kind == "series" and parsed["kind"] != "series":
            raise UnknownHead(["series"])
        if parsed["kind"] == "series" and semantics:
            parsed["payload"]["series_semantics"] = semantics
            parsed["series_semantics"] = semantics
        parsed["relation"] = relation or parsed.get("relation")
        extra = body.get("generated_conditions")
        if isinstance(extra, WLFunction) and symbol_full(extra.head) == "System`List":
            parsed["generated_conditions"] = [parse_math(arg, compiler) for arg in extra.args]
        ports[name] = parsed
    return {
        "execution": _text(mapping.get("execution")),
        "solver": _text(mapping.get("solver")),
        "reason": _text(mapping.get("reason")),
        "ports": ports,
        "checks": _checks(mapping.get("checks"), compiler),
        "conditions": {key: _text(value) for key, value in (_mapping(mapping.get("conditions")) or {}).items()},
    }


def _solution_set(node: object, compiler: Compiler) -> dict:
    if isinstance(node, WLFunction) and symbol_full(node.head) == "System`List" and not node.args:
        return {"branches": [], "completeness": "complete"}
    groups = node.args if isinstance(node, WLFunction) and symbol_full(node.head) == "System`List" else ()
    if groups and all(isinstance(group, WLFunction) and symbol_full(group.head) == "System`List" for group in groups):
        solutions = groups
    elif groups:
        solutions = [node]
    else:
        solutions = []
    branches = []
    for solution in solutions:
        rules = solution.args if isinstance(solution, WLFunction) else ()
        assignments = []
        parameters = []
        conditions = []
        for rule in rules:
            if not isinstance(rule, WLFunction) or symbol_full(rule.head) not in {"System`Rule", "System`RuleDelayed"}:
                continue
            target, value, condition = _solution_assignment(rule.args[0], rule.args[1], compiler)
            assignments.append({"target": target, "value": value})
            parameters.extend(_generated_parameters(rule.args[1], compiler))
            if condition is not None:
                conditions.append(condition)
        branch_condition = None
        if len(conditions) == 1:
            branch_condition = conditions[0]
        elif conditions:
            branch_condition = {"call": "and", "args": conditions}
        branches.append({"assignments": assignments, "parameters": _unique_parameters(parameters), "condition": branch_condition})
    return {"branches": branches, "completeness": "unknown" if branches else "complete"}


def _peel_condition(node: object, compiler: Compiler) -> tuple[object, dict | None]:
    if isinstance(node, WLFunction) and symbol_full(node.head) == "System`ConditionalExpression" and len(node.args) == 2:
        return node.args[0], parse_math(node.args[1], compiler)
    return node, None


def _solution_assignment(target_node: object, value_node: object, compiler: Compiler) -> tuple[dict, dict, dict | None]:
    value_node, condition = _peel_condition(value_node, compiler)
    if isinstance(value_node, WLFunction) and symbol_full(value_node.head) == "System`Function" and len(value_node.args) >= 2:
        slots = value_node.args[0]
        slot_nodes = slots.args if isinstance(slots, WLFunction) and symbol_full(slots.head) == "System`List" else ()
        body, inner = _peel_condition(value_node.args[1], compiler)
        return (
            {
                "apply": {
                    "func": parse_math(target_node, compiler),
                    "args": [parse_math(slot, compiler) for slot in slot_nodes],
                }
            },
            parse_math(body, compiler),
            condition or inner,
        )
    return parse_math(target_node, compiler), parse_math(value_node, compiler), condition


def _eigensystem(node: object, compiler: Compiler) -> dict:
    parsed = parse_math(node, compiler)
    rows = parsed.get("vector") or []
    groups = []
    if len(rows) >= 2 and "vector" in rows[0] and "vector" in rows[1]:
        for eigenvalue, vector in zip(rows[0]["vector"], rows[1]["vector"]):
            existing = next((item for item in groups if item["eigenvalue"] == eigenvalue), None)
            if existing is None:
                groups.append({"eigenvalue": eigenvalue, "multiplicity": 1, "eigenspace_basis": [vector]})
            else:
                existing["multiplicity"] += 1
                existing["eigenspace_basis"].append(vector)
    return {
        "ordering": "unordered",
        "multiplicities_preserved": True,
        "normalization": "unspecified",
        "phase_fixed": False,
        "items": groups,
    }


def _generated_parameters(node: object, compiler: Compiler) -> list[dict]:
    found = []
    generated_head = f"{compiler.scope}G`g"
    if isinstance(node, WLFunction) and isinstance(node.head, WLSymbol) and node.head.full == generated_head and node.args:
        identifier = f"g_{_int(node.args[0])}"
        compiler.dynamic_map[f"G:{identifier}"] = f"{generated_head}[{_int(node.args[0])}]"
        found.append({"id": identifier, "kind": "integration_constant", "arity": None})
    elif isinstance(node, WLFunction) and isinstance(node.head, WLFunction) and isinstance(node.head.head, WLSymbol) and node.head.head.full == generated_head:
        identifier = f"g_{_int(node.head.args[0])}"
        compiler.dynamic_map[f"G:{identifier}"] = f"{generated_head}[{_int(node.head.args[0])}]"
        found.append({"id": identifier, "kind": "arbitrary_function", "arity": len(node.args)})
    elif isinstance(node, WLFunction):
        found.extend(_generated_parameters(node.head, compiler))
        for arg in node.args:
            found.extend(_generated_parameters(arg, compiler))
    return found


def _unique_parameters(parameters: list[dict]) -> list[dict]:
    seen = set()
    unique = []
    for parameter in parameters:
        if parameter["id"] in seen:
            continue
        seen.add(parameter["id"])
        unique.append(parameter)
    return unique


def _engine_object(raw: bytes, heads: list[str], *, node: object | None = None, spans: dict[int, tuple[int, int]] | None = None) -> dict:
    if node is not None and spans is not None and id(node) in spans:
        start, end = spans[id(node)]
        raw = raw[:2] + raw[start:end]
    return {
        "kind": "engine_object",
        "payload": {
            "format": "wxf",
            "format_version": "8",
            "content_hash": payload_hash_bytes(raw),
            "unmapped_heads": heads,
            "engine_version": None,
            "symbol_map": {},
        },
        "payload_wxf": raw,
        "generated_conditions": [],
        "relation": None,
        "allowed_consumers": [],
    }


def _symbol(node: WLSymbol, compiler: Compiler) -> dict:
    if node.full in CONSTANTS:
        return {"const": CONSTANTS[node.full]}
    if node.full in DOMAINS:
        return {"domain": DOMAINS[node.full]}
    binding = compiler.inverse.get(node.full)
    if binding is None:
        raise UnknownHead([node.full])
    if binding["bucket"] == "S":
        return {"sym": binding["id"]}
    if binding["bucket"] == "P":
        return {"param": binding["id"].split("#", 1)[0]}
    if binding["bucket"] == "G":
        return {"branch_param": binding["id"]}
    return {"sym": binding["id"]}


def _piecewise(node: WLFunction, compiler: Compiler) -> dict:
    rows = node.args[0]
    if not isinstance(rows, WLFunction) or symbol_full(rows.head) != "System`List":
        raise UnknownHead(["Piecewise"])
    branches = []
    for pair in rows.args:
        if not isinstance(pair, WLFunction) or len(pair.args) != 2:
            raise UnknownHead(["Piecewise"])
        branches.append({"expr": parse_math(pair.args[0], compiler), "condition": parse_math(pair.args[1], compiler)})
    default = parse_math(node.args[1], compiler) if len(node.args) > 1 else {"const": "complex_inf"}
    return {"piecewise": {"branches": branches, "default": default}}


def _series(node: WLFunction, compiler: Compiler) -> dict:
    variable = parse_math(node.args[0], compiler)["sym"]
    point = parse_math(node.args[1], compiler)
    coefficients = node.args[2]
    nmin = _int(node.args[3])
    terms = []
    for offset, coefficient in enumerate(coefficients.args):
        terms.append({"power": {"int": str(nmin + offset)}, "coefficient": parse_math(coefficient, compiler)})
    return {
        "variable": variable,
        "point": point,
        "series_semantics": "asymptotic_big_o",
        "order": max((nmin + index for index in range(len(terms))), default=0),
        "terms": terms,
        "remainder_order": _int(node.args[4]),
    }


def _derivative_at(node: WLFunction, compiler: Compiler) -> dict:
    derivative = node.head
    orders = [_int(arg) for arg in derivative.args]
    if not node.args:
        raise UnknownHead(["Derivative"])
    func_applied = node.args[0] if False else node
    # Derivative[orders][func][args] arrives as ((Derivative[orders])[func])[args]
    applied = node
    args = list(applied.args)
    func_node = applied.head
    if isinstance(func_node, WLFunction) and isinstance(func_node.head, WLFunction):
        func = parse_math(func_node.args[0], compiler)
        return {"derivative_at": {"func": func, "orders": orders, "args": [parse_math(arg, compiler) for arg in args]}}
    raise UnknownHead(["Derivative"])


def _diff_spec(node: object, compiler: Compiler) -> list[dict]:
    if isinstance(node, WLFunction) and symbol_full(node.head) == "System`List":
        return [parse_math(node.args[0], compiler), {"int": str(_int(node.args[1]))}]
    return [parse_math(node, compiler), {"int": "1"}]


def _approx_from_set_precision(node: WLFunction, compiler: Compiler) -> dict:
    number = parse_math(node.args[0], compiler)
    precision = node.args[1]
    if isinstance(precision, (WLInt, WLBigInteger)):
        shown = str(precision.value if isinstance(precision, WLInt) else precision.text)
    else:
        shown = _number_text(parse_math(precision, compiler))
    return {"approx": {"value": _number_text(number), "precision": shown}}


def _split_bigreal(text: str) -> dict:
    if "``" in text:
        value, accuracy = text.split("``", 1)
        return {"value": value, "accuracy": accuracy}
    if "`" in text:
        value, precision = text.split("`", 1)
        return {"value": value, "precision": precision}
    return {"value": text, "precision": "machine"}


def _number_text(node: dict) -> str:
    if "int" in node:
        return node["int"]
    if "rational" in node:
        numerator, denominator = node["rational"]
        if denominator == "1":
            return numerator
        return f"{numerator}/{denominator}"
    return node.get("approx", {}).get("value", "")


def _int(node: object) -> int:
    if isinstance(node, WLInt):
        return node.value
    if isinstance(node, WLBigInteger):
        return int(node.text)
    raise UnknownHead(["Integer"])


def _text(node: object) -> str | None:
    if isinstance(node, WLString):
        return node.value
    if isinstance(node, WLSymbol):
        return node.full
    return None


def _mapping(node: object) -> dict | None:
    rules: list[WLRule] = []
    if isinstance(node, WLAssociation):
        rules = list(node.rules)
    elif isinstance(node, WLFunction) and symbol_full(node.head) == "System`Association":
        for arg in node.args:
            if isinstance(arg, WLFunction) and symbol_full(arg.head) in {"System`Rule", "System`RuleDelayed"}:
                rules.append(WLRule(arg.args[0], arg.args[1], symbol_full(arg.head) == "System`RuleDelayed"))
            elif isinstance(arg, WLRule):
                rules.append(arg)
    else:
        return None
    mapped = {}
    for rule in rules:
        if rule.delayed:
            raise UnknownHead(["RuleDelayed"])
        key = _text(rule.lhs)
        if key is None:
            raise UnknownHead(["AssociationKey"])
        mapped[key] = rule.rhs
    return mapped


def decode_wl(node: object):
    if isinstance(node, WLString):
        return node.value
    if isinstance(node, WLSymbol):
        name = node.full
        return name.removeprefix("System`")
    if isinstance(node, WLInt):
        return int(node.value)
    if isinstance(node, WLBigInteger):
        return int(node.text)
    if isinstance(node, WLReal):
        return str(node.value)
    if isinstance(node, WLBigReal):
        return node.text
    if isinstance(node, (WLFunction, WLAssociation)):
        mapping = _mapping(node)
        if mapping is not None:
            return {key: decode_wl(value) for key, value in mapping.items()}
        if isinstance(node, WLFunction) and symbol_full(node.head) == "System`List":
            return [decode_wl(arg) for arg in node.args]
    if isinstance(node, (int, str)):
        return node
    text = _text(node)
    return text if text is not None else node


def _checks(node: object, compiler: Compiler) -> list[dict]:
    del compiler
    if not isinstance(node, WLFunction) or symbol_full(node.head) != "System`List":
        return []
    checks = []
    for item in node.args:
        body = _mapping(item) or {}
        checks.append({key: decode_wl(value) for key, value in body.items()})
    return checks
