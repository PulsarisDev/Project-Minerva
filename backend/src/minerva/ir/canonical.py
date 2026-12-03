import hashlib
import json
from typing import Any

CANONICALIZATION_VERSION = "minerva.jcs/1"
DEFAULTS_VERSION = "minerva.defaults/3"

STATIC_EVALUATION = {"arithmetic": "exact"}
STATIC_POLICIES = {
    "input_validity": "require_implied",
    "assumption_consistency": "require_satisfiable",
    "generated_conditions": "preserve",
}
STATIC_LIMITS = {
    "wall_time_ms": 120_000,
    "output_bytes": 1_048_576,
    "condition_total_ms": 15_000,
    "condition_query_ms": 5_000,
}


class CanonicalError(Exception):
    pass


def parse_json_document(text: str, *, max_bytes: int = 1_048_576) -> Any:
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise CanonicalError("json exceeds byte limit")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        seen: set[str] = set()
        for key, _value in items:
            if key in seen:
                raise CanonicalError(f"duplicate key: {key}")
            seen.add(key)
        return dict(items)

    def reject_float(_value: str) -> float:
        raise CanonicalError("json numbers must be integers")

    try:
        return json.loads(
            text,
            object_pairs_hook=pairs,
            parse_float=reject_float,
            parse_constant=reject_float,
        )
    except CanonicalError:
        raise
    except json.JSONDecodeError as exc:
        raise CanonicalError(str(exc)) from exc


def jcs_dumps(value: Any) -> str:
    return _emit(value)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def payload_hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload_hash_json(value: Any) -> str:
    return sha256_text(jcs_dumps(value))


def expand_request(raw: dict[str, Any]) -> dict[str, Any]:
    """Expand static defaults. Dynamic context locks and tightened limits stay out."""
    if "memory_mb" in (raw.get("limits") or {}):
        raise CanonicalError("memory_mb is unsupported")
    context = dict(raw.get("context") or {})
    revision = context.get("revision") if "revision" in context else None
    if revision is None:
        revision = None
    evaluation = {**STATIC_EVALUATION, **dict(raw.get("evaluation") or {})}
    policies = {**STATIC_POLICIES, **dict(raw.get("policies") or {})}
    limits = {**STATIC_LIMITS, **dict(raw.get("limits") or {})}
    return {
        "ir_version": raw.get("ir_version"),
        "canonicalization_version": CANONICALIZATION_VERSION,
        "defaults_version": DEFAULTS_VERSION,
        "task_id": raw.get("task_id"),
        "session_id": raw.get("session_id"),
        "context": {
            "revision": revision,
            "symbols": context.get("symbols") or {},
            "local_assumptions": context.get("local_assumptions") or [],
        },
        "inputs": raw.get("inputs") or {},
        "operator": raw.get("operator"),
        "arguments": raw.get("arguments") or {},
        "evaluation": evaluation,
        "policies": policies,
        "publish": raw.get("publish") or {"ports": []},
        "limits": limits,
    }


def request_hash(raw: dict[str, Any]) -> str:
    return sha256_text(jcs_dumps(expand_request(raw)))


def record_hash(
    *,
    payload_hash: str,
    kind: str,
    type_spec: Any,
    validity: Any,
    relation: Any,
    series_semantics: Any,
    symbol_map: Any,
    reconstruction_dependencies: list[dict[str, str]],
    defines_symbol: str | None = None,
) -> str:
    body = {
        "payload_hash": payload_hash,
        "kind": kind,
        "type": type_spec,
        "validity": validity,
        "relation": relation,
        "series_semantics": series_semantics,
        "defines_symbol": defines_symbol,
        "symbol_map": symbol_map,
        "reconstruction_dependencies": reconstruction_dependencies,
    }
    return sha256_text(jcs_dumps(body))


def _emit(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list):
        return "[" + ",".join(_emit(item) for item in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda item: str(item).encode("utf-16-be"))
        return "{" + ",".join(_string(str(key)) + ":" + _emit(value[key]) for key in keys) + "}"
    raise CanonicalError(f"unsupported canonical value: {type(value).__name__}")


def _string(value: str) -> str:
    pieces = ['"']
    for char in value:
        code = ord(char)
        if char == '"':
            pieces.append('\\"')
        elif char == "\\":
            pieces.append("\\\\")
        elif char == "\b":
            pieces.append("\\b")
        elif char == "\f":
            pieces.append("\\f")
        elif char == "\n":
            pieces.append("\\n")
        elif char == "\r":
            pieces.append("\\r")
        elif char == "\t":
            pieces.append("\\t")
        elif code < 0x20:
            pieces.append(f"\\u{code:04x}")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)
