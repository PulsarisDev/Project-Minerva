import copy
import json

from minerva.compute.canonical import DEFAULTS_VERSION, compute_request_hash, manifest_hash
from minerva.ir.canonical import DEFAULTS_VERSION as IR_DEFAULTS_VERSION, expand_request
from minerva.ir.canonical import record_hash
from minerva.ir.models import TaskRequest
from minerva.ir.validator import IRError, effective_limits
import pytest


def request():
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "1"}},
        "publish": {"ports": ["result"]},
    }


def test_request_hash_freezes_default_contract_without_generated_ids_or_memory():
    bare = request()
    explicit = {**bare, "evaluation": {"arithmetic": "exact"}, "limits": {
        "wall_time_ms": 120000, "output_bytes": 1048576,
        "condition_total_ms": 15000, "condition_query_ms": 5000,
    }}
    assert DEFAULTS_VERSION == "minerva.defaults/3"
    assert compute_request_hash(bare) == compute_request_hash(explicit)
    assert compute_request_hash(bare) == compute_request_hash(bare)
    assert compute_request_hash(bare) != compute_request_hash({**bare, "arguments": {"expression": {"int": "2"}}})


def test_shared_ir_defaults_are_v3_and_memory_is_never_silently_expanded():
    legacy = {"ir_version": "minerva.task/2", "operator": {"id": "algebra.simplify", "version": "1"},
              "arguments": {"expression": {"int": "1"}}, "publish": {"ports": ["result"]}}
    assert IR_DEFAULTS_VERSION == "minerva.defaults/3"
    assert "memory_mb" not in expand_request(legacy)["limits"]
    with pytest.raises(IRError, match="memory_mb"):
        effective_limits(TaskRequest.model_validate({**legacy, "limits": {"memory_mb": None}}))


def test_legacy_worker_does_not_crash_on_explicit_memory_budget_during_migration():
    from pathlib import Path
    from minerva.compute.models import EngineEnvironment
    from minerva.harness.execution import run_task
    from minerva.registry import load_registry
    from minerva.worker.standalone import StandaloneWorker

    registry = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
    request = {"ir_version": "minerva.task/2", "operator": {"id": "algebra.simplify", "version": "1"},
               "arguments": {"expression": {"int": "1"}}, "publish": {"ports": ["result"]},
               "limits": {"memory_mb": None}}
    worker = StandaloneWorker(
        registry, environment=EngineEnvironment(engine_version="test", system_id="test"),
    )
    result = run_task(None, worker, request)
    assert result["execution_status"] == "validation_failed"
    assert "memory_mb" in result["reason_code"]


def test_manifest_hash_includes_scope_program_and_every_frozen_field():
    base = {
        "schema_version": "minerva.manifest/1", "manifest_hash": "0" * 64,
        "scope": "Minerva`Task" + "a" * 32 + "`",
        "program_wxf_base64": "ODo=", "symbol_map": {"sym_x": "S0"},
        "environment": {"engine_version": "15.0", "system_id": "Linux-x86-64"},
    }
    digest = manifest_hash(base)
    assert digest == manifest_hash({**base, "manifest_hash": digest})
    assert digest == manifest_hash(json.loads(json.dumps(base)))
    for field, value in (("scope", "Minerva`Task" + "b" * 32 + "`"),
                         ("program_wxf_base64", "ODoB"),
                         ("symbol_map", {"sym_x": "S1"})):
        changed = copy.deepcopy(base)
        changed[field] = value
        assert manifest_hash(changed) != digest


def test_server_generated_request_id_does_not_change_original_request_hash():
    from minerva.compute.adapters import adapt_public_request

    first = adapt_public_request(request(), request_id="first")
    second = adapt_public_request(request(), request_id="second")
    assert first.request_hash == second.request_hash == compute_request_hash(request())


def test_reconstruction_binding_changes_record_identity():
    fields = dict(payload_hash="a" * 64, kind="expression", type_spec={}, validity=[],
                  relation=None, series_semantics=None, symbol_map={}, reconstruction_dependencies=[])
    assert record_hash(**fields, defines_symbol="sym_x") != record_hash(**fields, defines_symbol="sym_y")
