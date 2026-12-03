from dataclasses import dataclass, field
from typing import Any

from minerva.ir.canonical import STATIC_LIMITS
from minerva.ir.models import CALLS, IRError, TaskRequest, parse_ast
from minerva.registry import OperatorSpec

MAX_DEPTH = 32
MAX_MATRIX_ORDER = 64
MAX_PRECISION = 64

TOTAL_CALLS = {
    "add",
    "sub",
    "neg",
    "mul",
    "abs",
    "sign",
    "re",
    "im",
    "conjugate",
    "factorial",
    "matmul",
    "transpose",
    "dagger",
    "sin",
    "cos",
    "asin",
    "acos",
    "atan",
    "sinh",
    "cosh",
    "tanh",
    "sech",
    "csch",
    "coth",
    "exp",
    "gamma",
    "bessel_j",
    "dirac_delta",
    "heaviside_theta",
    "unit_step",
    "eq",
    "neq",
    "gt",
    "ge",
    "lt",
    "le",
    "element",
    "and",
    "or",
    "not",
}
PARTIAL_CALLS = {"div", "pow", "surd", "sqrt", "log", "tan", "sec", "csc", "cot", "diff"}


@dataclass
class DomainReport:
    status: str
    constraints: list[Any] = field(default_factory=list)
    branches: list[Any] | None = None
    reason: str | None = None

    def known(self) -> bool:
        return self.status == "known"


def validate_task(
    request: TaskRequest,
    operator: OperatorSpec,
    *,
    symbols: dict[str, Any],
    input_records: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    input_records = input_records or {}
    _check_budgets(request)
    if request.operator.id != operator.id or request.operator.version != operator.version:
        raise IRError("operator mismatch")
    missing = [
        argument.name
        for argument in operator.arguments
        if argument.required and argument.name not in request.arguments
    ]
    if missing:
        raise IRError("insufficient_parameters")
    unknown = set(request.arguments) - {argument.name for argument in operator.arguments}
    if unknown:
        raise IRError(f"parameters not allowed for {operator.id}: {sorted(unknown)}")
    ports = {port.name for port in operator.ports}
    if not request.publish.ports or any(port not in ports for port in request.publish.ports):
        raise IRError("unknown publish port")
    for slot, ref in request.inputs.items():
        record = input_records.get(slot)
        if record is None:
            raise IRError(f"unresolved input: {slot}")
        if record.get("record_id") != ref.record_id:
            raise IRError("input record mismatch")
        _check_series_admission(operator, record)
        _check_engine_object(operator, record)
    if operator.id == "calculus.differentiate" and "order" in request.arguments:
        order = request.arguments["order"]
        if isinstance(order, bool) or not isinstance(order, int) or order < 1:
            raise IRError("invalid derivative order")
    bound_inputs = set(request.inputs)
    for name, value in request.arguments.items():
        if isinstance(value, list) and name == "rules":
            for rule in value:
                _check_rule(rule, symbols)
                walk_ast(
                    parse_ast(rule["replacement"]),
                    symbols=symbols,
                    inputs=bound_inputs,
                    params=set(),
                    branch_params=set(),
                    depth=1,
                )
            continue
        if isinstance(value, (str, int)):
            if name in {"variable", "function_symbol", "frequency_variable"} or (
                isinstance(value, str) and value.startswith("sym_")
            ):
                _require_symbol(symbols, value)
            continue
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            for item in value:
                _require_symbol(symbols, item)
            continue
        walk_ast(
            parse_ast(value),
            symbols=symbols,
            inputs=bound_inputs,
            params=set(),
            branch_params=set(),
            depth=1,
        )
    if operator.id == "linalg.linear_solve":
        _check_space(parse_ast(request.arguments["matrix"]), parse_ast(request.arguments["rhs"]), matmul=True)
    if operator.id == "linalg.eigensystem":
        rows = parse_ast(request.arguments["matrix"])["matrix"]
        if len(rows) != len(rows[0]):
            raise IRError("eigensystem requires a square matrix")
    for assumption in request.context.local_assumptions:
        walk_ast(
            parse_ast(assumption),
            symbols=symbols,
            inputs=set(),
            params=set(),
            branch_params=set(),
            depth=1,
        )
    domains = []
    for value in request.arguments.values():
        if isinstance(value, dict):
            domains.append(extract_domain(parse_ast(value)))
    return {"domains": domains, "limits": effective_limits(request)}


def walk_ast(
    node: dict[str, Any],
    *,
    symbols: dict[str, Any],
    inputs: set[str],
    params: set[str],
    branch_params: set[str],
    depth: int,
) -> None:
    if depth > MAX_DEPTH:
        raise IRError("expression_depth exceeds 32")
    kind = _kind(node)
    if kind == "sym":
        _require_symbol(symbols, node["sym"])
        return
    if kind == "param":
        if node["param"] not in params:
            raise IRError(f"unbound parameter: {node['param']}")
        return
    if kind == "branch_param":
        if node["branch_param"] not in branch_params:
            raise IRError(f"unbound branch parameter: {node['branch_param']}")
        return
    if kind == "input":
        if node["input"] not in inputs:
            raise IRError(f"unknown input slot: {node['input']}")
        return
    if kind == "call":
        if node["call"] not in CALLS:
            raise IRError(f"whitelist rejected call: {node['call']}")
        for arg in node["args"]:
            walk_ast(arg, symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        _check_call_shape(node)
        return
    if kind == "apply":
        walk_ast(node["apply"]["func"], symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        for arg in node["apply"]["args"]:
            walk_ast(arg, symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        return
    if kind == "derivative_at":
        body = node["derivative_at"]
        func = body["func"]
        if _kind(func) != "sym" or symbols.get(func["sym"], {}).get("kind") != "function_symbol":
            raise IRError("derivative_at requires a function symbol")
        walk_ast(func, symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        for arg in body["args"]:
            walk_ast(arg, symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        return
    if kind in {"vector", "row_vector"}:
        _check_tensor_items(node[kind], symbols, inputs, params, branch_params, depth)
        return
    if kind == "matrix":
        rows = node["matrix"]
        order = max(len(rows), len(rows[0]))
        if order > MAX_MATRIX_ORDER:
            raise IRError("matrix_order exceeds 64")
        for row in rows:
            _check_tensor_items(row, symbols, inputs, params, branch_params, depth)
        return
    if kind == "piecewise":
        for branch in node["piecewise"]["branches"]:
            walk_ast(branch["expr"], symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
            walk_ast(branch["condition"], symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        walk_ast(node["piecewise"]["default"], symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)
        return
    if kind in {"int", "rational", "approx", "const", "domain"}:
        return
    raise IRError("unsupported expression")


def extract_domain(node: dict[str, Any], *, require_real: bool = False, bound: set[str] | None = None) -> DomainReport:
    bound = set(bound or set())
    kind = _kind(node)
    if kind in {"int", "rational", "approx", "const", "domain", "sym", "param", "branch_param", "input"}:
        return DomainReport("known")
    if kind == "piecewise":
        branches = []
        for branch in node["piecewise"]["branches"]:
            report = extract_domain(branch["expr"], require_real=require_real, bound=bound)
            if not report.known():
                return report
            branches.append({"condition": branch["condition"], "constraints": report.constraints, "branches": report.branches})
        default = extract_domain(node["piecewise"]["default"], require_real=require_real, bound=bound)
        if not default.known():
            return default
        return DomainReport("known", constraints=[], branches=branches)
    if kind == "call":
        name = node["call"]
        if name not in TOTAL_CALLS and name not in PARTIAL_CALLS:
            return DomainReport("unknown", reason="unsupported_construct")
        child_bound = set(bound)
        if name == "diff" and len(node["args"]) >= 2 and _kind(node["args"][1]) == "sym":
            child_bound.add(node["args"][1]["sym"])
        constraints: list[Any] = []
        for arg in node["args"]:
            report = extract_domain(arg, require_real=require_real, bound=child_bound)
            if not report.known():
                return report
            constraints.extend(_free_constraints(report.constraints, child_bound))
        constraints.extend(_partial_constraints(node, require_real=require_real))
        return DomainReport("known", constraints=_free_constraints(constraints, bound))
    if kind in {"apply", "derivative_at", "vector", "row_vector", "matrix"}:
        return DomainReport("known")
    return DomainReport("unknown", reason="unsupported_construct")


def effective_limits(request: TaskRequest) -> dict[str, int]:
    if "memory_mb" in request.limits.model_fields_set:
        raise IRError("memory_mb is unsupported")
    supplied = request.limits.model_dump()
    explicit = {key for key, value in supplied.items() if value is not None}
    resolved = {key: supplied[key] if key in explicit else STATIC_LIMITS[key] for key in STATIC_LIMITS}
    for key, hard in STATIC_LIMITS.items():
        if resolved[key] > hard:
            raise IRError(f"{key} exceeds server limit")
    if "condition_total_ms" not in explicit:
        resolved["condition_total_ms"] = min(resolved["condition_total_ms"], resolved["wall_time_ms"])
    if "condition_query_ms" not in explicit:
        resolved["condition_query_ms"] = min(resolved["condition_query_ms"], resolved["condition_total_ms"])
    if resolved["condition_total_ms"] > resolved["wall_time_ms"] or resolved["condition_query_ms"] > resolved["condition_total_ms"]:
        raise IRError("condition budget exceeds wall clock")
    return resolved


def _check_budgets(request: TaskRequest) -> None:
    precision = request.evaluation.working_precision
    if precision is not None and precision > MAX_PRECISION:
        raise IRError("working_precision exceeds 64")
    effective_limits(request)


def _check_engine_object(operator: OperatorSpec, record: dict[str, Any]) -> None:
    if record.get("kind") != "engine_object":
        return
    heads = list((record.get("payload") or {}).get("unmapped_heads") or [])
    allowed = set(operator.engine_object_adapters)
    if not heads or any(head not in allowed for head in heads):
        raise IRError("engine_object has no registered adapter")


def _check_series_admission(operator: OperatorSpec, record: dict[str, Any]) -> None:
    if record.get("kind") != "series":
        return
    semantics = record.get("series_semantics")
    if semantics == "analytic_taylor" and record.get("acceptance_basis") == "input_definition":
        raise IRError("analytic_taylor cannot be self-declared")
    if not operator.series.admits or semantics not in operator.series.semantics:
        raise IRError("series input is not admitted")


def _check_rule(rule: Any, symbols: dict[str, Any]) -> None:
    if not isinstance(rule, dict) or set(rule) != {"target_sym", "replacement"}:
        raise IRError("substitution rules must target declared symbols simultaneously")
    _require_symbol(symbols, rule["target_sym"])


def _require_symbol(symbols: dict[str, Any], symbol_id: str) -> None:
    if symbol_id not in symbols:
        raise IRError(f"undeclared symbol: {symbol_id}")


def _check_tensor_items(items: list[Any], symbols: dict[str, Any], inputs: set[str], params: set[str], branch_params: set[str], depth: int) -> None:
    for item in items:
        walk_ast(item, symbols=symbols, inputs=inputs, params=params, branch_params=branch_params, depth=depth + 1)


def _check_call_shape(node: dict[str, Any]) -> None:
    name = node["call"]
    args = node["args"]
    if name == "matmul":
        if len(args) != 2 or any(_kind(arg) not in {"matrix", "vector", "row_vector"} for arg in args):
            raise IRError("matmul requires vector or matrix arguments")
        _check_space(args[0], args[1], matmul=True)
    elif name == "mul" and any(_kind(arg) in {"matrix", "vector", "row_vector"} for arg in args):
        if sum(_kind(arg) in {"matrix", "vector", "row_vector"} for arg in args) > 1:
            raise IRError("mul cannot combine two tensors")
    elif name in {"transpose", "dagger"}:
        if len(args) != 1 or _kind(args[0]) not in {"matrix", "vector", "row_vector"}:
            raise IRError(f"{name} is a coordinate operation on one tensor")
    elif name in {"add", "sub"} and any(_kind(arg) in {"matrix", "vector", "row_vector"} for arg in args):
        tensors = [arg for arg in args if _kind(arg) in {"matrix", "vector", "row_vector"}]
        if len(tensors) == 2:
            _check_space(tensors[0], tensors[1], matmul=False)


def _space_basis(node: dict[str, Any]) -> tuple[str | None, str | None]:
    kind = _kind(node)
    if kind == "matrix":
        return node.get("domain_space_id", node.get("space_id")), node.get("domain_basis", node.get("basis"))
    return node.get("space_id"), node.get("basis")


def _check_space(left: dict[str, Any], right: dict[str, Any], *, matmul: bool) -> None:
    left_space, left_basis = _space_basis(left)
    if matmul and _kind(left) == "matrix":
        left_space = left.get("domain_space_id", left.get("space_id"))
        left_basis = left.get("domain_basis", left.get("basis"))
    right_space, right_basis = _space_basis(right)
    if left_space and right_space and left_space != right_space:
        raise IRError("space_id conflict")
    if (left_basis is None) != (right_basis is None) and (left_basis or right_basis):
        if (left_space or right_space) and (left_basis or right_basis):
            raise IRError("unknown basis is not compatible with a declared basis")
    if left_basis and right_basis and left_basis != right_basis:
        raise IRError("basis conflict")


def _partial_constraints(node: dict[str, Any], *, require_real: bool) -> list[Any]:
    name = node["call"]
    args = node["args"]
    if name == "div" and len(args) == 2:
        return [_neq(args[1], _zero())]
    if name == "pow" and len(args) == 2 and _negative_number(args[1]):
        return [_neq(args[0], _zero())]
    if name == "surd" and len(args) == 2:
        return [_ge(args[0], _zero())] if _even_root(args[1]) else []
    if name == "sqrt" and args and require_real:
        return [_ge(args[0], _zero())]
    if name == "log" and args:
        return [_gt(args[0], _zero())] if require_real else [_neq(args[0], _zero())]
    if name == "tan" and args:
        return [_neq({"call": "cos", "args": [args[0]]}, _zero())]
    if name == "sec" and args:
        return [_neq({"call": "cos", "args": [args[0]]}, _zero())]
    if name in {"csc", "cot"} and args:
        return [_neq({"call": "sin", "args": [args[0]]}, _zero())]
    return []


def _free_constraints(constraints: list[Any], bound: set[str]) -> list[Any]:
    return [constraint for constraint in constraints if not _mentions(constraint, bound)]


def _mentions(node: Any, names: set[str]) -> bool:
    if not isinstance(node, dict) or not names:
        return False
    if node.get("sym") in names:
        return True
    for value in node.values():
        if isinstance(value, dict) and _mentions(value, names):
            return True
        if isinstance(value, list) and any(_mentions(item, names) for item in value):
            return True
    return False


def _negative_number(node: dict[str, Any]) -> bool:
    if "int" in node:
        return node["int"].startswith("-") and node["int"] != "-0"
    if "rational" in node:
        return str(node["rational"][0]).startswith("-")
    return False


def _even_root(node: dict[str, Any]) -> bool:
    if "int" not in node:
        return False
    try:
        return int(node["int"]) % 2 == 0
    except ValueError:
        return False


def _zero() -> dict[str, str]:
    return {"int": "0"}


def _neq(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    return {"call": "neq", "args": [left, right]}


def _gt(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    return {"call": "gt", "args": [left, right]}


def _ge(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    return {"call": "ge", "args": [left, right]}


def _kind(node: dict[str, Any]) -> str:
    for key in ("int", "rational", "approx", "const", "domain", "sym", "param", "branch_param", "input", "call", "apply", "derivative_at", "vector", "row_vector", "matrix", "piecewise"):
        if key in node:
            return key
    raise IRError("unsupported expression")
