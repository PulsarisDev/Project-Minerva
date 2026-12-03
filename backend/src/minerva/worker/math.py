"""Mathematical session output assembly without persistence."""

from __future__ import annotations

import uuid
from typing import Any

from minerva.compute.acceptance import assess_output
from minerva.ir.canonical import payload_hash_bytes, payload_hash_json, record_hash
from minerva.ir.display import render_ast, render_engine_summary
from minerva.ir.models import TaskRequest
from minerva.ir.unparser import Compiler


def assemble_session_math(
    *, session_id: str | None, task_id: str, attempt_id: str | None, manifest_id: str | None,
    request: TaskRequest, operator_id: str, parsed: dict[str, Any], compiler: Compiler,
    assumptions: list, premises: list,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the result envelope, records and checks. The caller persists them."""
    execution = parsed.get("execution") or "engine_failed"
    solver = parsed.get("solver") or "computed"
    if execution == "succeeded" and solver in {"no_symbolic_solution_found", "unevaluated"}:
        return _result(
            session_id=session_id, task_id=task_id, attempt_id=attempt_id, manifest_id=manifest_id,
            solver=solver, commit=False, outputs={}, checks=[],
        )
    records = []
    outputs = {}
    checks = []
    for name, port in (parsed.get("ports") or {}).items():
        if name not in request.publish.ports:
            continue
        payload = port.get("payload") or {}
        kind = port.get("kind") or "expression"
        semantics = port.get("series_semantics") or payload.get("series_semantics") or "asymptotic_big_o" if kind == "series" else None
        validity = list(assumptions) + list(port.get("generated_conditions") or [])
        raw_wxf = port.get("payload_wxf") if kind == "engine_object" else None
        digest = payload_hash_bytes(raw_wxf) if isinstance(raw_wxf, (bytes, bytearray)) else payload_hash_json(payload)
        content = record_hash(
            payload_hash=digest, kind=kind, type_spec={}, validity=validity,
            relation=port.get("relation"), series_semantics=semantics,
            symbol_map=compiler.inverse, reconstruction_dependencies=[],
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
        evidence_kind = evidence if evidence in {"symbolic", "numeric"} else "unspecified"
        generated = str((parsed.get("conditions") or {}).get("generated") or "satisfiable")
        record_id = str(uuid.uuid4())
        check_id = str(uuid.uuid4())
        decision, _support = assess_output(
            check_status=status, evidence_kind=evidence_kind, generated_status=generated,
            solver_outcome=solver, check_ids=[check_id], upstream=[],
        )
        display = render_engine_summary(payload) if kind == "engine_object" else render_ast(
            payload if kind == "expression" else {"const": "true"}, {},
        )
        subjects = [{"record_id": record_id, "record_hash": content, "role": "result"}]
        subjects.extend(
            {"record_id": premise.record_id, "record_hash": premise.record_hash, "role": "premise"}
            for premise in premises
        )
        records.append({
            "record_id": record_id, "kind": kind, "type_spec": {}, "payload": payload,
            "payload_wxf": bytes(raw_wxf) if isinstance(raw_wxf, (bytes, bytearray)) else None,
            "payload_hash": digest, "content_hash": content, "validity": validity,
            "relation": port.get("relation"), "series_semantics": semantics,
            "acceptance_status": decision.status, "acceptance_basis": decision.basis,
            "manifest_id": manifest_id, "display": display, "check_ids": [check_id],
            "provenance_dependencies": [ref.record_id for ref in request.inputs.values()],
        })
        checks.append({
            "check_id": check_id, "manifest_id": manifest_id, "operator_id": operator_id,
            "method": method, "method_version": version, "proposition": {"port": name},
            "assumptions": [], "status": status, "evidence_kind": evidence_kind, "scope": name,
            "numeric_config": numeric_config, "diagnostics": diagnostics, "reason": reason,
            "subjects": subjects,
        })
        outputs[name] = {
            "record_id": record_id, "kind": kind, "relation": port.get("relation"),
            "acceptance_status": decision.status,
        }
    committed = bool(session_id and records)
    result, _, _ = _result(
        session_id=session_id, task_id=task_id, attempt_id=attempt_id, manifest_id=manifest_id,
        solver=solver, commit=committed, outputs=outputs, checks=checks,
    )
    return result, records, checks


def _result(
    *, session_id, task_id, attempt_id, manifest_id, solver, commit: bool, outputs, checks,
) -> tuple[dict[str, Any], list, list]:
    visible = []
    for check in checks:
        item = {
            "check_id": check["check_id"], "status": check["status"], "scope": check["scope"],
            "evidence_kind": check["evidence_kind"],
        }
        if check.get("numeric_config") is not None:
            item["numeric_config"] = check["numeric_config"]
        if check.get("reason"):
            item["reason"] = check["reason"]
        visible.append(item)
    return {
        "ir_version": "minerva.result/2",
        "task_id": task_id,
        "session_id": session_id,
        "attempt_id": attempt_id,
        "manifest_id": manifest_id,
        "execution_status": "succeeded",
        "solver_outcome": solver,
        "output_commit_status": "committed" if commit else "not_committed",
        "outputs": outputs,
        "checks": visible,
    }, [], []
