"""Database-independent preparation of one frozen mathematical execution."""

from __future__ import annotations

import base64
import hashlib
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from minerva.compute.acceptance import assess_output
from minerva.compute.budgets import BudgetError, resolve_limits
from minerva.compute.canonical import manifest_hash
from minerva.compute.models import (
    CheckRecord, CheckSubject, Claim, ContractVersions, EngineEnvironment, ErrorInfo,
    ExecutionInput, ExecutionManifest, ExecutionOutcome, OutputRecord, PreparationResult,
)
from minerva.compute.numeric_policy import UnsupportedConfiguration, choose_numeric_policy
from minerva.ir.canonical import jcs_dumps, payload_hash_bytes, payload_hash_json, record_hash, sha256_text
from minerva.ir.models import IRError, TaskRequest
from minerva.ir.parser import UnknownHead, parse_transport
from minerva.ir.unparser import Compiler, export_wxf
from minerva.ir.wxf_reader import WXFError
from minerva.ir.validator import validate_task
from minerva.registry import Registry, RegistryError
from minerva.runtime.reuse_pool import PoolFault
from minerva.worker.conditions import (
    analytic_taylor_supported, build_condition_obligations, check_implied,
    check_satisfiable, series_share_local_neighborhood,
)
from minerva.worker.programs import build_program


def _and(items: list) -> dict:
    if not items:
        return {"const": "true"}
    if len(items) == 1:
        return items[0]
    return {"call": "and", "args": items}


def _materialize(value, records: dict, reconstruction: dict):
    if isinstance(value, dict) and set(value) == {"input"}:
        name = value["input"]
        if name in records:
            record = records[name]
            payload = _materialize(record["payload"], records, reconstruction)
            if record["kind"] == "series":
                payload = {"kind": "series", "payload": payload, "validity": record["validity"]}
            dependencies = record["reconstruction"]
            if dependencies:
                return {"_value": payload, "_reconstruction": dependencies}
            return payload
        if name in reconstruction:
            symbol = reconstruction[name]["defines_symbol"]
            if symbol is None:
                raise IRError("reconstruction binding missing")
            return {"sym": symbol}
        raise IRError(f"unresolved input: {name}")
    if isinstance(value, dict):
        return {key: _materialize(item, records, reconstruction) for key, item in value.items()}
    if isinstance(value, list):
        return [_materialize(item, records, reconstruction) for item in value]
    return value


def _validity(obligations: dict, assumptions: list, policy: str) -> dict:
    if policy == "narrow_scope":
        status = check_satisfiable(obligations["joint"])
        return {"status": "implied" if status["status"] == "satisfiable" else
                "not_implied" if status["status"] == "inconsistent" else "unknown",
                "method": status["method"]}
    if any("formula" not in item for item in obligations["obligations"]):
        return {"status": "unknown", "method": "structural", "reason": "unsupported_fragment"}
    results = [check_implied(_and(assumptions), item["formula"]) for item in obligations["obligations"]]
    if any(item["status"] == "not_implied" for item in results):
        return {"status": "not_implied", "method": "structural"}
    if any(item["status"] == "unknown" for item in results):
        return {"status": "unknown", "method": "structural", "reason": "needs_cas"}
    return {"status": "implied", "method": "structural"}


def _source_digest(name: str) -> str:
    return hashlib.sha256((Path(__file__).resolve().parents[1] / "ir" / name).read_bytes()).hexdigest()


@dataclass(frozen=True)
class ExecutionContext:
    request_id: str
    attempt_id: str | None = None
    cancellation: threading.Event | None = None


class StandaloneWorker:
    def __init__(self, registry: Registry, *, environment: EngineEnvironment, pool: Any = None) -> None:
        self.registry = registry
        self.environment = environment
        self.pool = pool

    def prepare(self, frozen: ExecutionInput, *, _scope: str | None = None) -> PreparationResult:
        try:
            operator = self.registry.get(frozen.operator.id, frozen.operator.version)
            numeric = choose_numeric_policy(operator, frozen.evaluation.model_dump())
            limits = resolve_limits(frozen.limits.model_dump(exclude_none=True))
            assumptions = list(frozen.context.shared_assumptions) + list(frozen.context.local_assumptions)
            reconstruction = {name: item.model_dump(mode="json") for name, item in frozen.reconstruction.items()}
            records = {}
            for slot, item in frozen.inputs.items():
                refs = []
                for ref in item.reconstruction:
                    dependency = next((part for part in reconstruction.values() if part["object_id"] == ref.object_id), None)
                    if dependency is None:
                        raise IRError("missing reconstruction dependency")
                    refs.append(dependency)
                records[slot] = {**item.model_dump(mode="json"), "record_id": item.object_id,
                                 "acceptance_basis": item.origin, "reconstruction": refs}
            raw = {
                "ir_version": "minerva.task/2", "operator": frozen.operator.model_dump(),
                "context": {"symbols": frozen.context.symbols, "local_assumptions": assumptions},
                "inputs": {slot: {"record_id": record["record_id"]} for slot, record in records.items()},
                "arguments": frozen.arguments, "publish": frozen.publish.model_dump(),
                "evaluation": frozen.evaluation.model_dump(), "policies": frozen.policies.model_dump(),
                "limits": limits.model_dump(),
            }
            validate_task(TaskRequest.model_validate(raw), operator, symbols=frozen.context.symbols,
                          input_records=records)
            for left, right in zip(records.values(), list(records.values())[1:]):
                if left["kind"] == right["kind"] == "series" and not series_share_local_neighborhood(left, right):
                    raise IRError("series inputs do not share a local neighborhood")
            arguments = _materialize(frozen.arguments, records, reconstruction)
            obligations = build_condition_obligations(operator.id, records, arguments, _and(assumptions))
            consistency = check_satisfiable(obligations["joint"] if frozen.policies.input_validity == "narrow_scope" else _and(assumptions))
            validity = _validity(obligations, assumptions, frozen.policies.input_validity)
            if consistency["status"] == "inconsistent" or validity["status"] == "not_implied":
                outcome = ExecutionOutcome(
                    schema_version="minerva.outcome/1", request_id=frozen.correlation.request_id,
                    attempt_id=None, manifest_hash=None, phase="preparation",
                    execution_status="precondition_blocked", solver_outcome="unevaluated",
                    error=None, outputs={}, checks=[], support=None, environment=None,
                    effective_numeric_config={}, timings_ms={},
                )
                return PreparationResult(schema_version="minerva.preparation/1",
                                         status="precondition_blocked", outcome=outcome)
            if operator.id == "calculus.series":
                arguments["_analytic_taylor"] = analytic_taylor_supported(arguments["expression"], arguments["variable"], arguments["point"])
            scope = _scope or ("Minerva`Task" + uuid.uuid4().hex + "`")
            compiler = Compiler(scope=scope)
            for symbol_id in frozen.context.symbols:
                compiler.symbol(symbol_id)
            program = build_program(
                compiler=compiler, operator_id=operator.id, arguments=arguments,
                consistency=consistency["status"] if consistency["status"] != "unknown" else
                    {"formula": obligations["joint"], "symbols": list(frozen.context.symbols)},
                validity=validity["status"] if validity["status"] != "unknown" else
                    {"assumptions": _and(assumptions), "obligation": obligations["obligations"][0]["formula"]
                     if obligations["obligations"] else {"const": "true"}, "symbols": list(frozen.context.symbols)},
                assumptions=_and(assumptions) if frozen.policies.input_validity != "narrow_scope" else obligations["joint"],
                query_seconds=limits.condition_query_ms / 1000,
                condition_total_seconds=limits.condition_total_ms / 1000,
                symbols=frozen.context.symbols,
                symbol_domains={name: meta.get("domain", "reals") for name, meta in frozen.context.symbols.items()},
                wall_seconds=limits.wall_time_ms / 1000,
            )
            payload = base64.b64encode(export_wxf(program)).decode("ascii")
            contracts = ContractVersions(
                runtime="minerva.runtime/3", operator_id=operator.id,
                operator_version=operator.version,
                operator_digest=sha256_text(jcs_dumps(operator.model_dump(mode="json"))),
                compiler="minerva.compiler/3", compiler_digest=_source_digest("unparser.py"),
                parser="minerva.parser/3", parser_digest=_source_digest("parser.py"),
                verification_method=operator.verification.method,
                verification_version=operator.verification.method_version,
                verification_digest=sha256_text(jcs_dumps(operator.verification.model_dump(mode="json"))),
                acceptance="minerva.acceptance/1", canonicalization="minerva.jcs/1", defaults="minerva.defaults/3",
            )
            material = {
                "schema_version": "minerva.manifest/1", "manifest_hash": "0" * 64,
                "execution_input": frozen, "effective_limits": limits,
                "numeric_policy": numeric, "contracts": contracts, "environment": self.environment,
                "scope": scope,
                "symbol_map": {f"{bucket}:{key}": name for (bucket, key), name in compiler.forward.items()},
                "generated_parameter_rules": {"head": f"{scope}G`g"},
                "obligations": {"obligations": obligations, "consistency": consistency, "validity": validity},
                "program_wxf_base64": payload,
            }
            material["manifest_hash"] = manifest_hash({key: value.model_dump(mode="json") if hasattr(value, "model_dump") else value
                                                       for key, value in material.items()})
            manifest = ExecutionManifest.model_validate(material)
            return PreparationResult(schema_version="minerva.preparation/1", status="ready", manifest=manifest)
        except (RegistryError, IRError, BudgetError, UnsupportedConfiguration, ValueError) as exc:
            code = "unsupported_configuration" if isinstance(exc, UnsupportedConfiguration) else "validation_failed"
            reason = "insufficient_parameters" if "insufficient_parameters" in str(exc) else None
            return PreparationResult(
                schema_version="minerva.preparation/1", status="rejected",
                error=ErrorInfo(
                    code=code, stage="preparation", reason_code=reason,
                    field=getattr(exc, "field", None), message=str(exc)[:500],
                ),
            )

    def execute(self, manifest: ExecutionManifest, context: ExecutionContext | None = None, *,
                lease: tuple[Any, float] | None = None) -> ExecutionOutcome:
        context = context or ExecutionContext(request_id=manifest.execution_input.correlation.request_id)
        attempt_id = context.attempt_id or str(uuid.uuid4())

        def failed(code: str, message: str) -> ExecutionOutcome:
            release = None if lease is None or self.pool is None else getattr(self.pool, "release_unused", None)
            if release is not None:
                release(lease[0])
            if code in {"manifest_invalid", "replay_incompatible", "pool_unavailable", "queue_full", "queue_timeout"}:
                status = "not_executed"
            elif code == "execution_timeout":
                status = "timed_out"
            elif code == "output_limit_exceeded":
                status = "resource_exceeded"
            elif code == "cancelled":
                status = "cancelled"
            else:
                status = "engine_failed"
            stage = ("replay" if code in {"manifest_invalid", "replay_incompatible"} else
                     "queue" if code in {"queue_full", "queue_timeout", "pool_unavailable"} else "execution")
            return ExecutionOutcome(
                schema_version="minerva.outcome/1", request_id=context.request_id,
                attempt_id=attempt_id, manifest_hash=manifest.manifest_hash,
                phase="execution", execution_status=status,
                solver_outcome=None,
                error=ErrorInfo(code=code, stage=stage, message=message[:500]),
                outputs={}, checks=[], support=None, environment=None,
                effective_numeric_config={}, timings_ms={},
            )

        if manifest_hash(manifest) != manifest.manifest_hash:
            return failed("manifest_invalid", "manifest hash mismatch")
        if manifest.environment != self.environment:
            return failed("replay_incompatible", "engine environment mismatch")
        regenerated = self.prepare(manifest.execution_input, _scope=manifest.scope)
        if regenerated.status != "ready":
            return failed("replay_incompatible", "current preparation contract rejects saved input")
        reference = regenerated.manifest
        if manifest.contracts != reference.contracts:
            return failed("replay_incompatible", "compiler, parser, operator, or verification contract mismatch")
        if any(getattr(manifest, field) != getattr(reference, field) for field in (
            "effective_limits", "numeric_policy", "symbol_map", "generated_parameter_rules",
            "obligations", "program_wxf_base64",
        )):
            return failed("manifest_invalid", "saved program or mapping differs from its mathematical input")
        if self.pool is None:
            return failed("pool_unavailable", "no kernel pool configured")
        compiler = Compiler(scope=manifest.scope)
        for key, value in manifest.symbol_map.items():
            bucket, symbol_id = key.split(":", 1)
            compiler.forward[(bucket, symbol_id)] = value
            compiler.inverse[value] = {"bucket": bucket, "id": symbol_id}

        def validate(raw: bytes) -> dict:
            if not isinstance(raw, bytes) or len(raw) > manifest.effective_limits.output_bytes:
                raise ValueError("kernel WXF exceeds output limit")
            parsed = parse_transport(raw, compiler)
            if parsed.get("execution") not in {"succeeded", "precondition_blocked"}:
                raise ValueError("invalid kernel execution envelope")
            if not isinstance(parsed.get("ports"), dict) or not isinstance(parsed.get("checks"), list):
                raise ValueError("incomplete kernel envelope")
            return parsed

        try:
            evaluate_options = {
                "wall_time_ms": manifest.effective_limits.wall_time_ms,
                "max_output_bytes": manifest.effective_limits.output_bytes,
                "scope": manifest.scope, "validator": validate, "cancellation": context.cancellation,
                "diagnostic": {
                    "request_id": context.request_id,
                    "attempt_id": attempt_id,
                    "manifest_hash": manifest.manifest_hash,
                },
            }
            if lease is not None:
                evaluate_options["lease"] = lease
            captured = self.pool.evaluate(
                base64.b64decode(manifest.program_wxf_base64, validate=True),
                **evaluate_options,
            )
            parsed = captured["parsed"]
            actual_environment = EngineEnvironment.model_validate(captured["environment"])
            if actual_environment != manifest.environment:
                return failed("replay_incompatible", "actual engine environment mismatch")
            timings = captured.get("timings_ms", {})
            input_records = list(manifest.execution_input.inputs.values())
            assumptions = (manifest.execution_input.context.shared_assumptions +
                           manifest.execution_input.context.local_assumptions)
            budget_checks = []
            budget_reason = parsed.get("conditions", {}).get("budget_reason")
            if budget_reason == "condition_total_exhausted":
                budget_checks.append(CheckRecord(
                    check_id=str(uuid.uuid4()), method="condition_budget", method_version="1",
                    proposition={"obligation": "conditions"}, assumptions=assumptions,
                    status="unknown", evidence_kind="symbolic", scope="conditions",
                    numeric_config={},
                    subjects=[CheckSubject(object_id=item.object_id, record_hash=item.record_hash,
                                           role="premise") for item in input_records],
                    diagnostics=[budget_reason],
                ))
            if parsed["execution"] == "precondition_blocked":
                return ExecutionOutcome(
                    schema_version="minerva.outcome/1", request_id=context.request_id,
                    attempt_id=attempt_id, manifest_hash=manifest.manifest_hash,
                    phase="execution", execution_status="precondition_blocked",
                    solver_outcome="unevaluated", error=None, outputs={}, checks=budget_checks,
                    support=None, environment=actual_environment,
                    effective_numeric_config={}, timings_ms=timings,
                )
            solver = parsed.get("solver") or "computed"
            outputs: dict[str, OutputRecord] = {}
            checks: list[CheckRecord] = budget_checks
            upstream = [record.evidence for record in input_records if record.evidence is not None]
            support = None
            for port_name, port in parsed["ports"].items():
                if port_name not in manifest.execution_input.publish.ports:
                    continue
                kind = port["kind"]
                payload = port["payload"]
                raw_wxf = port.get("payload_wxf") if kind == "engine_object" else None
                digest = payload_hash_bytes(raw_wxf) if raw_wxf is not None else payload_hash_json(payload)
                validity = assumptions + list(port.get("generated_conditions") or [])
                refs = [{"object_id": item.object_id, "record_hash": item.record_hash} for item in input_records]
                result_mapping = {**manifest.symbol_map, **compiler.dynamic_map}
                content_hash = record_hash(
                    payload_hash=digest, kind=kind, type_spec={}, validity=validity,
                    relation=port.get("relation"), series_semantics=port.get("series_semantics"),
                    symbol_map=result_mapping, reconstruction_dependencies=refs,
                )
                object_id = str(uuid.uuid4())
                check_ids = []
                check_status = "not_run"
                evidence_kind = "unspecified"
                for original in parsed["checks"]:
                    check_id = str(uuid.uuid4())
                    check_ids.append(check_id)
                    check_status = original.get("status", "unknown")
                    evidence_kind = original.get("evidence_kind", "unspecified")
                    subjects = [CheckSubject(object_id=object_id, record_hash=content_hash, role="result")]
                    subjects.extend(CheckSubject(object_id=item.object_id, record_hash=item.record_hash,
                                                 role="premise") for item in input_records)
                    diagnostics = list(original.get("diagnostics") or [])
                    reason = original.get("reason")
                    if isinstance(reason, str) and reason and reason not in diagnostics:
                        diagnostics.append(reason)
                    checks.append(CheckRecord(
                        check_id=check_id, method=original.get("method", "operator_check"),
                        method_version=original.get("method_version", "1"),
                        proposition={"port": port_name}, assumptions=assumptions,
                        status=check_status, evidence_kind=evidence_kind,
                        scope=original.get("scope", port_name),
                        numeric_config=original.get("numeric_config") or {},
                        subjects=subjects, diagnostics=diagnostics,
                    ))
                acceptance, inherited = assess_output(
                    check_status=check_status, evidence_kind=evidence_kind,
                    generated_status=parsed.get("conditions", {}).get("generated") or "unknown",
                    solver_outcome=solver, check_ids=check_ids, upstream=upstream,
                    local_claim=Claim(
                        claim_id=str(uuid.uuid4()),
                        proposition={"port": port_name, "relation": port.get("relation")},
                        assumptions=assumptions, evidence_kind=evidence_kind,
                        scope="operator_relation",
                        depends_on=[claim.claim_id for evidence in upstream for claim in evidence.claims],
                        independent_check_refs=check_ids,
                    ),
                )
                support = inherited or support
                outputs[port_name] = OutputRecord(
                    object_id=object_id, kind=kind, type={}, payload=payload,
                    raw_wxf_base64=base64.b64encode(raw_wxf).decode("ascii") if raw_wxf is not None else None,
                    payload_hash=digest, record_hash=content_hash, validity=validity,
                    relation=port.get("relation"), series_semantics=port.get("series_semantics"),
                    symbol_map=result_mapping, reconstruction=refs,
                    provenance={"input_object_ids": [item.object_id for item in input_records]},
                    acceptance=acceptance,
                )
            return ExecutionOutcome(
                schema_version="minerva.outcome/1", request_id=context.request_id,
                attempt_id=attempt_id, manifest_hash=manifest.manifest_hash,
                phase="execution", execution_status="succeeded", solver_outcome=solver,
                error=None, outputs=outputs, checks=checks, support=support,
                environment=actual_environment,
                effective_numeric_config=manifest.numeric_policy.model_dump(mode="json"),
                timings_ms=timings,
            )
        except PoolFault as exc:
            return failed(exc.code, str(exc))
        except (ValueError, KeyError, TypeError, WXFError, UnknownHead) as exc:
            return failed("protocol_error", str(exc))
        except Exception as exc:
            return failed("kernel_failed", str(exc))
