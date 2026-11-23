from dataclasses import dataclass, field
from typing import Any

from minerva.registry import Registry

BANNED = {
    "Run",
    "RunProcess",
    "Import",
    "Export",
    "Get",
    "Needs",
    "ToExpression",
    "SetDirectory",
    "FileNames",
    "URLFetch",
    "PacletInstall",
    "Put",
    "Read",
    "Write",
    "Install",
    "Uninstall",
    "StartProcess",
    "SystemOpen",
}

WHITELIST = {
    "Plus",
    "Times",
    "Power",
    "Subtract",
    "Divide",
    "Sin",
    "Cos",
    "Tan",
    "Exp",
    "Log",
    "Sqrt",
    "Abs",
    "DiracDelta",
    "HeavisideTheta",
    "Gamma",
    "BesselJ",
    "Equal",
    "Unequal",
    "Greater",
    "Less",
    "GreaterEqual",
    "LessEqual",
    "Element",
    "And",
    "Or",
    "Not",
    "List",
    "Rule",
    "Rational",
    "Complex",
    "Pi",
    "E",
    "I",
    "Infinity",
    "DirectedInfinity",
    "Reals",
    "Complexes",
    "Integers",
    "D",
    "Derivative",
    "Function",
    "Slot",
    "Subscript",
    "Surd",
    "Factorial",
    "UnitStep",
    "Sign",
    "Re",
    "Im",
    "Conjugate",
    "Sinh",
    "Cosh",
    "Tanh",
    "ArcTan",
    "ArcSin",
    "ArcCos",
    "Sech",
    "Csch",
    "Coth",
    "Sec",
    "Csc",
    "Cot",
}

BUDGET_PARAMETERS = {"working_precision"}
MAX_PRECISION = 64
MAX_MATRIX_ORDER = 64
MAX_DEPTH = 32


class IRError(Exception):
    pass


@dataclass
class Task:
    operator: str
    inputs: dict[str, Any]
    parameters: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    save_as: str | None = None
    define_function: dict[str, Any] | None = None

    def wolfram_form(self, name: str) -> str:
        return emit(self.inputs[name])

    def references(self) -> dict[str, str]:
        found: dict[str, str] = {}

        def walk(key: str, value: Any) -> None:
            if isinstance(value, dict) and set(value) == {"ref"}:
                found[key] = value["ref"]
            elif isinstance(value, dict) and "args" in value:
                for index, arg in enumerate(value["args"]):
                    walk(f"{key}[{index}]", arg)
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    walk(f"{key}[{index}]", item)

        for key, value in self.inputs.items():
            walk(key, value)
        return found


def parse_task(payload: dict[str, Any], registry: Registry) -> Task:
    operator_name = payload.get("operator")
    try:
        operator = registry.get(str(operator_name))
    except Exception as exc:
        raise IRError(f"unknown operator: {operator_name}") from exc
    inputs = payload.get("inputs") or {}
    parameters = payload.get("parameters") or {}
    allowed = {parameter.name for parameter in operator.parameters} | BUDGET_PARAMETERS
    unknown = set(parameters) - allowed
    if unknown:
        raise IRError(f"parameters not allowed for {operator.name}: {sorted(unknown)}")
    if parameters.get("working_precision", 0) > MAX_PRECISION:
        raise IRError("working_precision exceeds 64")
    for value in inputs.values():
        _check_value(value, depth=1)
    if payload.get("define_function"):
        _check_value(payload["define_function"].get("body"), depth=1)
    missing = [
        parameter.name
        for parameter in operator.parameters
        if parameter.required and parameter.name not in inputs and parameter.name not in parameters
    ]
    if missing:
        raise IRError("insufficient_parameters")
    return Task(
        operator=operator.name,
        inputs=inputs,
        parameters=parameters,
        session_id=payload.get("session_id"),
        save_as=payload.get("save_as"),
        define_function=payload.get("define_function"),
    )


def emit(value: Any) -> str:
    if isinstance(value, dict) and set(value) == {"ref"}:
        raise IRError(f"unresolved reference: {value['ref']}")
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    if isinstance(value, str):
        _check_symbol(value)
        return value
    if isinstance(value, dict) and "head" in value:
        _check_head(value["head"])
        args = ", ".join(emit(arg) for arg in value.get("args", []))
        return f"{value['head']}[{args}]"
    if isinstance(value, list):
        return "{" + ", ".join(emit(item) for item in value) + "}"
    raise IRError("unsupported expression")


def _check_value(value: Any, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise IRError("expression_depth exceeds 32")
    if isinstance(value, dict) and set(value) == {"ref"}:
        if not isinstance(value["ref"], str) or not value["ref"]:
            raise IRError("invalid reference")
        return
    if isinstance(value, dict) and "head" in value:
        _check_head(value["head"])
        for arg in value.get("args", []):
            _check_value(arg, depth + 1)
        return
    if isinstance(value, list):
        _check_matrix(value)
        for item in value:
            _check_value(item, depth + 1)
        return
    if isinstance(value, str):
        _check_symbol(value)
        return
    if isinstance(value, (int, float)):
        return
    raise IRError("unsupported expression")


def _allowed_name(name: str) -> bool:
    return name.isidentifier() and name not in BANNED


def _check_head(head: str) -> None:
    if head in WHITELIST or _allowed_name(head):
        return
    raise IRError(f"whitelist rejected head: {head}")


def _check_symbol(symbol: str) -> None:
    if symbol in WHITELIST or _allowed_name(symbol):
        return
    raise IRError(f"whitelist rejected symbol: {symbol}")


def _check_matrix(value: list[Any]) -> None:
    if not value or not all(isinstance(row, list) for row in value):
        return
    order = max(len(value), max(len(row) for row in value))
    if order > MAX_MATRIX_ORDER:
        raise IRError("matrix_order exceeds 64")
