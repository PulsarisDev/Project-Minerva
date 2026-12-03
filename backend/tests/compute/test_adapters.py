import copy

import pytest

from minerva.compute.adapters import InputAdaptationError, adapt_public_request, adapt_trusted_request
from minerva.compute.canonical import compute_request_hash
from minerva.compute.numeric_policy import UnsupportedConfiguration


def public_request():
    return {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "inputs": {"expression": {"kind": "expression", "payload": {"input": "source"}, "reconstruction": ["source"]}},
        "definitions": {"source": {"kind": "expression", "payload": {"int": "1"}, "defines_symbol": "sym_x"}},
        "arguments": {"expression": {"input": "expression"}},
        "publish": {"ports": ["result"]},
    }


def test_public_definition_builds_local_bounded_closure_without_db():
    adapted = adapt_public_request(public_request(), request_id="req-1")
    assert adapted.schema_version == "minerva.execution-input/1"
    assert adapted.request_hash == compute_request_hash(public_request())
    assert adapted.correlation.request_id == "req-1"
    assert adapted.inputs["expression"].origin == "input_definition"
    assert adapted.inputs["expression"].role == "premise"
    assert adapted.inputs["expression"].reconstruction[0].object_id == adapted.reconstruction["source"].object_id
    assert adapted.reconstruction["source"].payload == {"int": "1"}
    assert adapted.reconstruction["source"].defines_symbol == "sym_x"
    assert adapted.inputs["expression"].evidence is None
    assert adapted.inputs["expression"].object_id != adapted.reconstruction["source"].object_id


@pytest.mark.parametrize("value", [None, 512])
def test_explicit_memory_limit_is_reported_as_unsupported_configuration(value):
    request = public_request()
    request["limits"] = {"memory_mb": value}
    with pytest.raises(UnsupportedConfiguration, match="memory_mb"):
        adapt_public_request(request)


@pytest.mark.parametrize("value", [None, 512])
def test_trusted_explicit_memory_limit_is_reported_as_unsupported_configuration(value):
    request = {
        "ir_version": "minerva.task/2", "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"int": "1"}}, "publish": {"ports": ["result"]},
        "limits": {"memory_mb": value},
    }
    with pytest.raises(UnsupportedConfiguration, match="memory_mb"):
        adapt_trusted_request(request, {})


def test_definition_id_cannot_collide_with_internal_slot_identity():
    request = public_request()
    request["definitions"]["input:expression"] = {"kind": "expression", "payload": {"int": "9"}, "defines_symbol": "sym_x"}
    request["inputs"]["expression"]["reconstruction"] = ["input:expression"]
    request["inputs"]["expression"]["payload"] = {"input": "input:expression"}
    adapted = adapt_public_request(request, request_id="req-1")
    assert adapted.inputs["expression"].object_id != adapted.reconstruction["input:expression"].object_id


def test_python_public_adapter_has_its_own_request_size_bound():
    request = public_request()
    request["definitions"]["unused"] = {"kind": "expression", "payload": {"int": "1"}, "type": {"note": "x" * 1_100_000}}
    with pytest.raises(InputAdaptationError, match="byte limit"):
        adapt_public_request(request, request_id="req-1")


def test_formal_series_definition_is_allowed_but_analytic_guarantee_is_not_self_declared():
    request = public_request()
    request["inputs"]["expression"] = {
        "kind": "series", "series_semantics": "formal_power_series",
        "payload": {
            "variable": "sym_x", "point": {"int": "0"},
            "series_semantics": "formal_power_series", "order": 2,
            "terms": [{"power": {"int": "0"}, "coefficient": {"int": "1"}}],
            "remainder_order": 3,
        },
    }
    assert adapt_public_request(request, request_id="req-1").inputs["expression"].series_semantics == "formal_power_series"
    request["inputs"]["expression"]["series_semantics"] = "analytic_taylor"
    request["inputs"]["expression"]["payload"]["series_semantics"] = "analytic_taylor"
    with pytest.raises(InputAdaptationError, match="guarantee"):
        adapt_public_request(request, request_id="req-1")


@pytest.mark.parametrize("mutate", [
    lambda r: r["inputs"]["expression"].update(reconstruction=["missing"]),
    lambda r: r["definitions"]["source"].update(reconstruction=["source"]),
    lambda r: r["inputs"]["expression"].update(accepted=True),
    lambda r: r["inputs"]["expression"].update(raw_wxf_base64="ODo="),
    lambda r: r["inputs"]["expression"].update(role="verification_subject"),
    lambda r: r["inputs"]["expression"].update(evidence={"basis": "symbolic"}),
])
def test_public_adapter_rejects_untrusted_or_broken_definitions(mutate):
    request = copy.deepcopy(public_request())
    mutate(request)
    with pytest.raises(InputAdaptationError):
        adapt_public_request(request, request_id="req-1")


def test_reconstruction_binding_is_required_declared_and_unique():
    request = public_request()
    del request["definitions"]["source"]["defines_symbol"]
    with pytest.raises(InputAdaptationError, match="defines_symbol"):
        adapt_public_request(request, request_id="req-1")
    request["definitions"]["source"]["defines_symbol"] = "sym_missing"
    with pytest.raises(InputAdaptationError, match="declared"):
        adapt_public_request(request, request_id="req-1")
    request["definitions"]["source"]["defines_symbol"] = "sym_x"
    request["definitions"]["second"] = {"kind": "expression", "payload": {"int": "2"}, "defines_symbol": "sym_x"}
    request["inputs"]["expression"]["reconstruction"].append("second")
    with pytest.raises(InputAdaptationError, match="duplicate"):
        adapt_public_request(request, request_id="req-1")


def test_trusted_adapter_rejects_wrong_read_role_and_forged_acceptance():
    request = {
        "ir_version": "minerva.task/2",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"input": "expression"}},
        "inputs": {"expression": {"record_id": "rec-1"}},
        "publish": {"ports": ["result"]},
    }
    record = {
        "object_id": "rec-1", "record_hash": "a" * 64, "payload_hash": "b" * 64,
        "kind": "expression", "type": {}, "payload": {"int": "1"}, "validity": [],
        "relation": None, "series_semantics": None, "role": "verification_subject",
        "origin": "verified_record", "symbol_map": {}, "reconstruction": [],
        "provenance": {}, "evidence": None, "raw_wxf_base64": None, "defines_symbol": None,
    }
    with pytest.raises(InputAdaptationError, match="role"):
        adapt_trusted_request(request, {"expression": record}, request_id="req-1")
    record["role"] = "premise"
    record["evidence"] = {"basis": "symbolic", "acceptance_status": "accepted", "policy_version": "minerva.acceptance/1", "claims": [], "check_refs": []}
    with pytest.raises(InputAdaptationError, match="evidence"):
        adapt_trusted_request(request, {"expression": record}, request_id="req-1")


def test_trusted_adapter_requires_a_complete_matching_reconstruction_closure():
    request = {
        "ir_version": "minerva.task/2", "operator": {"id": "algebra.simplify", "version": "1"},
        "context": {"symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}},
        "arguments": {"expression": {"input": "expression"}},
        "inputs": {"expression": {"record_id": "rec-1"}}, "publish": {"ports": ["result"]},
    }
    dependency = {
        "object_id": "rec-dep", "record_hash": "c" * 64, "payload_hash": "d" * 64,
        "kind": "expression", "type": {}, "payload": {"int": "1"}, "validity": [],
        "relation": None, "series_semantics": None, "role": "premise",
        "origin": "verified_record", "symbol_map": {}, "reconstruction": [],
        "provenance": {}, "evidence": None, "raw_wxf_base64": None, "defines_symbol": "sym_x",
    }
    record = {**dependency, "object_id": "rec-1", "record_hash": "a" * 64, "defines_symbol": None,
              "reconstruction": [{"object_id": "rec-dep", "record_hash": "c" * 64}]}
    with pytest.raises(InputAdaptationError, match="missing reconstruction"):
        adapt_trusted_request(request, {"expression": record}, request_id="req-1")
    adapted = adapt_trusted_request(request, {"expression": record},
                                    reconstruction_records={"rec-dep": dependency}, request_id="req-1")
    assert adapted.reconstruction["rec-dep"].object_id == "rec-dep"
    mismatch = {**dependency, "record_hash": "e" * 64}
    with pytest.raises(InputAdaptationError, match="hash"):
        adapt_trusted_request(request, {"expression": record},
                              reconstruction_records={"rec-dep": mismatch}, request_id="req-1")
