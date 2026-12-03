from minerva.ir.models import TaskRequest
from minerva.ir.unparser import Compiler
from minerva.worker.math import assemble_session_math


def _request() -> TaskRequest:
    return TaskRequest.model_validate({
        "ir_version": "minerva.task/2",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "2"}},
        "publish": {"ports": ["result"]},
    })


def _parsed(generated: str) -> dict:
    return {
        "execution": "succeeded",
        "solver": "computed",
        "ports": {"result": {
            "kind": "expression", "relation": "equivalent", "payload": {"int": "2"},
            "generated_conditions": [],
        }},
        "checks": [{
            "status": "passed", "evidence_kind": "symbolic", "method": "symbolic_identity",
            "method_version": "1", "numeric_config": {"working_precision": "machine"},
        }],
        "conditions": {"generated": generated},
    }


def test_unknown_condition_stays_uncommitted_without_a_database():
    result, records, checks = assemble_session_math(
        session_id=None, task_id="task-1", attempt_id=None, manifest_id=None,
        request=_request(), operator_id="algebra.simplify", parsed=_parsed("unknown"),
        compiler=Compiler(), assumptions=[], premises=[],
    )
    assert result["output_commit_status"] == "not_committed"
    assert records[0]["acceptance_status"] == "needs_review"
    assert records[0]["acceptance_basis"] == "verification_passed"
    assert checks[0]["numeric_config"] == {"working_precision": "machine"}
    assert result["checks"][0]["numeric_config"] == {"working_precision": "machine"}


def test_satisfiable_symbolic_check_can_be_described_without_writing():
    result, records, _checks = assemble_session_math(
        session_id="session-1", task_id="task-1", attempt_id="attempt-1", manifest_id="manifest-1",
        request=_request(), operator_id="algebra.simplify", parsed=_parsed("satisfiable"),
        compiler=Compiler(), assumptions=[], premises=[],
    )
    assert records[0]["acceptance_status"] == "accepted"
    assert result["output_commit_status"] == "committed"
    assert result["outputs"]["result"]["record_id"] == records[0]["record_id"]
