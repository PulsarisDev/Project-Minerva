"""Harness-owned session execution around a database-free worker."""

from __future__ import annotations

import base64
import copy
from typing import Any

from pydantic import ValidationError

from minerva.compute.adapters import InputAdaptationError, adapt_trusted_request
from minerva.compute.models import ExecutionContextData, ExecutionManifest
from minerva.compute.numeric_policy import UnsupportedConfiguration
from minerva.harness import Harness, HarnessError
from minerva.ir.canonical import CANONICALIZATION_VERSION, DEFAULTS_VERSION, CanonicalError, request_hash
from minerva.ir.models import IRError, TaskRequest
from minerva.worker.standalone import ExecutionContext, StandaloneWorker


class TaskCaller:
    def __init__(self, harness: Harness, worker: StandaloneWorker) -> None:
        self.harness = harness
        self.worker = worker

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        return run_task(self.harness, self.worker, payload)

    def retry(self, session_id: str, task_id: str) -> dict[str, Any]:
        return retry_task(self.harness, self.worker, session_id, task_id)


def run_task(harness: Harness | None, worker: StandaloneWorker, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        digest = request_hash(payload) if isinstance(payload, dict) else ""
    except CanonicalError as exc:
        return _validation(str(exc))
    session_id = payload.get("session_id") if isinstance(payload, dict) else None
    task_id = payload.get("task_id") if isinstance(payload, dict) else None
    if harness is not None and session_id and task_id:
        try:
            existing = harness.find_task(session_id, task_id)
        except HarnessError as exc:
            return _validation(str(exc))
        if existing is not None:
            if existing["request_hash"] != digest:
                return _validation("IDEMPOTENCY_CONFLICT")
            return existing["result"]
    try:
        request = TaskRequest.model_validate(payload)
    except ValidationError as exc:
        return _validation(str(exc))
    task_id = request.task_id or task_id
    try:
        frozen = _execution_input(harness, request, digest)
    except (HarnessError, IRError, InputAdaptationError, UnsupportedConfiguration) as exc:
        return _validation(str(exc))
    prepared = worker.prepare(frozen)
    if prepared.status == "rejected":
        return _validation(prepared.error.message if prepared.error is not None else "validation_failed")
    if prepared.status == "precondition_blocked":
        outcome = prepared.outcome
        result = _public_result(outcome, task_id=task_id, session_id=request.session_id,
                                attempt_id=None, manifest_id=None, commit=False, records=[], checks=[])
        if harness is not None and request.session_id:
            started = harness.begin_task(
                request.session_id, task_id, request_hash=digest,
                canonicalization_version=CANONICALIZATION_VERSION, defaults_version=DEFAULTS_VERSION,
                context_revision=frozen.correlation.context_revision,
                manifest={"content_hash": digest, "phase": "precondition_blocked"},
            )
            result["attempt_id"] = started["attempt_id"]
            result["manifest_id"] = started["manifest_id"]
            harness.finish_task(
                request.session_id, task_id, attempt_id=started["attempt_id"],
                execution_status=result["execution_status"], solver_outcome=result["solver_outcome"],
                output_commit_status="not_committed", result=result,
            )
        return result
    manifest = prepared.manifest
    if harness is None or request.session_id is None:
        outcome = worker.execute(manifest, ExecutionContext(request_id=frozen.correlation.request_id))
        return _persist_outcome(None, request.session_id, task_id, None, None, manifest, outcome, commit_allowed=False)
    started = harness.begin_task(
        request.session_id, task_id, request_hash=digest,
        canonicalization_version=CANONICALIZATION_VERSION, defaults_version=DEFAULTS_VERSION,
        context_revision=frozen.correlation.context_revision,
        manifest={"content_hash": digest, "execution_manifest": manifest.model_dump(mode="json")},
    )
    outcome = worker.execute(manifest, ExecutionContext(
        request_id=frozen.correlation.request_id, attempt_id=started["attempt_id"],
    ))
    return _persist_outcome(
        harness, request.session_id, task_id, started["attempt_id"], started["manifest_id"],
        manifest, outcome, commit_allowed=True,
    )


def retry_task(harness: Harness, worker: StandaloneWorker, session_id: str, task_id: str) -> dict[str, Any]:
    started = harness.start_retry(session_id, task_id)
    manifest = ExecutionManifest.model_validate(started["manifest"]["execution_manifest"])
    outcome = worker.execute(manifest, ExecutionContext(
        request_id=manifest.execution_input.correlation.request_id, attempt_id=started["attempt_id"],
    ))
    return _persist_outcome(
        harness, session_id, task_id, started["attempt_id"], manifest_id_of(started),
        manifest, outcome, commit_allowed=True,
    )


def manifest_id_of(started: dict[str, Any]) -> str | None:
    stored = started.get("manifest") or {}
    body = stored.get("execution_manifest") or {}
    return body.get("manifest_hash")


def _execution_input(harness: Harness | None, request: TaskRequest, digest: str):
    symbols, shared, local, revision = _context(harness, request)
    frozen, reconstruction = _snapshots(harness, request, symbols)
    raw = request.model_dump(mode="json")
    if "memory_mb" not in request.limits.model_fields_set:
        raw.get("limits", {}).pop("memory_mb", None)
    raw["context"] = {"revision": revision, "symbols": symbols, "local_assumptions": local}
    adapted = adapt_trusted_request(raw, frozen, reconstruction_records=reconstruction,
                                    request_id=request.task_id or digest[:16])
    return adapted.model_copy(update={
        "request_hash": digest,
        "context": ExecutionContextData(symbols=symbols, shared_assumptions=shared, local_assumptions=local),
        "correlation": adapted.correlation.model_copy(update={"context_revision": revision,
                                                              "session_id": request.session_id,
                                                              "task_id": request.task_id}),
    })


def _context(harness: Harness | None, request: TaskRequest):
    if request.session_id is None:
        return request.context.symbols, [], list(request.context.local_assumptions), request.context.revision
    if harness is None:
        raise HarnessError("session execution requires a harness")
    revision = request.context.revision or harness.current_revision(request.session_id)
    if revision == 0:
        raise IRError("context revision is missing")
    context = harness.context_at(request.session_id, revision)
    assumptions = list(context["assumptions"])
    local = list(request.context.local_assumptions)
    return context["symbols"], assumptions, local, revision


def _snapshots(harness: Harness | None, request: TaskRequest, symbols: dict):
    del symbols
    if request.session_id is None or not request.inputs:
        return {}, {}
    frozen = {}
    reconstruction = {}
    for slot, ref in request.inputs.items():
        record = harness.read_record(request.session_id, ref.record_id, role="premise")
        dependencies = harness.reconstruction_records(request.session_id, record.record_id)
        refs = []
        for dependency in dependencies:
            reconstruction[dependency.record_id] = _frozen(dependency, [], top_level=False)
            refs.append({"object_id": dependency.record_id, "record_hash": dependency.record_hash})
        frozen[slot] = _frozen(record, refs, top_level=True)
    return frozen, reconstruction


def _frozen(record, refs: list[dict], *, top_level: bool) -> dict:
    payload = copy.deepcopy(record.payload)
    defines = None
    if isinstance(payload, dict) and isinstance(payload.get("defines"), str):
        defines = None if top_level else payload["defines"]
        payload = payload.get("value", payload)
    elif not top_level and record.kind == "expression" and isinstance(payload, dict) and "value" in payload:
        payload = payload["value"]
    elif top_level and record.kind == "expression" and isinstance(payload, dict) and "value" in payload and "parameters" not in payload:
        payload = payload["value"]
    return {
        "object_id": record.record_id, "record_hash": record.record_hash, "payload_hash": record.payload_hash,
        "kind": record.kind, "type": record.type_spec or {}, "payload": payload, "validity": list(record.validity or []),
        "relation": record.relation, "series_semantics": record.series_semantics, "defines_symbol": defines,
        "role": "premise", "origin": "verified_record", "symbol_map": {}, "reconstruction": refs,
        "provenance": {}, "evidence": None if record.evidence is None else record.evidence.model_dump(mode="json"),
        "raw_wxf_base64": None,
    }


def _persist_outcome(harness, session_id, task_id, attempt_id, manifest_id, manifest, outcome, *, commit_allowed: bool):
    unsolved = outcome.solver_outcome in {"no_symbolic_solution_found", "unevaluated"}
    if unsolved:
        records, checks, outputs = [], [], {}
    else:
        records, checks, outputs = _stored_records(session_id, manifest_id, manifest, outcome)
    commit = commit_allowed and outcome.execution_status == "succeeded" and bool(outputs) and not unsolved
    result = _public_result(outcome, task_id=task_id, session_id=session_id, attempt_id=attempt_id,
                            manifest_id=manifest_id, commit=commit, records=records, checks=checks)
    if harness is not None and session_id and attempt_id:
        harness.finish_task(
            session_id, task_id, attempt_id=attempt_id,
            execution_status=result["execution_status"], solver_outcome=result["solver_outcome"],
            output_commit_status=result["output_commit_status"], result=result,
            records=records if commit else [], checks=checks if commit else [],
        )
    return result


def _stored_records(session_id, manifest_id, manifest, outcome):
    records = []
    checks = []
    outputs = {}
    input_ids = [item.object_id for item in manifest.execution_input.inputs.values()]
    for name, output in outcome.outputs.items():
        record_id = output.object_id
        raw = base64.b64decode(output.raw_wxf_base64) if output.raw_wxf_base64 else None
        provenance = list(output.provenance.get("input_object_ids") or input_ids)
        records.append({
            "record_id": record_id, "kind": output.kind, "type_spec": output.type,
            "payload": output.payload, "payload_wxf": raw, "payload_hash": output.payload_hash,
            "content_hash": output.record_hash, "validity": output.validity, "relation": output.relation,
            "series_semantics": output.series_semantics, "acceptance_status": output.acceptance.status,
            "acceptance_basis": output.acceptance.basis, "manifest_id": manifest_id,
            "policy_version": output.acceptance.policy_version, "check_ids": output.acceptance.check_ids,
            "provenance_dependencies": provenance,
            "reconstruction_dependencies": [
                ref.object_id for ref in output.reconstruction if ref.object_id not in provenance
            ],
            "evidence": None if outcome.support is None else outcome.support.model_dump(mode="json"),
        })
        outputs[name] = {
            "record_id": record_id, "kind": output.kind, "relation": output.relation,
            "acceptance_status": output.acceptance.status,
        }
    for check in outcome.checks:
        subjects = []
        for subject in check.subjects:
            record_id = subject.object_id
            if subject.role == "result" and outcome.outputs:
                record_id = next(iter(outcome.outputs.values())).object_id
            subjects.append({"record_id": record_id, "record_hash": subject.record_hash, "role": subject.role})
        checks.append({
            "check_id": check.check_id, "manifest_id": manifest_id,
            "operator_id": manifest.execution_input.operator.id, "method": check.method,
            "method_version": check.method_version, "proposition": check.proposition,
            "assumptions": check.assumptions, "status": check.status, "evidence_kind": check.evidence_kind,
            "scope": check.scope, "numeric_config": check.numeric_config, "diagnostics": check.diagnostics,
            "subjects": subjects,
        })
    return records, checks, outputs


def _public_result(outcome, *, task_id, session_id, attempt_id, manifest_id, commit, records, checks) -> dict:
    del records
    visible = []
    for check in checks:
        item = {
            "check_id": check["check_id"], "status": check["status"], "scope": check["scope"],
            "evidence_kind": check["evidence_kind"],
        }
        if check.get("numeric_config"):
            item["numeric_config"] = check["numeric_config"]
        if check.get("diagnostics"):
            item["diagnostics"] = check["diagnostics"]
        visible.append(item)
    outputs = {}
    if outcome is not None and outcome.outputs and outcome.solver_outcome not in {"no_symbolic_solution_found", "unevaluated"}:
        for name, output in outcome.outputs.items():
            outputs[name] = {
                "record_id": output.object_id, "kind": output.kind, "relation": output.relation,
                "acceptance_status": output.acceptance.status,
            }
    return {
        "ir_version": "minerva.result/2", "task_id": task_id, "session_id": session_id,
        "attempt_id": attempt_id, "manifest_id": manifest_id,
        "execution_status": outcome.execution_status if outcome is not None else "engine_failed",
        "solver_outcome": outcome.solver_outcome if outcome is not None else None,
        "output_commit_status": "committed" if commit else "not_committed",
        "outputs": outputs, "checks": visible,
    }


def _validation(reason: str) -> dict[str, Any]:
    return {
        "ir_version": "minerva.result/2", "execution_status": "validation_failed",
        "output_commit_status": "not_committed", "reason_code": reason, "task_id": None,
    }
