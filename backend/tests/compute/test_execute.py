from pathlib import Path

import pytest
from wolframclient.language import wl
from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export
from minerva.ir.wxf_reader import read_wxf, symbol_full

from minerva.compute.adapters import adapt_public_request, adapt_trusted_request
from minerva.compute.canonical import manifest_hash
from minerva.compute.manifest_io import load_manifest, save_manifest
from minerva.compute.models import EngineEnvironment, ExecutionManifest
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import PoolFault
from minerva.worker.standalone import ExecutionContext, StandaloneWorker


REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
ENV = EngineEnvironment(engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)", system_id="Linux-x86-64")


def _request():
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "2"}}, "publish": {"ports": ["result"]},
    }


def _result_wxf(*, check_status="passed", generated="satisfiable", numeric_config=None):
    record = wl.Association(
        wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
        wl.Rule("value", 2), wl.Rule("series_semantics", wl.Null),
        wl.Rule("generated_conditions", wl.List()),
    )
    check = wl.Association(
        wl.Rule("method", "symbolic_identity"), wl.Rule("method_version", "1"),
        wl.Rule("scope", "algebra.simplify"), wl.Rule("status", check_status),
        wl.Rule("evidence_kind", "symbolic"),
        wl.Rule("numeric_config", wl.Association(*[
            wl.Rule(name, value) for name, value in (numeric_config or {}).items()
        ])),
    )
    envelope = wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", record))),
        wl.Rule("checks", wl.List(check)),
        wl.Rule("conditions", wl.Association(
            wl.Rule("consistency", "satisfiable"), wl.Rule("input_validity", "implied"),
            wl.Rule("generated", generated),
        )),
    )
    return export(wl.HoldComplete(envelope), target_format="wxf")


class CapturingPool:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def evaluate(self, payload, **options):
        self.calls.append((payload, options))
        parsed = options["validator"](self.result)
        return {"wxf": self.result, "parsed": parsed, "environment": ENV,
                "timings_ms": {"evaluate": 12.5, "serialize": 1.0}}


def test_execute_returns_complete_math_without_database_or_commit_claim():
    pool = CapturingPool(_result_wxf())
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-1"))
    assert outcome.execution_status == "succeeded"
    assert outcome.environment == ENV
    assert outcome.manifest_hash == manifest.manifest_hash
    assert outcome.outputs["result"].payload == {"int": "2"}
    assert outcome.outputs["result"].acceptance.status == "accepted"
    assert outcome.support.claims[0].proposition == {"port": "result", "relation": "equivalent"}
    assert outcome.support.claims[0].scope == "operator_relation"
    assert outcome.checks[0].subjects[0].object_id == outcome.outputs["result"].object_id
    assert outcome.checks[0].subjects[0].record_hash == outcome.outputs["result"].record_hash
    assert outcome.timings_ms["evaluate"] == 12.5
    assert "output_commit_status" not in outcome.model_dump()
    assert pool.calls[0][0] == __import__("base64").b64decode(manifest.program_wxf_base64)


def test_execute_returns_conditions_mapping_dependencies_and_raw_boundary():
    raw = {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "assumptions": [{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
        "arguments": {"expression": {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }
    pool = CapturingPool(_result_wxf())
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(raw, request_id="req-1")).manifest
    outcome = worker.execute(manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-1"))
    output = outcome.outputs["result"]
    assert output.validity == raw["assumptions"]
    assert output.symbol_map["S:sym_x"].endswith("S`s0")
    assert output.reconstruction == []
    assert output.provenance["input_object_ids"] == []
    assert output.raw_wxf_base64 is None
    assert outcome.environment == ENV
    assert "output_commit_status" not in outcome.model_dump()


def test_symbolic_execution_preserves_numeric_upstream_claim_and_numeric_config():
    evidence = {
        "basis": "verification_passed", "acceptance_status": "accepted",
        "policy_version": "minerva.acceptance/1", "check_refs": ["sample-check"],
        "claims": [{"claim_id": "claim-1", "proposition": {"sym": "sym_x"},
                    "assumptions": [], "evidence_kind": "numeric", "scope": "sampled",
                    "depends_on": [], "independent_check_refs": ["sample-check"]}],
    }
    record = {
        "object_id": "rec-1", "record_hash": "a" * 64, "payload_hash": "b" * 64,
        "kind": "expression", "type": {}, "payload": {"sym": "sym_x"}, "validity": [],
        "relation": "equivalent", "series_semantics": None, "role": "premise",
        "origin": "verified_record", "symbol_map": {}, "reconstruction": [],
        "provenance": {}, "evidence": evidence, "raw_wxf_base64": None, "defines_symbol": None,
    }
    request = {
        "ir_version": "minerva.task/2",
        "context": {"symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}},
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"input": "expression"}},
        "inputs": {"expression": {"record_id": "rec-1"}},
        "publish": {"ports": ["result"]},
    }
    pool = CapturingPool(_result_wxf(numeric_config={"working_precision": "machine"}))
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    prepared = worker.prepare(adapt_trusted_request(request, {"expression": record}, request_id="req-1"))
    outcome = worker.execute(prepared.manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-1"))
    claims = outcome.support.claims
    assert claims[0].claim_id == "claim-1"
    assert claims[0].evidence_kind == "numeric"
    assert claims[0].scope == "sampled"
    assert claims[1].scope == "operator_relation"
    assert claims[1].evidence_kind == "symbolic"
    assert outcome.checks[0].numeric_config == {"working_precision": "machine"}
    assert outcome.outputs["result"].reconstruction[0].object_id == "rec-1"
    assert outcome.environment == ENV
    assert outcome.outputs["result"].acceptance.status == "accepted"


def test_execute_keeps_candidate_when_check_fails():
    pool = CapturingPool(_result_wxf(check_status="failed"))
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-1"))
    assert outcome.execution_status == "succeeded"
    assert outcome.outputs["result"].acceptance.status == "rejected"
    assert outcome.outputs["result"].payload == {"int": "2"}


def test_execute_preserves_actual_numeric_check_settings():
    pool = CapturingPool(_result_wxf(numeric_config={"working_precision": "machine", "h": "1/100"}))
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest)
    assert outcome.checks[0].numeric_config == {"working_precision": "machine", "h": "1/100"}


def test_execute_rejects_malformed_wxf_without_partial_math():
    pool = CapturingPool(b"bad")
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest, ExecutionContext(request_id="req-1", attempt_id="attempt-1"))
    assert outcome.execution_status == "engine_failed"
    assert outcome.error.code == "protocol_error"
    assert outcome.outputs == {}
    assert outcome.environment is None
    assert outcome.checks == []
    dumped = outcome.model_dump()
    assert "committed" not in dumped.values()
    assert dumped["support"] is None


def test_condition_budget_block_has_no_output_and_preserves_budget_reason():
    blocked = wl.HoldComplete(wl.Association(
        wl.Rule("execution", "precondition_blocked"), wl.Rule("solver", "unevaluated"),
        wl.Rule("ports", wl.Association()), wl.Rule("checks", wl.List()),
        wl.Rule("conditions", wl.Association(
            wl.Rule("consistency", "timeout"), wl.Rule("input_validity", "unknown"),
            wl.Rule("generated", "unevaluated"),
            wl.Rule("budget_reason", "condition_total_exhausted"),
        )),
    ))
    pool = CapturingPool(export(blocked, target_format="wxf"))
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest)
    assert outcome.execution_status == "precondition_blocked"
    assert outcome.outputs == {}
    assert outcome.checks[0].status == "unknown"
    assert "condition_total_exhausted" in outcome.checks[0].diagnostics


def test_rehashed_program_or_symbol_mapping_tamper_is_rejected_before_pool():
    pool = CapturingPool(_result_wxf())
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    for field, value in (("program_wxf_base64", "ODpiYWQ="),
                         ("symbol_map", {"S:fake": manifest.scope + "S`s99"})):
        changed = manifest.model_dump(mode="json")
        changed[field] = value
        changed["manifest_hash"] = manifest_hash(changed)
        outcome = worker.execute(ExecutionManifest.model_validate(changed))
        assert outcome.execution_status == "not_executed"
        assert outcome.error.code == "manifest_invalid"
    assert pool.calls == []


@pytest.mark.parametrize("digest_field", [
    "operator_digest", "compiler_digest", "parser_digest", "verification_digest",
])
def test_replay_rejects_contract_or_environment_change_before_pool(digest_field):
    pool = CapturingPool(_result_wxf())
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    changed = manifest.model_dump(mode="json")
    changed["contracts"][digest_field] = "0" * 64
    changed["manifest_hash"] = manifest_hash(changed)
    outcome = worker.execute(ExecutionManifest.model_validate(changed))
    assert outcome.execution_status == "not_executed"
    assert outcome.error.code == "replay_incompatible"
    mismatched = StandaloneWorker(
        REGISTRY, environment=EngineEnvironment(engine_version="other", system_id="Linux-x86-64"),
        pool=pool,
    ).execute(manifest)
    assert mismatched.error.code == "replay_incompatible"
    wrong_platform = StandaloneWorker(
        REGISTRY, environment=EngineEnvironment(engine_version=ENV.engine_version, system_id="other"),
        pool=pool,
    ).execute(manifest)
    assert wrong_platform.error.code == "replay_incompatible"
    assert pool.calls == []


def test_manifest_can_be_saved_loaded_and_executed_in_fresh_worker(tmp_path):
    first = StandaloneWorker(REGISTRY, environment=ENV)
    manifest = first.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    destination = tmp_path / "manifest.json"
    save_manifest(destination, manifest)
    restored = load_manifest(destination)
    assert restored == manifest
    pool = CapturingPool(_result_wxf())
    later = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    outcome = later.execute(restored)
    assert outcome.execution_status == "succeeded"
    assert len(pool.calls) == 1
    assert restored == manifest


def test_manifest_loader_rejects_duplicate_keys(tmp_path):
    destination = tmp_path / "manifest.json"
    destination.write_text('{"manifest_hash":"a","manifest_hash":"b"}')
    try:
        load_manifest(destination)
    except ValueError as exc:
        assert "duplicate" in str(exc)
    else:
        raise AssertionError("duplicate key was accepted")


def test_unknown_object_archives_only_its_own_wxf_not_the_transport_envelope():
    raw = _result_wxf()
    # Replace the known port value while keeping the controlled transport shape.
    object_result = wl.HoldComplete(wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
            wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
            wl.Rule("value", wl.Root(2, 3)),
            wl.Rule("series_semantics", wl.Null),
            wl.Rule("generated_conditions", wl.List()),
        )))),
        wl.Rule("checks", wl.List()),
        wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
    ))
    pool = CapturingPool(export(object_result, target_format="wxf"))
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest)
    stored = __import__("base64").b64decode(outcome.outputs["result"].raw_wxf_base64)
    assert stored != raw
    assert symbol_full(read_wxf(stored).head) == "System`Root"


def test_dynamic_generated_parameter_mapping_is_returned_without_changing_manifest():
    pool = CapturingPool(b"")
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=pool)
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    generated = WLSymbol(manifest.scope + "G`g")(1)
    envelope = wl.HoldComplete(wl.Association(
        wl.Rule("execution", "succeeded"), wl.Rule("solver", "computed"),
        wl.Rule("ports", wl.Association(wl.Rule("result", wl.Association(
            wl.Rule("kind", "expression"), wl.Rule("relation", "equivalent"),
            wl.Rule("value", generated), wl.Rule("series_semantics", wl.Null),
            wl.Rule("generated_conditions", wl.List()),
        )))),
        wl.Rule("checks", wl.List()),
        wl.Rule("conditions", wl.Association(wl.Rule("generated", "satisfiable"))),
    ))
    pool.result = export(envelope, target_format="wxf")
    outcome = worker.execute(manifest)
    assert outcome.outputs["result"].payload == {"branch_param": "g_1"}
    assert outcome.outputs["result"].symbol_map["G:g_1"] == manifest.scope + "G`g[1]"
    assert "G:g_1" not in manifest.symbol_map


@pytest.mark.parametrize("code,status", [
    ("queue_full", "not_executed"), ("queue_timeout", "not_executed"),
    ("pool_unavailable", "not_executed"), ("execution_timeout", "timed_out"),
    ("output_limit_exceeded", "resource_exceeded"), ("cancelled", "cancelled"),
    ("protocol_error", "engine_failed"),
])
def test_pool_faults_preserve_stable_error_codes(code, status):
    class FailingPool:
        def evaluate(self, payload, **options):
            raise PoolFault(code)

    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=FailingPool())
    manifest = worker.prepare(adapt_public_request(_request(), request_id="req-1")).manifest
    outcome = worker.execute(manifest)
    assert outcome.execution_status == status
    assert outcome.error.code == code
    assert outcome.outputs == {}
