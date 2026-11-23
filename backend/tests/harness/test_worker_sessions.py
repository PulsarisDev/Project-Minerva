import json
import os
import uuid

import pytest

from minerva.harness import Harness, HarnessError
from minerva.runtime.pool import PoolError
from minerva.registry import load_registry
from minerva.worker import Worker
from pathlib import Path

pytestmark = pytest.mark.postgres

DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test",
)
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")


class ScriptedRuntime:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.codes: list[str] = []

    def evaluate(self, code: str, wall_clock_sec: int, max_output_bytes: int) -> dict:
        self.codes.append(code)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"status": "ok", "output": json.dumps(item)}


@pytest.fixture
def harness():
    schema = f"t_{uuid.uuid4().hex[:12]}"
    store = Harness(DSN, schema=schema)
    store.init_schema()
    try:
        yield store
    finally:
        store.drop_schema()


def test_verified_record_can_be_referenced_by_the_next_task(harness: Harness):
    runtime = ScriptedRuntime(
        [
            {"status": "verified", "value": "x^2"},
            {"status": "verified", "value": "2*x"},
        ]
    )
    worker = Worker(REGISTRY, harness, runtime)
    session = harness.create_session()
    harness.set_assumptions(session, [{"head": "Greater", "args": ["m", 0]}])
    first = worker.run(
        {
            "operator": "simplify",
            "session_id": session,
            "inputs": {"expr": {"head": "Power", "args": ["x", 2]}},
            "save_as": "r1",
        }
    )
    assert first["status"] == "verified"
    second = worker.run(
        {
            "operator": "differentiate",
            "session_id": session,
            "inputs": {"expr": {"ref": "r1"}, "var": "x"},
            "save_as": "r2",
        }
    )
    assert second["status"] == "verified"
    assert "x^2" in runtime.codes[1]
    assert "Greater[m, 0]" in runtime.codes[1]
    assert harness.resolve(session, "r2", require_verified=True).validity[0]["head"] == "Greater"


def test_budget_or_kernel_failure_does_not_commit_or_erase_prior_records(harness: Harness):
    runtime = ScriptedRuntime(
        [
            {"status": "verified", "value": "x"},
            PoolError("kernel exited"),
        ]
    )
    worker = Worker(REGISTRY, harness, runtime)
    session = harness.create_session()
    worker.run(
        {"operator": "simplify", "session_id": session, "inputs": {"expr": "x"}, "save_as": "kept"}
    )
    failed = worker.run(
        {"operator": "simplify", "session_id": session, "inputs": {"expr": "y"}, "save_as": "lost"}
    )
    assert failed["status"] == "failed"
    assert harness.resolve(session, "kept", require_verified=True).payload["wolfram"] == "x"
    with pytest.raises(HarnessError, match="isolation"):
        harness.resolve(session, "lost")


def test_unverified_record_cannot_feed_the_next_task(harness: Harness):
    runtime = ScriptedRuntime([{"status": "failed", "value": "Indeterminate"}])
    worker = Worker(REGISTRY, harness, runtime)
    session = harness.create_session()
    worker.run(
        {"operator": "simplify", "session_id": session, "inputs": {"expr": "x"}, "save_as": "bad"}
    )
    with pytest.raises(HarnessError, match="not verified"):
        worker.run(
            {
                "operator": "simplify",
                "session_id": session,
                "inputs": {"expr": {"ref": "bad"}},
                "save_as": "next",
            }
        )
