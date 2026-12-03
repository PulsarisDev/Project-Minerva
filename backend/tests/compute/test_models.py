import pytest
from pydantic import ValidationError

from minerva.ir.canonical import CanonicalError, parse_json_document
from minerva.compute.models import (
    ComputeRequest,
    ComputeResponse,
    ErrorInfo,
    ExecutionInput,
    ExecutionManifest,
    ExecutionOutcome,
    OutputRecord,
    PreparationResult,
)


def request():
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "2"}},
        "publish": {"ports": ["result"]},
    }


def test_compute_request_has_closed_typed_boundary_and_defaults():
    parsed = ComputeRequest.model_validate(request())
    assert parsed.symbols == {}
    assert parsed.inputs == {}
    assert parsed.definitions == {}
    assert parsed.assumptions == []
    assert parsed.evaluation.arithmetic == "exact"
    assert parsed.policies.input_validity == "require_implied"
    assert parsed.limits is not None
    for change in (
        {"schema_version": None},
        {"unknown": 1},
        {"publish": {"ports": []}},
        {"operator": {"id": "algebra.simplify", "version": "1", "extra": True}},
        {"limits": {"wall_time_ms": True}},
        {"inputs": {"x": {"kind": "expression", "payload": {"int": "1"}, "raw_wxf_base64": "foo"}}},
    ):
        with pytest.raises(ValidationError):
            ComputeRequest.model_validate({**request(), **change})


def test_duplicate_json_key_is_rejected_before_schema_validation():
    with pytest.raises(CanonicalError, match="duplicate"):
        ComputeRequest.model_validate(parse_json_document('{"schema_version":"minerva.compute-request/1","schema_version":"bad"}'))


def test_preparation_result_requires_exactly_one_outcome_arm():
    with pytest.raises(ValidationError):
        PreparationResult.model_validate({"schema_version": "minerva.preparation/1", "status": "ready"})
    with pytest.raises(ValidationError):
        PreparationResult.model_validate({"schema_version": "minerva.preparation/1", "status": "rejected", "error": {"code": "validation_failed", "stage": "validation", "message": "bad"}, "outcome": {"schema_version": "minerva.outcome/1"}})


def test_response_and_error_shapes_are_closed():
    body = ComputeResponse.model_validate({
        "schema_version": "minerva.compute-response/1",
        "request_id": "req-1",
        "manifest": None,
        "outcome": None,
        "error": {"code": "validation_failed", "stage": "validation", "reason_code": None, "message": "bad", "field": "limits.wall_time_ms"},
    })
    assert body.error.code == "validation_failed"
    with pytest.raises(ValidationError):
        ComputeResponse.model_validate({"schema_version": "minerva.compute-response/1", "request_id": "req-1", "manifest": None, "outcome": None, "error": None})
    for raw in (
        {"code": "validation_failed", "stage": "validation", "message": "bad", "debug": "secret"},
        {"code": "validation_failed", "stage": "unknown", "message": "bad"},
        {"code": "validation_failed", "stage": "validation", "message": 10},
    ):
        with pytest.raises(ValidationError):
            ErrorInfo.model_validate(raw)


def test_internal_dto_schemas_are_exportable():
    for dto in (ComputeRequest, ComputeResponse, ExecutionInput, PreparationResult, ExecutionManifest, ExecutionOutcome):
        schema = dto.model_json_schema()
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False


def test_engine_object_requires_raw_wxf_and_preparation_outcome_has_no_attempt():
    output = {
        "object_id": "obj-1", "kind": "engine_object", "type": {}, "payload": {},
        "raw_wxf_base64": None, "payload_hash": "a" * 64, "record_hash": "b" * 64,
        "validity": [], "relation": None, "series_semantics": None, "symbol_map": {},
        "reconstruction": [], "provenance": {},
        "acceptance": {"status": "accepted", "basis": "symbolic", "policy_version": "minerva.acceptance/1", "check_ids": []},
    }
    with pytest.raises(ValidationError):
        OutputRecord.model_validate(output)
    blocked = {
        "schema_version": "minerva.outcome/1", "request_id": "req-1", "attempt_id": "attempt-1",
        "manifest_hash": None, "phase": "preparation", "execution_status": "precondition_blocked",
        "solver_outcome": "unevaluated", "error": None, "outputs": {}, "checks": [],
        "support": None, "environment": None, "effective_numeric_config": {}, "timings_ms": {},
    }
    with pytest.raises(ValidationError):
        ExecutionOutcome.model_validate(blocked)
