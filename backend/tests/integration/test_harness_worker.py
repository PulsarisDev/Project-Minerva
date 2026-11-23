import os
import uuid
from pathlib import Path

import pytest

from minerva.harness import Harness, HarnessError
from minerva.registry import load_registry
from minerva.runtime.client import HttpKernelRuntime
from minerva.worker import Worker

pytestmark = [pytest.mark.integration, pytest.mark.postgres, pytest.mark.wolfram]

DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test",
)
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")


@pytest.fixture
def worker():
    store = Harness(DSN, schema=f"t_{uuid.uuid4().hex[:12]}")
    store.init_schema()
    try:
        yield Worker(
            REGISTRY,
            store,
            HttpKernelRuntime(os.environ.get("WOLFRAM_POOL_URL", "http://127.0.0.1:8088")),
        ), store
    finally:
        store.drop_schema()


def test_a_later_task_reads_the_wolfram_result_stored_by_the_harness(worker):
    runtime, store = worker
    session = store.create_session()
    store.set_assumptions(session, [{"head": "Greater", "args": ["m", 0]}])
    first = runtime.run(
        {
            "operator": "simplify",
            "session_id": session,
            "inputs": {"expr": {"head": "Power", "args": ["x", 2]}},
            "save_as": "r1",
        }
    )
    assert first["status"] == "verified"
    second = runtime.run(
        {
            "operator": "differentiate",
            "session_id": session,
            "inputs": {"expr": {"ref": "r1"}, "var": "x"},
            "save_as": "r2",
        }
    )
    assert second["status"] == "verified"
    assert second["value"] == "2*x"
    stored = store.resolve(session, "r2", require_verified=True)
    assert stored.payload["wolfram"] == "2*x"
    assert stored.validity[0]["head"] == "Greater"


def test_a_real_result_stays_inside_its_session(worker):
    runtime, store = worker
    first = store.create_session()
    second = store.create_session()
    runtime.run(
        {
            "operator": "simplify",
            "session_id": first,
            "inputs": {"expr": "x"},
            "save_as": "only-here",
        }
    )
    with pytest.raises(HarnessError, match="isolation"):
        store.resolve(second, "only-here")
