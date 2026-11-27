from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

IR_TASK_VERSION = "minerva.task/2"
IR_RESULT_VERSION = "minerva.result/2"
RESULT_PROTOCOL = "minerva.runtime/2"

CONSTANTS = {"pi", "e", "i", "inf", "neg_inf", "complex_inf", "true", "false"}
DOMAINS = {"reals", "complexes", "integers"}
SERIES_SEMANTICS = {"analytic_taylor", "formal_power_series", "asymptotic_big_o"}
CALLS = {
    "add",
    "sub",
    "neg",
    "mul",
    "div",
    "pow",
    "surd",
    "sqrt",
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
    "tan",
    "sec",
    "csc",
    "cot",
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
    "log",
    "gamma",
    "bessel_j",
    "dirac_delta",
    "heaviside_theta",
    "unit_step",
    "diff",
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
NODE_KEYS = (
    "int",
    "rational",
    "approx",
    "const",
    "domain",
    "sym",
    "param",
    "branch_param",
    "input",
    "call",
    "apply",
    "derivative_at",
    "vector",
    "row_vector",
    "matrix",
    "piecewise",
)


class IRError(Exception):
    pass


class OperatorRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    version: str


class InputRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str


class TaskContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int | None = None
    symbols: dict[str, Any] = Field(default_factory=dict)
    local_assumptions: list[Any] = Field(default_factory=list)


class EvaluationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    arithmetic: Literal["exact", "approximate"] = "exact"
    working_precision: int | None = None
    tolerance: str | None = None
    seed: int | None = None


class PolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_validity: Literal["require_implied", "narrow_scope"] = "require_implied"
    assumption_consistency: Literal["require_satisfiable"] = "require_satisfiable"
    generated_conditions: Literal["preserve"] = "preserve"


class PublishSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ports: list[str]


class LimitSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wall_time_ms: int | None = None
    memory_mb: int | None = None
    output_bytes: int | None = None
    condition_total_ms: int | None = None
    condition_query_ms: int | None = None


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ir_version: Literal["minerva.task/2"]
    task_id: str | None = None
    session_id: str | None = None
    context: TaskContext = Field(default_factory=TaskContext)
    inputs: dict[str, InputRef] = Field(default_factory=dict)
    operator: OperatorRef
    arguments: dict[str, Any]
    evaluation: EvaluationSpec = Field(default_factory=EvaluationSpec)
    policies: PolicySpec = Field(default_factory=PolicySpec)
    publish: PublishSpec
    limits: LimitSpec = Field(default_factory=LimitSpec)


class TaskResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ir_version: Literal["minerva.result/2"]
    task_id: str
    session_id: str | None = None
    attempt_id: str | None = None
    execution_status: Literal[
        "succeeded",
        "precondition_blocked",
        "validation_failed",
        "timed_out",
        "resource_exceeded",
        "engine_failed",
    ]
    solver_outcome: Literal[
        "computed",
        "empty_solution_set",
        "no_symbolic_solution_found",
        "unevaluated",
    ] | None = None
    output_commit_status: Literal["committed", "not_committed"]
    reason_code: str | None = None
    outputs: dict[str, Any] = Field(default_factory=dict)
    checks: list[Any] = Field(default_factory=list)
    manifest_id: str | None = None
    diagnostics: list[Any] = Field(default_factory=list)


class SeriesTerm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    power: Any
    coefficient: Any


class SeriesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variable: str
    point: Any
    direction: str | None = None
    series_semantics: Literal["analytic_taylor", "formal_power_series", "asymptotic_big_o"]
    order: int
    terms: list[SeriesTerm]
    remainder_order: int


class EigenItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    eigenvalue: Any
    multiplicity: int
    eigenspace_basis: list[Any]


class EigensystemPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ordering: Literal["unordered"]
    multiplicities_preserved: Literal[True] = True
    normalization: Literal["unspecified"] = "unspecified"
    phase_fixed: Literal[False] = False
    items: list[EigenItem]


class BranchParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["integration_constant", "arbitrary_function"]
    domain: str | None = None
    arity: int | None = None


class SolutionBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignments: list[Any] = Field(default_factory=list)
    condition: Any | None = None
    parameters: list[BranchParameter] = Field(default_factory=list)


class SolutionSetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branches: list[SolutionBranch]
    completeness: Literal["complete", "partial", "unknown"]


class FunctionParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: str


class FunctionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parameters: list[FunctionParameter]
    body: Any
    free_symbols: list[str]


class EngineObjectPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["wxf"]
    format_version: str
    content_hash: str
    unmapped_heads: list[str]
    engine_version: str | None = None
    symbol_map: dict[str, str] = Field(default_factory=dict)


class RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    session_id: str | None = None
    kind: str
    type: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any]
    payload_hash: str
    record_hash: str
    validity: list[Any] = Field(default_factory=list)
    relation: str | None = None
    series_semantics: str | None = None
    acceptance_status: Literal["accepted", "rejected", "needs_review"] | None = None
    acceptance_basis: Literal["input_definition", "declared_assumption", "verification_passed"] | None = None
    manifest_id: str | None = None


def parse_ast(value: Any, *, depth: int = 1) -> dict[str, Any]:
    if depth > 64:
        raise IRError("expression nesting exceeds parser limit")
    if not isinstance(value, dict):
        raise IRError("unsupported expression")
    kinds = [key for key in NODE_KEYS if key in value]
    if len(kinds) != 1:
        raise IRError("unsupported expression")
    kind = kinds[0]
    if kind == "int":
        _integer_string(value["int"])
        _only(value, {"int"})
        return {"int": value["int"]}
    if kind == "rational":
        pair = value["rational"]
        if not isinstance(pair, list) or len(pair) != 2:
            raise IRError("invalid rational")
        _integer_string(pair[0])
        _integer_string(pair[1], allow_zero=False)
        _only(value, {"rational"})
        return {"rational": [pair[0], pair[1]]}
    if kind == "approx":
        return {"approx": _approx(value["approx"])}
    if kind == "const":
        if value["const"] not in CONSTANTS:
            raise IRError("unknown constant")
        _only(value, {"const"})
        return {"const": value["const"]}
    if kind == "domain":
        if value["domain"] not in DOMAINS:
            raise IRError("unknown domain")
        _only(value, {"domain"})
        return {"domain": value["domain"]}
    if kind in {"sym", "param", "branch_param", "input"}:
        if not isinstance(value[kind], str) or not value[kind]:
            raise IRError(f"invalid {kind}")
        _only(value, {kind})
        return {kind: value[kind]}
    if kind == "call":
        if value["call"] not in CALLS:
            raise IRError(f"whitelist rejected call: {value['call']}")
        args = value.get("args")
        if not isinstance(args, list):
            raise IRError("call requires args")
        _only(value, {"call", "args"})
        return {"call": value["call"], "args": [parse_ast(arg, depth=depth + 1) for arg in args]}
    if kind == "apply":
        body = value["apply"]
        if not isinstance(body, dict) or "func" not in body or not isinstance(body.get("args"), list):
            raise IRError("invalid apply")
        _only(value, {"apply"})
        return {
            "apply": {
                "func": parse_ast(body["func"], depth=depth + 1),
                "args": [parse_ast(arg, depth=depth + 1) for arg in body["args"]],
            }
        }
    if kind == "derivative_at":
        body = value["derivative_at"]
        if not isinstance(body, dict) or not isinstance(body.get("orders"), list):
            raise IRError("invalid derivative_at")
        if not body["orders"] or any(not isinstance(order, int) or order < 0 for order in body["orders"]):
            raise IRError("invalid derivative orders")
        _only(value, {"derivative_at"})
        return {
            "derivative_at": {
                "func": parse_ast(body["func"], depth=depth + 1),
                "orders": list(body["orders"]),
                "args": [parse_ast(arg, depth=depth + 1) for arg in body.get("args", [])],
            }
        }
    if kind in {"vector", "row_vector"}:
        entries = value[kind]
        if not isinstance(entries, list) or not entries:
            raise IRError(f"empty {kind}")
        optional = {"space_id", "basis"}
        _only(value, {kind} | optional)
        node = {kind: [parse_ast(item, depth=depth + 1) for item in entries]}
        for field in ("space_id", "basis"):
            if field in value:
                if value[field] is not None and not isinstance(value[field], str):
                    raise IRError(f"invalid {field}")
                node[field] = value[field]
        return node
    if kind == "matrix":
        rows = value["matrix"]
        if not isinstance(rows, list) or not rows or not all(isinstance(row, list) and row for row in rows):
            raise IRError("empty matrix")
        width = len(rows[0])
        if any(len(row) != width for row in rows):
            raise IRError("ragged matrix")
        optional = {"domain_space_id", "domain_basis", "codomain_space_id", "codomain_basis", "space_id", "basis"}
        _only(value, {"matrix"} | optional)
        node = {"matrix": [[parse_ast(item, depth=depth + 1) for item in row] for row in rows]}
        for field in optional:
            if field in value:
                node[field] = value[field]
        return node
    branches = value["piecewise"]
    if not isinstance(branches, dict) or not isinstance(branches.get("branches"), list):
        raise IRError("invalid piecewise")
    _only(value, {"piecewise"})
    return {
        "piecewise": {
            "branches": [
                {
                    "expr": parse_ast(branch["expr"], depth=depth + 1),
                    "condition": parse_ast(branch["condition"], depth=depth + 1),
                }
                for branch in branches["branches"]
            ],
            "default": parse_ast(branches["default"], depth=depth + 1) if "default" in branches else {"const": "false"},
        }
    }


def _approx(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("value"), str):
        raise IRError("invalid approx")
    node: dict[str, Any] = {"value": value["value"]}
    if "precision" in value:
        precision = value["precision"]
        if precision != "machine" and not isinstance(precision, (int, str)):
            raise IRError("invalid precision")
        node["precision"] = precision
    if "accuracy" in value:
        if not isinstance(value["accuracy"], str):
            raise IRError("invalid accuracy")
        node["accuracy"] = value["accuracy"]
    return node


def _integer_string(value: Any, *, allow_zero: bool = True) -> None:
    if not isinstance(value, str) or not value or value in {"-", "+"}:
        raise IRError("invalid integer")
    digits = value[1:] if value[0] in "+-" else value
    if not digits.isdigit():
        raise IRError("invalid integer")
    if not allow_zero and int(value) == 0:
        raise IRError("zero denominator")


def _only(value: dict[str, Any], allowed: set[str]) -> None:
    extra = set(value) - allowed
    if extra:
        raise IRError(f"unexpected fields: {sorted(extra)}")


__all__ = [
    "CANONICALIZATION_VERSION",
    "DEFAULTS_VERSION",
    "IRError",
    "TaskRequest",
    "TaskResult",
    "parse_ast",
]
