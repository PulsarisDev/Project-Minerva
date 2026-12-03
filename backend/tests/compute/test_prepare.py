import base64
from pathlib import Path

from minerva.compute.adapters import adapt_public_request
from minerva.compute.canonical import manifest_hash
from minerva.compute.models import EngineEnvironment
from minerva.registry import load_registry
from minerva.worker.standalone import StandaloneWorker


REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
ENVIRONMENT = EngineEnvironment(engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)", system_id="Linux-x86-64")


def request(**changes):
    raw = {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "algebra.simplify", "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "arguments": {"expression": {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }
    raw.update(changes)
    return raw


def test_prepare_is_database_and_runtime_independent_and_freezes_full_program():
    worker = StandaloneWorker(REGISTRY, environment=ENVIRONMENT)
    adapted = adapt_public_request(request(), request_id="req-1")
    result = worker.prepare(adapted)
    assert result.status == "ready"
    manifest = result.manifest
    assert manifest.manifest_hash == manifest_hash(manifest)
    assert base64.b64decode(manifest.program_wxf_base64).startswith(b"8:")
    assert manifest.scope.startswith("Minerva`Task")
    assert manifest.symbol_map["S:sym_x"].startswith(manifest.scope)
    assert manifest.environment == ENVIRONMENT


def test_prepare_never_calls_legacy_harness_or_runtime(monkeypatch):
    from minerva.harness.execution import run_task

    def forbidden(*args, **kwargs):
        raise AssertionError("prepare attempted an external call")

    class Pool:
        def evaluate(self, *args, **kwargs):
            raise AssertionError("prepare borrowed a kernel")

    monkeypatch.setattr("minerva.harness.execution.run_task", forbidden)
    prepared = StandaloneWorker(REGISTRY, environment=ENVIRONMENT, pool=Pool()).prepare(
        adapt_public_request(request(), request_id="req-1")
    )
    assert prepared.status == "ready"
    assert prepared.manifest.program_wxf_base64


def test_prepare_materializes_reconstruction_binding_without_session():
    raw = request(
        inputs={"expression": {"kind": "expression", "payload": {"input": "source"}, "reconstruction": ["source"]}},
        definitions={"source": {"kind": "expression", "payload": {"int": "1"}, "defines_symbol": "sym_x"}},
        arguments={"expression": {"input": "expression"}},
    )
    prepared = StandaloneWorker(REGISTRY, environment=ENVIRONMENT).prepare(adapt_public_request(raw, request_id="req-1"))
    assert prepared.status == "ready"
    assert prepared.manifest.execution_input.reconstruction["source"].defines_symbol == "sym_x"


def test_host_static_block_has_no_executable_manifest():
    adapted = adapt_public_request(request(assumptions=[{"const": "false"}]), request_id="req-1")
    prepared = StandaloneWorker(REGISTRY, environment=ENVIRONMENT).prepare(adapted)
    assert prepared.status == "precondition_blocked"
    assert prepared.manifest is None
    assert prepared.outcome.phase == "preparation"
