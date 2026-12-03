import os
import time
import uuid
from pathlib import Path

import pytest

from minerva.compute.models import EngineEnvironment
from minerva.harness import Harness
from minerva.harness.execution import TaskCaller
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import create_kernel_pool
from minerva.runtime.wolfram_kernel import WolframKernel
from minerva.worker.standalone import StandaloneWorker

pytestmark = [pytest.mark.integration, pytest.mark.postgres, pytest.mark.wolfram]

DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test")
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
SYMBOLS = {
    "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
    "sym_delta": {"display_name": "Delta", "kind": "scalar", "domain": "reals"},
}


@pytest.fixture
def worker():
    store = Harness(DSN, schema=f"t_{uuid.uuid4().hex[:12]}")
    store.init_schema()
    environment = EngineEnvironment(
        engine_version="15.0.0 for Linux x86 (64-bit) (May 26, 2026)",
        system_id="Linux-x86-64",
    )
    pool = create_kernel_pool(WolframKernel, size=1, environment=environment)
    pool.start()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and pool.health()["ready"] < 1:
        time.sleep(0.05)
    try:
        if pool.health()["ready"] < 1:
            raise RuntimeError(pool.health())
        standalone = StandaloneWorker(REGISTRY, environment=environment, pool=pool)
        yield TaskCaller(store, standalone), store
    finally:
        pool.close()
        store.drop_schema()


def test_protocol_scenarios(worker):
    runtime, store = worker
    session = store.create_session()
    store.create_context_revision(
        session,
        expected_revision=0,
        symbols=SYMBOLS,
        shared_assumptions=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    positive = {
        "ir_version": "minerva.task/2",
        "task_id": "simplify-sqrt",
        "session_id": session,
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": {"call": "sqrt", "args": [{"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}]}},
        "publish": {"ports": ["result"]},
    }
    source = store.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"value": {"sym": "sym_x"}},
        validity=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    blocked = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "substitute-negative",
            "session_id": session,
            "operator": {"id": "algebra.substitute", "version": "1"},
            "inputs": {"expression": {"record_id": source.record_id}},
            "arguments": {
                "expression": {"input": "expression"},
                "rules": [{"target_sym": "sym_x", "replacement": {"int": "-1"}}],
            },
            "publish": {"ports": ["result"]},
        }
    )
    assert blocked["execution_status"] == "precondition_blocked"
    first = runtime.run(positive)
    assert first["execution_status"] == "succeeded"
    store.create_context_revision(session, expected_revision=1, symbols=SYMBOLS, shared_assumptions=[])
    repeated = runtime.run(positive)
    assert store.count_attempts(session, "simplify-sqrt") == 1
    assert repeated["execution_status"] == "succeeded"
    assert store.context_at(session, 1)["assumptions"][0]["call"] == "gt"
    conflict = runtime.run({**positive, "arguments": {"expression": {"sym": "sym_x"}}})
    assert conflict["reason_code"] == "IDEMPOTENCY_CONFLICT"
    function = store.register_record(
        session,
        context_revision=1,
        kind="function",
        payload={"parameters": [{"id": "u", "type": "scalar"}], "body": {"call": "add", "args": [{"param": "u"}, {"sym": "sym_delta"}]}},
    )
    called = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "call-function",
            "session_id": session,
            "operator": {"id": "algebra.simplify", "version": "1"},
            "inputs": {"expression": {"record_id": function.record_id}},
            "arguments": {"expression": {"apply": {"func": {"input": "expression"}, "args": [{"int": "2"}]}}},
            "publish": {"ports": ["result"]},
        }
    )
    assert called["execution_status"] == "succeeded"
    series = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "series",
            "session_id": session,
            "operator": {"id": "calculus.series", "version": "1"},
            "arguments": {"expression": {"call": "exp", "args": [{"sym": "sym_x"}]}, "variable": "sym_x", "point": {"int": "0"}, "max_power": 2},
            "publish": {"ports": ["series"]},
        }
    )
    assert series["outputs"]["series"]["kind"] == "series"
    simplified = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "series-simplify",
            "session_id": session,
            "operator": {"id": "algebra.simplify", "version": "1"},
            "inputs": {"expression": {"record_id": series["outputs"]["series"]["record_id"]}},
            "arguments": {"expression": {"input": "expression"}},
            "publish": {"ports": ["result"]},
        }
    )
    assert simplified["execution_status"] == "succeeded", simplified
    simplified_record = store.read_record(session, simplified["outputs"]["result"]["record_id"], role="verification_subject")
    assert simplified_record.kind == "series"
    assert "remainder_order" in simplified_record.payload
    differentiated = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "series-diff",
            "session_id": session,
            "operator": {"id": "calculus.differentiate", "version": "1"},
            "inputs": {"expression": {"record_id": series["outputs"]["series"]["record_id"]}},
            "arguments": {"expression": {"input": "expression"}, "variable": "sym_x"},
            "publish": {"ports": ["derivative"]},
        }
    )
    assert differentiated["execution_status"] == "validation_failed"
    spectrum = runtime.run(
        {
            "ir_version": "minerva.task/2",
            "task_id": "spectrum",
            "session_id": session,
            "operator": {"id": "linalg.eigensystem", "version": "1"},
            "arguments": {"matrix": {"matrix": [[{"int": "2"}, {"int": "0"}], [{"int": "0"}, {"int": "2"}]]}},
            "publish": {"ports": ["eigensystem"]},
        }
    )
    stored = store.read_record(session, spectrum["outputs"]["eigensystem"]["record_id"], role="premise")
    assert stored.payload["ordering"] == "unordered"
    assert stored.payload["items"][0]["multiplicity"] == 2
