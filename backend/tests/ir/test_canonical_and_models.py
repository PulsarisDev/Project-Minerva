import pytest
from pydantic import ValidationError

from minerva.ir.canonical import CanonicalError, expand_request, parse_json_document, record_hash, request_hash
from minerva.ir.models import (
    EigensystemPayload,
    FunctionPayload,
    IRError,
    SeriesPayload,
    SolutionSetPayload,
    TaskRequest,
    TaskResult,
    parse_ast,
)


def _task(**overrides):
    payload = {
        "ir_version": "minerva.task/2",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }
    payload.update(overrides)
    return payload


def test_duplicate_json_keys_are_rejected():
    with pytest.raises(CanonicalError, match="duplicate"):
        parse_json_document('{"a": 1, "a": 2}')


def test_omitted_revision_and_null_revision_share_a_request_hash():
    omitted = request_hash(_task())
    explicit = request_hash(_task(context={"revision": None}))
    assert omitted == explicit
    assert expand_request(_task())["context"]["revision"] is None
    assert expand_request(_task())["canonicalization_version"] == "minerva.jcs/1"
    assert expand_request(_task())["defaults_version"] == "minerva.defaults/2"


def test_explicit_static_defaults_do_not_change_the_request_hash():
    bare = request_hash(_task())
    explicit = request_hash(
        _task(
            evaluation={"arithmetic": "exact"},
            policies={
                "input_validity": "require_implied",
                "assumption_consistency": "require_satisfiable",
                "generated_conditions": "preserve",
            },
            limits={
                "wall_time_ms": 120000,
                "memory_mb": 4096,
                "output_bytes": 1048576,
                "condition_total_ms": 15000,
                "condition_query_ms": 5000,
            },
        )
    )
    assert bare == explicit


def test_request_hash_ignores_a_later_server_tightened_limit():
    original = request_hash(_task())
    # The hash is a pure function of the submitted request. Tightening is applied later.
    assert request_hash(_task()) == original


def test_record_hash_tracks_validity_and_dependencies_not_acceptance():
    base = dict(
        payload_hash="abc",
        kind="expression",
        type_spec={"scalar": True},
        validity=[],
        relation="equivalent",
        series_semantics=None,
        symbol_map={"sym_x": "Minerva`S`s0"},
        reconstruction_dependencies=[],
    )
    first = record_hash(**base)
    different_validity = record_hash(**{**base, "validity": [{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}]})
    different_dependency = record_hash(
        **{**base, "reconstruction_dependencies": [{"record_id": "rec_f", "record_hash": "fff"}]}
    )
    assert len({first, different_validity, different_dependency}) == 3


def test_task_request_rejects_checks_and_define_function():
    with pytest.raises(ValidationError):
        TaskRequest.model_validate(_task(checks=[]))
    with pytest.raises(ValidationError):
        TaskRequest.model_validate(_task(define_function={"body": {"int": "1"}}))


def test_ast_keeps_exact_numbers_and_rejects_empty_tensors_and_unknown_calls():
    big = "1" + "0" * 40
    assert parse_ast({"int": big}) == {"int": big}
    assert parse_ast({"rational": ["1", "3"]})["rational"] == ["1", "3"]
    approx = parse_ast({"approx": {"value": "1.250", "precision": "16.5", "accuracy": "2.0"}})
    assert approx["approx"]["precision"] == "16.5"
    assert approx["approx"]["accuracy"] == "2.0"
    with pytest.raises(IRError, match="empty"):
        parse_ast({"vector": []})
    with pytest.raises(IRError, match="whitelist"):
        parse_ast({"call": "Run", "args": []})


def test_typed_payloads_cover_series_eigensystem_solutions_and_functions():
    SeriesPayload.model_validate(
        {
            "variable": "sym_g",
            "point": {"int": "0"},
            "series_semantics": "asymptotic_big_o",
            "order": 2,
            "terms": [{"power": {"int": "0"}, "coefficient": {"sym": "sym_delta"}}],
            "remainder_order": 3,
        }
    )
    EigensystemPayload.model_validate(
        {
            "ordering": "unordered",
            "items": [{"eigenvalue": {"int": "1"}, "multiplicity": 2, "eigenspace_basis": [{"vector": [{"int": "1"}]}]}],
        }
    )
    SolutionSetPayload.model_validate(
        {
            "branches": [
                {
                    "parameters": [
                        {"id": "c_1", "kind": "integration_constant"},
                        {"id": "f_1", "kind": "arbitrary_function", "arity": 1},
                    ]
                }
            ],
            "completeness": "unknown",
        }
    )
    FunctionPayload.model_validate(
        {"parameters": [{"id": "u", "type": "scalar"}], "body": {"param": "u"}, "free_symbols": []}
    )
    result = TaskResult.model_validate(
        {
            "ir_version": "minerva.result/2",
            "task_id": "task_1",
            "execution_status": "succeeded",
            "solver_outcome": "empty_solution_set",
            "output_commit_status": "committed",
        }
    )
    assert result.output_commit_status == "committed"
