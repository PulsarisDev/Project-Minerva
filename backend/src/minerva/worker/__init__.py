import base64
import uuid
from typing import Any, Protocol

from pydantic import ValidationError

from minerva.harness import Harness, HarnessError
from minerva.ir.canonical import (
    CANONICALIZATION_VERSION,
    DEFAULTS_VERSION,
    payload_hash_bytes,
    payload_hash_json,
    record_hash,
    request_hash,
)
from minerva.ir.display import render_ast, render_engine_summary
from minerva.ir.models import IRError, TaskRequest
from minerva.ir.parser import parse_transport
from minerva.ir.unparser import Compiler, export_wxf
from minerva.ir.validator import effective_limits, validate_task
from minerva.registry import Registry
from minerva.runtime.pool import PoolError
from minerva.worker.conditions import (
    analytic_taylor_supported,
    build_condition_obligations,
    check_implied,
    check_satisfiable,
    series_share_local_neighborhood,
)
from minerva.worker.derivative_check import VERIFICATION_BUDGET_SECONDS
from minerva.worker.programs import build_program


class Runtime(Protocol):
    def evaluate(self, wxf: bytes, wall_clock_sec: int, max_output_bytes: int) -> dict:
        ...


class Worker:
    def __init__(self, registry: Registry, harness: Harness, runtime: Runtime) -> None:
        self.registry = registry
        self.harness = harness
        self.runtime = runtime

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = payload.get("task_id") if isinstance(payload, dict) else None
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        digest = request_hash(payload) if isinstance(payload, dict) else ""
        if session_id and task_id:
            try:
                existing = self.harness.find_task(session_id, task_id)
            except HarnessError as exc:
                return _validation(str(exc))
            if existing is not None:
                if existing["request_hash"] != digest:
                    return _validation("IDEMPOTENCY_CONFLICT")
                return existing["result"]
        try:
            request = TaskRequest.model_validate(payload)
            operator = self.registry.get(request.operator.id, request.operator.version)
        except (ValidationError, Exception) as exc:
            if isinstance(exc, ValidationError):
                return _validation("schema")
            return _validation(str(exc))
        task_id = request.task_id or str(uuid.uuid4())
        try:
            symbols, assumptions, revision, records = self._context(request)
            arguments = _bind_arguments(request.arguments, records)
            validate_task(request, operator, symbols=symbols, input_records=records)
            limits = effective_limits(request)
            obligations = build_condition_obligations(operator.id, records, arguments, _and(assumptions))
            _require_series_neighborhood(records)
            consistency = check_satisfiable(obligations["joint"] if request.policies.input_validity == "narrow_scope" else _and(assumptions))
            validity = _validity(obligations, assumptions, request.policies.input_validity)
            if validity["status"] == "not_implied" or consistency["status"] == "inconsistent":
                return self._blocked(session_id, task_id, request, revision, consistency, validity, limits, digest)
            if operator.id == "calculus.series":
                arguments["_analytic_taylor"] = analytic_taylor_supported(arguments["expression"], arguments["variable"], arguments["point"])
        except IRError as exc:
            reason = "insufficient_parameters" if "insufficient_parameters" in str(exc) else "schema"
            return _validation(reason if "insufficient" in str(exc) else str(exc))
        except HarnessError as exc:
            return _validation(str(exc))
        compiler = Compiler()
        for symbol_id in symbols:
            compiler.symbol(symbol_id)
        manifest = {
            "content_hash": digest,
            "context_revision": revision,
            "request": request.model_dump(),
            "limits": {**limits, "verification_budget_ms": VERIFICATION_BUDGET_SECONDS * 1000},
            "symbols": {symbol_id: compiler.forward[("S", symbol_id)] for symbol_id in symbols},
            "assumptions": assumptions,
            "consistency": consistency,
            "validity": validity,
        }
        program = build_program(
            compiler=compiler,
            operator_id=operator.id,
            arguments=arguments,
            consistency=consistency["status"] if consistency["status"] != "unknown" else {"formula": obligations["joint"], "symbols": list(symbols)},
            validity=validity["status"] if validity["status"] != "unknown" else {
                "assumptions": _and(assumptions),
                "obligation": obligations["obligations"][0]["formula"] if obligations["obligations"] else {"const": "true"},
                "symbols": list(symbols),
            },
            assumptions=_and(assumptions) if request.policies.input_validity != "narrow_scope" else obligations["joint"],
            query_seconds=max(1, limits["condition_query_ms"] // 1000),
            symbols=symbols,
            symbol_domains={
                symbol_id: meta.get("domain", "reals")
                for symbol_id, meta in symbols.items()
                if isinstance(meta, dict)
            },
            wall_seconds=max(1, limits["wall_time_ms"] // 1000),
        )
        program_wxf = export_wxf(program)
        manifest["program_wxf"] = base64.b64encode(program_wxf).decode("ascii")
        attempt_id = None
        manifest_id = None
        if session_id:
            started = self.harness.begin_task(
                session_id,
                task_id,
                request_hash=digest,
                canonicalization_version=CANONICALIZATION_VERSION,
                defaults_version=DEFAULTS_VERSION,
                context_revision=revision,
                manifest=manifest,
            )
            attempt_id = started["attempt_id"]
            manifest_id = started["manifest_id"]
        try:
            response = self.runtime.evaluate(program_wxf, wall_clock_sec=max(1, limits["wall_time_ms"] // 1000), max_output_bytes=limits["output_bytes"])
            parsed = parse_transport(base64.b64decode(response["wxf_base64"]), compiler)
        except PoolError as exc:
            status = "timed_out" if "wall" in str(exc) or "timeout" in str(exc) else "engine_failed"
            return self._finish_without_output(session_id, task_id, attempt_id, status, str(exc))
        except Exception as exc:
            return self._finish_without_output(session_id, task_id, attempt_id, "engine_failed", str(exc))
        return self._accept(session_id, task_id, attempt_id, manifest_id, request, operator.id, parsed, compiler, assumptions)

    def retry(self, session_id: str, task_id: str) -> dict[str, Any]:
        started = self.harness.start_retry(session_id, task_id)
        manifest = started["manifest"]
        try:
            response = self.runtime.evaluate(
                base64.b64decode(manifest["program_wxf"]),
                wall_clock_sec=manifest["limits"]["wall_time_ms"] // 1000,
                max_output_bytes=manifest["limits"]["output_bytes"],
            )
            compiler = Compiler()
            compiler.forward = {("S", key): value for key, value in manifest["symbols"].items()}
            compiler.inverse = {value: {"bucket": "S", "id": key} for key, value in manifest["symbols"].items()}
            parsed = parse_transport(base64.b64decode(response["wxf_base64"]), compiler)
        except PoolError as exc:
            status = "timed_out" if "timeout" in str(exc) or "wall" in str(exc) else "engine_failed"
            return self._finish_without_output(session_id, task_id, started["attempt_id"], status, str(exc))
        return self._accept(
            session_id,
            task_id,
            started["attempt_id"],
            manifest.get("manifest_id"),
            TaskRequest.model_validate(manifest["request"]),
            manifest["request"]["operator"]["id"],
            parsed,
            compiler,
            manifest.get("assumptions") or [],
        )

    def _context(self, request: TaskRequest):
        if request.session_id is None:
            symbols = request.context.symbols
            return symbols, list(request.context.local_assumptions), None, {}
        revision = request.context.revision or self.harness.current_revision(request.session_id)
        if revision == 0:
            raise IRError("context revision is missing")
        context = self.harness.context_at(request.session_id, revision)
        symbols = context["symbols"]
        assumptions = list(context["assumptions"]) + list(request.context.local_assumptions)
        records = {}
        for slot, ref in request.inputs.items():
            record = self.harness.read_record(request.session_id, ref.record_id, role="premise")
            records[slot] = {
                "record_id": record.record_id,
                "kind": record.kind,
                "record_hash": record.record_hash,
                "validity": record.validity,
                "series_semantics": record.series_semantics,
                "acceptance_basis": record.acceptance_basis,
                "payload": record.payload,
                "reconstruction": [
                    {"record_id": item.record_id, "kind": item.kind, "payload": item.payload, "record_hash": item.record_hash}
                    for item in self.harness.reconstruction_records(request.session_id, record.record_id)
                ],
            }
        return symbols, assumptions, revision, records

    def _blocked(self, session_id, task_id, request, revision, consistency, validity, limits, digest):
        result = {
            "ir_version": "minerva.result/2",
            "task_id": task_id,
            "session_id": session_id,
            "execution_status": "precondition_blocked",
            "solver_outcome": "unevaluated",
            "output_commit_status": "not_committed",
            "reason_code": consistency["status"] if consistency["status"] != "satisfiable" else validity["status"],
            "diagnostics": [consistency, validity],
        }
        if session_id:
            manifest = {"content_hash": digest, "context_revision": revision, "request": request.model_dump(), "limits": limits, "symbols": {}, "program_wxf": ""}
            started = self.harness.begin_task(
                session_id,
                task_id,
                request_hash=digest,
                canonicalization_version=CANONICALIZATION_VERSION,
                defaults_version=DEFAULTS_VERSION,
                context_revision=revision,
                manifest=manifest,
            )
            self.harness.finish_task(
                session_id,
                task_id,
                attempt_id=started["attempt_id"],
                execution_status="precondition_blocked",
                solver_outcome="unevaluated",
                output_commit_status="not_committed",
                result=result,
            )
        return result

    def _finish_without_output(self, session_id, task_id, attempt_id, status, detail):
        result = {
            "ir_version": "minerva.result/2",
            "task_id": task_id,
            "session_id": session_id,
            "execution_status": status,
            "output_commit_status": "not_committed",
            "diagnostics": [detail],
        }
        if session_id and attempt_id:
            self.harness.finish_task(
                session_id,
                task_id,
                attempt_id=attempt_id,
                execution_status=status,
                solver_outcome=None,
                output_commit_status="not_committed",
                result=result,
            )
        return result

    def _accept(self, session_id, task_id, attempt_id, manifest_id, request, operator_id, parsed, compiler, assumptions):
        execution = parsed.get("execution") or "engine_failed"
        solver = parsed.get("solver") or "computed"
        ports = parsed.get("ports") or {}
        if execution == "succeeded" and solver in {"no_symbolic_solution_found", "unevaluated"}:
            result = {
                "ir_version": "minerva.result/2",
                "task_id": task_id,
                "session_id": session_id,
                "attempt_id": attempt_id,
                "manifest_id": manifest_id,
                "execution_status": "succeeded",
                "solver_outcome": solver,
                "output_commit_status": "not_committed",
                "outputs": {},
                "checks": [],
            }
            if session_id and attempt_id:
                self.harness.finish_task(
                    session_id,
                    task_id,
                    attempt_id=attempt_id,
                    execution_status="succeeded",
                    solver_outcome=solver,
                    output_commit_status="not_committed",
                    result=result,
                )
            return result
        if execution != "succeeded":
            return self._finish_without_output(session_id, task_id, attempt_id, execution if execution in {"precondition_blocked", "timed_out", "engine_failed"} else "engine_failed", execution)
        records = []
        outputs = {}
        checks = []
        for name, port in ports.items():
            if name not in request.publish.ports:
                continue
            payload = port.get("payload") or {}
            kind = port.get("kind") or "expression"
            if kind == "series":
                semantics = port.get("series_semantics") or payload.get("series_semantics") or "asymptotic_big_o"
            else:
                semantics = None
            validity = list(assumptions) + list(port.get("generated_conditions") or [])
            raw_wxf = port.get("payload_wxf") if kind == "engine_object" else None
            digest = payload_hash_bytes(raw_wxf) if isinstance(raw_wxf, (bytes, bytearray)) else payload_hash_json(payload)
            content = record_hash(
                payload_hash=digest,
                kind=kind,
                type_spec={},
                validity=validity,
                relation=port.get("relation"),
                series_semantics=semantics,
                symbol_map=compiler.inverse,
                reconstruction_dependencies=[],
            )
            status = "unknown"
            evidence = "unspecified"
            method = "operator_check"
            version = "1"
            numeric_config = None
            diagnostics: list = []
            reason = ""
            for check in parsed.get("checks") or []:
                if isinstance(check, dict) and check.get("status"):
                    status = str(check.get("status"))
                    evidence = str(check.get("evidence_kind") or "unspecified")
                    method = str(check.get("method") or method)
                    version = str(check.get("method_version") or version)
                    numeric_config = check.get("numeric_config") if isinstance(check.get("numeric_config"), dict) else None
                    diagnostics = check.get("diagnostics") if isinstance(check.get("diagnostics"), list) else []
                    reason = str(check.get("reason") or "")
            if status != "not_run" and evidence not in {"symbolic", "numeric"}:
                status = "unknown"
            if status == "passed" and method == "numeric_derivative" and numeric_config is None:
                status = "unknown"
            if status not in {"passed", "failed", "unknown", "not_run"}:
                status = "unknown"
            generated = str((parsed.get("conditions") or {}).get("generated") or "satisfiable")
            acceptance, basis = _acceptance(status, generated, solver)
            record_id = str(uuid.uuid4())
            check_id = str(uuid.uuid4())
            display = render_engine_summary(payload) if kind == "engine_object" else render_ast(payload if kind == "expression" else {"const": "true"}, {})
            subjects = [{"record_id": record_id, "record_hash": content, "role": "result"}]
            if session_id:
                for ref in request.inputs.values():
                    premise = self.harness.read_record(session_id, ref.record_id, role="premise")
                    subjects.append({"record_id": premise.record_id, "record_hash": premise.record_hash, "role": "premise"})
            records.append(
                {
                    "record_id": record_id,
                    "kind": kind,
                    "type_spec": {},
                    "payload": payload,
                    "payload_wxf": bytes(raw_wxf) if isinstance(raw_wxf, (bytes, bytearray)) else None,
                    "payload_hash": digest,
                    "content_hash": content,
                    "validity": validity,
                    "relation": port.get("relation"),
                    "series_semantics": semantics,
                    "acceptance_status": acceptance,
                    "acceptance_basis": basis,
                    "manifest_id": manifest_id,
                    "display": display,
                    "check_ids": [check_id],
                    "provenance_dependencies": [ref.record_id for ref in request.inputs.values()],
                }
            )
            checks.append(
                {
                    "check_id": check_id,
                    "manifest_id": manifest_id,
                    "operator_id": operator_id,
                    "method": method,
                    "method_version": version,
                    "proposition": {"port": name},
                    "assumptions": [],
                    "status": status,
                    "evidence_kind": evidence if evidence in {"symbolic", "numeric"} else "unspecified",
                    "scope": name,
                    "numeric_config": numeric_config,
                    "diagnostics": diagnostics,
                    "reason": reason,
                    "subjects": subjects,
                }
            )
            outputs[name] = {"record_id": record_id, "kind": kind, "relation": port.get("relation"), "acceptance_status": acceptance}
        result = {
            "ir_version": "minerva.result/2",
            "task_id": task_id,
            "session_id": session_id,
            "attempt_id": attempt_id,
            "manifest_id": manifest_id,
            "execution_status": "succeeded",
            "solver_outcome": solver,
            "output_commit_status": "committed" if session_id and records else "not_committed",
            "outputs": outputs,
            "checks": [
                {
                    "check_id": check["check_id"],
                    "status": check["status"],
                    "scope": check["scope"],
                    "evidence_kind": check["evidence_kind"],
                    **({"numeric_config": check["numeric_config"]} if check.get("numeric_config") is not None else {}),
                    **({"reason": check["reason"]} if check.get("reason") else {}),
                }
                for check in checks
            ],
        }
        if session_id and attempt_id:
            self.harness.finish_task(
                session_id,
                task_id,
                attempt_id=attempt_id,
                execution_status="succeeded",
                solver_outcome=solver,
                output_commit_status=result["output_commit_status"],
                result=result,
                records=records,
                checks=checks,
            )
        return result


def _bind_arguments(arguments: dict, records: dict) -> dict:
    bound = {}
    for key, value in arguments.items():
        bound[key] = _bind_node(value, records)
    return bound


def _bind_node(value, records: dict):
    if isinstance(value, dict) and set(value) == {"input"}:
        try:
            record = records[value["input"]]
        except KeyError as exc:
            raise IRError(f"unresolved input: {value['input']}") from exc
        if record["kind"] == "series":
            bound = {"kind": "series", "payload": record["payload"], "validity": record["validity"], "variable": record["payload"].get("variable"), "point": record["payload"].get("point")}
        else:
            bound = record["payload"].get("value", record["payload"])
        if record.get("reconstruction"):
            return {"_value": bound, "_reconstruction": record["reconstruction"]}
        return bound
    if isinstance(value, dict):
        return {key: _bind_node(item, records) for key, item in value.items()}
    if isinstance(value, list):
        return [_bind_node(item, records) for item in value]
    return value


def _and(assumptions: list) -> dict:
    if not assumptions:
        return {"const": "true"}
    if len(assumptions) == 1:
        return assumptions[0]
    return {"call": "and", "args": assumptions}


def _acceptance(check_status: str, generated: str, solver: str) -> tuple[str, str]:
    if solver == "no_symbolic_solution_found" or check_status in {"unknown", "not_run"} or generated in {"timeout", "unevaluated", "unknown"}:
        return "needs_review", "verification_passed"
    if check_status == "failed" or generated == "inconsistent":
        return "rejected", "verification_passed"
    if check_status == "passed" and generated == "satisfiable":
        return "accepted", "verification_passed"
    return "needs_review", "verification_passed"


def _require_series_neighborhood(records: dict) -> None:
    series_records = [record for record in records.values() if record.get("kind") == "series"]
    for left, right in zip(series_records, series_records[1:]):
        if not series_share_local_neighborhood(left, right):
            raise IRError("series inputs do not share a local neighborhood")


def _validity(obligations: dict, assumptions: list, policy: str) -> dict:
    if policy == "narrow_scope":
        joint = check_satisfiable(obligations["joint"])
        if joint["status"] == "satisfiable":
            return {"status": "implied", "method": joint["method"]}
        if joint["status"] == "inconsistent":
            return {"status": "not_implied", "method": joint["method"]}
        return {"status": "unknown", "reason": joint.get("reason", "needs_cas"), "method": joint["method"]}
    undecided = next((item for item in obligations["obligations"] if "formula" not in item), None)
    if undecided is not None:
        return {"status": "unknown", "reason": undecided.get("reason", "unsupported_fragment"), "method": "structural"}
    statuses = [check_implied(_and(assumptions), item["formula"]) for item in obligations["obligations"]]
    if any(item["status"] == "not_implied" for item in statuses):
        return {"status": "not_implied", "method": "structural"}
    if any(item["status"] == "unknown" for item in statuses):
        return {"status": "unknown", "reason": "needs_cas", "method": "structural"}
    return {"status": "implied", "method": "structural"}


def _validation(reason: str) -> dict:
    return {
        "ir_version": "minerva.result/2",
        "execution_status": "validation_failed",
        "output_commit_status": "not_committed",
        "reason_code": reason,
        "task_id": None,
    }
