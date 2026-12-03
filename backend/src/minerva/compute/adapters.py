"""Separate public mathematical definitions from trusted Harness snapshots."""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from pydantic import ValidationError

from minerva.compute.canonical import compute_request_hash
from minerva.compute.models import (
    ComputeRequest,
    Correlation,
    ExecutionContextData,
    ExecutionInput,
    FrozenInput,
    InputDefinition,
)
from minerva.compute.numeric_policy import UnsupportedConfiguration
from minerva.ir.canonical import CanonicalError, jcs_dumps, payload_hash_json, record_hash, request_hash
from minerva.ir.models import IRError, SeriesPayload, TaskRequest, parse_ast
from minerva.ir.validator import walk_ast


class InputAdaptationError(ValueError):
    pass


MAX_DEFINITIONS = 256
MAX_RECONSTRUCTION_DEPTH = 32


def _check_math_definition(definition: InputDefinition, symbols: dict[str, Any], dependencies: set[str]) -> None:
    if definition.kind == "engine_object":
        raise InputAdaptationError("public engine_object cannot be reconstructed")
    try:
        if definition.kind == "expression":
            if definition.series_semantics is not None:
                raise InputAdaptationError("series semantics require a validated series definition")
            walk_ast(parse_ast(definition.payload), symbols=symbols, inputs=dependencies,
                     params=set(), branch_params=set(), depth=1)
        elif definition.kind == "series":
            if definition.series_semantics != "formal_power_series":
                raise InputAdaptationError("analytic or asymptotic guarantee cannot be self-declared")
            series = SeriesPayload.model_validate(definition.payload)
            if series.series_semantics != definition.series_semantics:
                raise InputAdaptationError("series semantics mismatch")
            if series.variable not in symbols or isinstance(series.order, bool) or series.order < 0 or series.remainder_order <= series.order:
                raise InputAdaptationError("invalid formal series order or variable")
            for node in [series.point, *(term.power for term in series.terms),
                         *(term.coefficient for term in series.terms)]:
                walk_ast(parse_ast(node), symbols=symbols, inputs=dependencies,
                         params=set(), branch_params=set(), depth=1)
        else:
            raise InputAdaptationError(f"unsupported public input kind: {definition.kind}")
        for condition in definition.validity:
            walk_ast(parse_ast(condition), symbols=symbols, inputs=dependencies,
                     params=set(), branch_params=set(), depth=1)
    except (IRError, ValidationError, TypeError, KeyError) as exc:
        raise InputAdaptationError(f"invalid public input definition: {exc}") from exc


def adapt_public_request(raw: dict[str, Any], *, request_id: str | None = None) -> ExecutionInput:
    try:
        if len(jcs_dumps(raw).encode("utf-8")) > 1_048_576:
            raise InputAdaptationError("public request exceeds byte limit")
    except CanonicalError as exc:
        raise InputAdaptationError(f"invalid JSON request: {exc}") from exc
    if isinstance(raw.get("limits"), dict) and "memory_mb" in raw["limits"]:
        raise UnsupportedConfiguration("memory_mb is not supported", field="memory_mb")
    try:
        request = ComputeRequest.model_validate(raw)
    except ValidationError as exc:
        raise InputAdaptationError("invalid public compute request") from exc
    if len(request.definitions) + len(request.inputs) > MAX_DEFINITIONS:
        raise InputAdaptationError("reconstruction closure exceeds object limit")
    digest = compute_request_hash(request)
    definitions = request.definitions
    constructed: dict[tuple[str, str], FrozenInput] = {}
    visiting: set[tuple[str, str]] = set()
    bindings: dict[str, str] = {}

    def freeze(kind: str, key: str, definition: InputDefinition, *, depth: int) -> FrozenInput:
        identity_key = (kind, key)
        if kind == "input" and definition.defines_symbol is not None:
            raise InputAdaptationError("top-level input cannot have defines_symbol")
        if kind == "definition":
            symbol = definition.defines_symbol
            if symbol is None:
                raise InputAdaptationError("reconstruction definition requires defines_symbol")
            if symbol not in request.symbols or not symbol.startswith("sym_"):
                raise InputAdaptationError("defines_symbol must name a declared sym_ symbol")
            if symbol in bindings and bindings[symbol] != key:
                raise InputAdaptationError("duplicate reconstruction symbol binding")
            bindings[symbol] = key
        if depth > MAX_RECONSTRUCTION_DEPTH:
            raise InputAdaptationError("reconstruction closure exceeds depth limit")
        if identity_key in visiting:
            raise InputAdaptationError("reconstruction cycle")
        if identity_key in constructed:
            return constructed[identity_key]
        visiting.add(identity_key)
        dependencies = []
        for name in definition.reconstruction:
            if name not in definitions:
                raise InputAdaptationError(f"missing reconstruction dependency: {name}")
            dependencies.append(freeze("definition", name, definitions[name], depth=depth + 1))
        _check_math_definition(definition, request.symbols, set(definition.reconstruction))
        payload_hash = payload_hash_json(definition.payload)
        refs = [{"object_id": item.object_id, "record_hash": item.record_hash} for item in dependencies]
        identity = "obj_" + hashlib.sha256(f"{digest}:{kind}:{key}".encode()).hexdigest()[:32]
        frozen = FrozenInput.model_validate({
            "object_id": identity,
            "record_hash": record_hash(
                payload_hash=payload_hash, kind=definition.kind,
                type_spec=definition.type, validity=definition.validity,
                relation=definition.relation, series_semantics=definition.series_semantics,
                symbol_map={}, reconstruction_dependencies=refs, defines_symbol=definition.defines_symbol,
            ),
            "payload_hash": payload_hash,
            "kind": definition.kind, "type": definition.type,
            "payload": definition.payload, "validity": definition.validity,
            "relation": definition.relation, "series_semantics": definition.series_semantics,
            "defines_symbol": definition.defines_symbol,
            "role": "premise", "origin": "input_definition", "symbol_map": {},
            "reconstruction": refs, "provenance": {}, "evidence": None,
            "raw_wxf_base64": None,
        })
        constructed[identity_key] = frozen
        visiting.remove(identity_key)
        return frozen

    try:
        inputs = {
            slot: freeze("input", slot, definition, depth=1)
            for slot, definition in request.inputs.items()
        }
        reconstruction = {name: item for (kind, name), item in constructed.items() if kind == "definition"}
        for assumption in request.assumptions:
            walk_ast(parse_ast(assumption), symbols=request.symbols, inputs=set(),
                     params=set(), branch_params=set(), depth=1)
        return ExecutionInput(
            schema_version="minerva.execution-input/1", request_hash=digest,
            source_request=request,
            correlation=Correlation(request_id=request_id or str(uuid.uuid4())),
            context=ExecutionContextData(symbols=request.symbols, shared_assumptions=[],
                                         local_assumptions=request.assumptions),
            operator=request.operator, arguments=request.arguments, publish=request.publish,
            evaluation=request.evaluation, policies=request.policies, limits=request.limits,
            inputs=inputs, reconstruction=reconstruction,
        )
    except (IRError, ValidationError) as exc:
        raise InputAdaptationError(f"invalid public compute request: {exc}") from exc


def adapt_trusted_request(
    raw: dict[str, Any], frozen_records: dict[str, dict[str, Any] | FrozenInput],
    *, reconstruction_records: dict[str, dict[str, Any] | FrozenInput] | None = None,
    request_id: str | None = None,
) -> ExecutionInput:
    """Adapt snapshots already obtained by a trusted Harness caller.

    This function does not authenticate a caller or fetch records; the Harness
    must enforce read permissions before passing snapshots here.
    """
    if isinstance(raw.get("limits"), dict) and "memory_mb" in raw["limits"]:
        raise UnsupportedConfiguration("memory_mb is not supported", field="memory_mb")
    try:
        request = TaskRequest.model_validate(raw)
        if set(request.inputs) != set(frozen_records):
            raise InputAdaptationError("input slots do not match trusted snapshots")
        inputs: dict[str, FrozenInput] = {}
        for slot, ref in request.inputs.items():
            frozen = FrozenInput.model_validate(frozen_records[slot])
            if frozen.object_id != ref.record_id:
                raise InputAdaptationError("record identity mismatch")
            if frozen.role != "premise":
                raise InputAdaptationError("input read role must be premise")
            if frozen.origin != "verified_record":
                raise InputAdaptationError("trusted input must originate from a verified record")
            if frozen.defines_symbol is not None:
                raise InputAdaptationError("top-level input cannot have defines_symbol")
            if frozen.evidence is not None and frozen.evidence.acceptance_status == "accepted":
                if not frozen.evidence.claims or not frozen.evidence.check_refs:
                    raise InputAdaptationError("accepted evidence lacks claims or checks")
            inputs[slot] = frozen
        available: dict[str, FrozenInput] = {item.object_id: item for item in inputs.values()}
        for name, value in (reconstruction_records or {}).items():
            item = FrozenInput.model_validate(value)
            if name != item.object_id or name in available:
                raise InputAdaptationError("reconstruction identity mismatch")
            available[name] = item
        if len(available) > MAX_DEFINITIONS:
            raise InputAdaptationError("reconstruction closure exceeds object limit")
        visiting: set[str] = set()
        visited: set[str] = set()
        reconstruction: dict[str, FrozenInput] = {}
        bindings: dict[str, str] = {}

        def verify_closure(item: FrozenInput, depth: int) -> None:
            if depth > MAX_RECONSTRUCTION_DEPTH:
                raise InputAdaptationError("reconstruction closure exceeds depth limit")
            if item.object_id in visiting:
                raise InputAdaptationError("reconstruction cycle")
            if item.object_id in visited:
                return
            visiting.add(item.object_id)
            for ref in item.reconstruction:
                child = available.get(ref.object_id)
                if child is None:
                    raise InputAdaptationError(f"missing reconstruction record: {ref.object_id}")
                if child.record_hash != ref.record_hash:
                    raise InputAdaptationError("reconstruction record hash mismatch")
                if child.role != "premise":
                    raise InputAdaptationError("reconstruction read role must be premise")
                if child.defines_symbol is None or child.defines_symbol not in request.context.symbols:
                    raise InputAdaptationError("reconstruction defines_symbol must be declared")
                previous = bindings.get(child.defines_symbol)
                if previous is not None and previous != child.object_id:
                    raise InputAdaptationError("duplicate reconstruction symbol binding")
                bindings[child.defines_symbol] = child.object_id
                verify_closure(child, depth + 1)
                if child.object_id not in {root.object_id for root in inputs.values()}:
                    reconstruction[child.object_id] = child
            visiting.remove(item.object_id)
            visited.add(item.object_id)

        for item in inputs.values():
            verify_closure(item, 1)
        return ExecutionInput(
            schema_version="minerva.execution-input/1", request_hash=request_hash(raw),
            source_request=request,
            correlation=Correlation(request_id=request_id or str(uuid.uuid4()),
                                    task_id=request.task_id, session_id=request.session_id,
                                    context_revision=request.context.revision),
            context=ExecutionContextData(symbols=request.context.symbols,
                                         shared_assumptions=[],
                                         local_assumptions=request.context.local_assumptions),
            operator={"id": request.operator.id, "version": request.operator.version},
            arguments=request.arguments, publish={"ports": request.publish.ports},
            evaluation=request.evaluation.model_dump(), policies=request.policies.model_dump(),
            limits={key: value for key, value in request.limits.model_dump().items() if key != "memory_mb"},
            inputs=inputs, reconstruction=reconstruction,
        )
    except (ValidationError, IRError, TypeError, ValueError) as exc:
        if isinstance(exc, InputAdaptationError):
            raise
        raise InputAdaptationError(f"invalid trusted input: {exc}") from exc
