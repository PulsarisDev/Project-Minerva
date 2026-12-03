import base64
import json
import os
import uuid
from pathlib import Path

import pytest
from wolframclient.language.expression import WLSymbol
from wolframclient.serializers import export

from minerva.compute.models import EngineEnvironment
from minerva.harness import Harness, HarnessError
from minerva.harness.execution import retry_task, run_task
from minerva.registry import load_registry
from minerva.runtime.reuse_pool import PoolFault
from minerva.worker.standalone import StandaloneWorker

pytestmark = pytest.mark.postgres

DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test")
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "registry" / "operators.yaml")
ENV = EngineEnvironment(engine_version="session-test", system_id="test")


def _client(harness: Harness, runtime):
    worker = StandaloneWorker(REGISTRY, environment=ENV, pool=runtime)

    class Client:
        def run(self, payload: dict) -> dict:
            return run_task(harness, worker, payload)

        def retry(self, session_id: str, task_id: str) -> dict:
            return retry_task(harness, worker, session_id, task_id)

    client = Client()
    client.worker = worker
    return client


def system(name: str):
    return WLSymbol(f"System`{name}")


def envelope(status: str = "passed", execution: str = "succeeded", solver: str = "computed", generated: str = "satisfiable", evidence_kind: str | None = "symbolic", scope: str | None = None) -> dict:
    expression = system("Association")(
        system("Rule")("execution", execution),
        system("Rule")("solver", solver),
        system("Rule")(
            "ports",
            system("Association")(
                system("Rule")(
                    "result",
                    system("Association")(
                        system("Rule")("kind", "expression"),
                        system("Rule")("relation", "equivalent"),
                        system("Rule")("value", 2),
                    ),
                )
            ),
        ),
        system("Rule")("checks", system("List")(system("Association")(
            system("Rule")("status", status),
            *([system("Rule")("evidence_kind", evidence_kind)] if evidence_kind is not None else []),
            *([system("Rule")("scope", scope)] if scope is not None else []),
        ))),
        system("Rule")(
            "conditions",
            system("Association")(
                system("Rule")("consistency", "satisfiable"),
                system("Rule")("input_validity", "implied"),
                system("Rule")("generated", generated),
            ),
        ),
    )
    payload = export(system("HoldComplete")(expression), target_format="wxf")
    return {"status": "ok", "wxf_base64": base64.b64encode(payload).decode("ascii"), "engine_version": "test"}


class ScriptedRuntime:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls = 0
        self.payloads: list[bytes] = []

    def evaluate(self, payload, *, wall_time_ms, max_output_bytes, scope, validator, cancellation=None, diagnostic=None):
        del wall_time_ms, max_output_bytes, scope, cancellation, diagnostic
        self.calls += 1
        self.payloads.append(payload)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        raw = base64.b64decode(item["wxf_base64"])
        return {"wxf": raw, "parsed": validator(raw), "environment": ENV, "timings_ms": {}}


@pytest.fixture
def harness():
    store = Harness(DSN, schema=f"t_{uuid.uuid4().hex[:12]}")
    store.init_schema()
    try:
        yield store
    finally:
        store.drop_schema()


def _task(session: str, task_id: str, expression: dict | None = None) -> dict:
    return {
        "ir_version": "minerva.task/2",
        "task_id": task_id,
        "session_id": session,
        "operator": {"id": "algebra.simplify", "version": "1"},
        "arguments": {"expression": expression or {"sym": "sym_x"}},
        "publish": {"ports": ["result"]},
    }


def test_numeric_evidence_survives_a_later_symbolic_equivalence(harness: Harness):
    runtime = ScriptedRuntime([
        envelope(evidence_kind="numeric", scope="sampled"),
        envelope(evidence_kind="symbolic", scope="operator_relation"),
    ])
    worker = _client(harness, runtime)
    session = harness.create_session()
    symbols = {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}
    harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[])
    first = worker.run(_task(session, "numeric-source"))
    assert first["execution_status"] == "succeeded", first
    source = harness.read_record(session, first["outputs"]["result"]["record_id"])
    assert source.evidence is not None
    assert [(claim.evidence_kind, claim.scope) for claim in source.evidence.claims] == [
        ("numeric", "operator_relation"),
    ]
    assert first["checks"][0]["scope"] == "sampled"
    assert first["checks"][0]["evidence_kind"] == "numeric"
    second = worker.run(
        {
            **_task(session, "symbolic-follow"),
            "inputs": {"expression": {"record_id": source.record_id}},
            "arguments": {"expression": {"input": "expression"}},
        }
    )
    assert second["execution_status"] == "succeeded", second
    followed = harness.read_record(session, second["outputs"]["result"]["record_id"])
    assert followed.evidence is not None
    assert [(claim.evidence_kind, claim.scope) for claim in followed.evidence.claims] == [
        ("numeric", "operator_relation"),
        ("symbolic", "operator_relation"),
    ]


def test_failed_task_is_not_retried_by_a_duplicate_post(harness: Harness):
    runtime = ScriptedRuntime([PoolFault("kernel_failed")])
    worker = _client(harness, runtime)
    session = harness.create_session()
    harness.create_context_revision(session, expected_revision=0, symbols={"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}, shared_assumptions=[])
    first = worker.run(_task(session, "same"))
    assert first["execution_status"] == "engine_failed"
    assert harness.count_attempts(session, "same") == 1
    second = worker.run(_task(session, "same"))
    assert second["execution_status"] == "engine_failed"
    assert runtime.calls == 1
    assert harness.count_attempts(session, "same") == 1


def test_changed_task_id_payload_conflicts_and_unaccepted_records_stay_out_of_premises(harness: Harness):
    runtime = ScriptedRuntime([envelope(status="failed"), envelope()])
    worker = _client(harness, runtime)
    session = harness.create_session()
    symbols = {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}
    harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[])
    failed = worker.run(_task(session, "bad"))
    assert failed["outputs"]["result"]["acceptance_status"] == "rejected"
    record_id = failed["outputs"]["result"]["record_id"]
    blocked = worker.run(
        {
            **_task(session, "next"),
            "arguments": {"expression": {"input": "expression"}},
            "inputs": {"expression": {"record_id": record_id}},
        }
    )
    assert blocked["execution_status"] == "validation_failed"
    assert "not accepted" in blocked["reason_code"]
    conflict = worker.run(_task(session, "bad", {"sym": "sym_x", "unused": True}))
    assert conflict["reason_code"] == "IDEMPOTENCY_CONFLICT"


def test_explicit_retry_reuses_the_manifest(harness: Harness):
    runtime = ScriptedRuntime([PoolFault("execution_timeout"), envelope()])
    worker = _client(harness, runtime)
    session = harness.create_session()
    harness.create_context_revision(session, expected_revision=0, symbols={"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}, shared_assumptions=[])
    failed = worker.run(_task(session, "retry-me"))
    assert failed["execution_status"] == "timed_out"
    retried = worker.retry(session, "retry-me")
    assert retried["execution_status"] == "succeeded"
    assert harness.count_attempts(session, "retry-me") == 2
    assert json.loads(json.dumps(retried))["output_commit_status"] == "committed"


def _session(harness: Harness) -> str:
    session = harness.create_session()
    harness.create_context_revision(
        session,
        expected_revision=0,
        symbols={"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        shared_assumptions=[],
    )
    return session


def test_not_run_and_inconsistent_generated_conditions_do_not_count_as_accepted(harness: Harness):
    runtime = ScriptedRuntime([envelope(status="not_run"), envelope(generated="inconsistent")])
    worker = _client(harness, runtime)
    session = _session(harness)
    unchecked = worker.run(_task(session, "unchecked"))
    assert unchecked["outputs"]["result"]["acceptance_status"] == "needs_review"
    rejected = worker.run(_task(session, "false-condition"))
    assert rejected["outputs"]["result"]["acceptance_status"] == "rejected"
    for result in (unchecked, rejected):
        record_id = result["outputs"]["result"]["record_id"]
        with pytest.raises(HarnessError):
            harness.read_record(session, record_id, role="premise")
        assert harness.read_record(session, record_id, role="verification_subject").record_id == record_id


def test_missing_evidence_kind_is_not_stored_as_symbolic(harness: Harness):
    runtime = ScriptedRuntime([envelope(evidence_kind=None)])
    worker = _client(harness, runtime)
    session = _session(harness)
    result = worker.run(_task(session, "missing-evidence"))
    assert result["outputs"]["result"]["acceptance_status"] == "needs_review"
    assert result["checks"][0]["evidence_kind"] == "unspecified"


def test_unsolved_symbolic_result_is_not_committed(harness: Harness):
    runtime = ScriptedRuntime([envelope(solver="no_symbolic_solution_found")])
    worker = _client(harness, runtime)
    session = _session(harness)
    result = worker.run(_task(session, "unsolved"))
    assert result["execution_status"] == "succeeded"
    assert result["solver_outcome"] == "no_symbolic_solution_found"
    assert result["output_commit_status"] == "not_committed"
    assert result["outputs"] == {}
    stored = harness.find_task(session, "unsolved")
    assert stored["output_commit_status"] == "not_committed"
    assert stored["solver_outcome"] == "no_symbolic_solution_found"


def test_provenance_edge_is_stored_for_an_input_record(harness: Harness):
    runtime = ScriptedRuntime([envelope()])
    worker = _client(harness, runtime)
    session = _session(harness)
    source = harness.register_record(session, context_revision=1, kind="expression", payload={"value": {"sym": "sym_x"}})
    result = worker.run(
        {
            **_task(session, "uses-input"),
            "inputs": {"expression": {"record_id": source.record_id}},
            "arguments": {"expression": {"input": "expression"}},
        }
    )
    record_id = result["outputs"]["result"]["record_id"]
    assert harness.dependencies(record_id) == [{"record_id": source.record_id, "kind": "provenance"}]
    subjects = harness.subjects(result["checks"][0]["check_id"])
    assert {item["role"] for item in subjects} == {"premise", "result"}
    assert any(item["record_id"] == source.record_id and item["role"] == "premise" for item in subjects)


def test_local_assumptions_stay_on_the_task_and_out_of_the_shared_context(harness: Harness):
    runtime = ScriptedRuntime([envelope(), envelope()])
    worker = _client(harness, runtime)
    session = _session(harness)
    local = {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}
    first = worker.run({**_task(session, "local"), "context": {"revision": 1, "local_assumptions": [local]}})
    assert harness.current_revision(session) == 1
    assert harness.context_at(session, 1)["assumptions"] == []
    stored = harness.read_record(session, first["outputs"]["result"]["record_id"], role="premise")
    assert stored.validity == [local]
    second = worker.run(_task(session, "later"))
    later = harness.read_record(session, second["outputs"]["result"]["record_id"], role="premise")
    assert later.validity == []


def test_shared_assumptions_stay_on_the_record_after_the_context_moves_on(harness: Harness):
    runtime = ScriptedRuntime([envelope()])
    worker = _client(harness, runtime)
    session = harness.create_session()
    symbols = {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}
    shared = {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}
    harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[shared])
    result = worker.run({**_task(session, "shared"), "context": {"revision": 1}})
    stored = harness.read_record(session, result["outputs"]["result"]["record_id"], role="premise")
    assert stored.validity == [shared]
    harness.create_context_revision(session, expected_revision=1, symbols=symbols, shared_assumptions=[])
    assert harness.read_record(session, stored.record_id, role="premise").validity == [shared]
    assert harness.context_at(session, 1)["assumptions"] == [shared]
    assert harness.context_at(session, 2)["assumptions"] == []


def test_narrow_scope_blocks_inputs_that_cannot_hold_together(harness: Harness):
    runtime = ScriptedRuntime([envelope()])
    worker = _client(harness, runtime)
    session = _session(harness)
    positive = harness.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"value": {"sym": "sym_x"}},
        validity=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    negative = harness.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"value": {"sym": "sym_x"}},
        validity=[{"call": "lt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    result = worker.run(
        {
            **_task(session, "joint"),
            "policies": {"input_validity": "narrow_scope"},
            "inputs": {"left": {"record_id": positive.record_id}, "right": {"record_id": negative.record_id}},
            "arguments": {"expression": {"call": "add", "args": [{"input": "left"}, {"input": "right"}]}},
        }
    )
    assert result["execution_status"] == "precondition_blocked"
    assert runtime.calls == 0


def test_reconstruction_is_loaded_into_the_program_and_provenance_is_not(harness: Harness):
    from minerva.ir.wxf_reader import WLBigInteger, WLFunction, WLSymbol, read_wxf, symbol_full

    runtime = ScriptedRuntime([envelope(), envelope()])
    worker = _client(harness, runtime)
    session = harness.create_session()
    symbols = {
        "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
        "sym_k": {"display_name": "k", "kind": "scalar", "domain": "reals"},
    }
    harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[])
    marker = "1" + "0" * 24
    source = harness.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"defines": "sym_k", "value": {"int": marker}},
    )
    function = harness.register_record(
        session,
        context_revision=1,
        kind="function",
        payload={"parameters": [{"id": "u", "type": "scalar"}], "body": {"call": "add", "args": [{"param": "u"}, {"sym": "sym_k"}]}},
        reconstruction_dependencies=[source.record_id],
    )
    first = worker.run(
        {
            **_task(session, "rebuild"),
            "inputs": {"expression": {"record_id": function.record_id}},
            "arguments": {"expression": {"apply": {"func": {"input": "expression"}, "args": [{"int": "2"}]}}},
        }
    )
    assert first["execution_status"] == "succeeded", first
    nodes: list[object] = []

    def walk(node: object) -> None:
        nodes.append(node)
        if isinstance(node, WLFunction):
            walk(node.head)
            for arg in node.args:
                walk(arg)

    walk(read_wxf(runtime.payloads[0]))
    bindings = [
        node
        for node in nodes
        if isinstance(node, WLFunction)
        and symbol_full(node.head) == "System`Set"
        and node.args
        and isinstance(node.args[0], WLSymbol)
        and "`S`" in node.args[0].full
    ]
    assert bindings
    bound = bindings[0].args[0].full
    assert sum(isinstance(node, WLSymbol) and node.full == bound for node in nodes) >= 2
    assert any(isinstance(node, WLBigInteger) and node.text == marker for node in nodes)
    second = worker.run(
        {
            **_task(session, "later-use"),
            "inputs": {"expression": {"record_id": first["outputs"]["result"]["record_id"]}},
            "arguments": {"expression": {"input": "expression"}},
        }
    )
    assert second["execution_status"] == "succeeded", second
    assert marker.encode() not in runtime.payloads[1]


def test_unmapped_object_is_archived_as_bytes_and_cannot_be_a_premise(harness: Harness):
    expression = system("Association")(
        system("Rule")("execution", "succeeded"),
        system("Rule")("solver", "computed"),
        system("Rule")(
            "ports",
            system("Association")(
                system("Rule")(
                    "result",
                    system("Association")(
                        system("Rule")("kind", "expression"),
                        system("Rule")("relation", "equivalent"),
                        system("Rule")("value", WLSymbol("System`Root")(1)),
                    ),
                )
            ),
        ),
        system("Rule")("checks", system("List")(system("Association")(
            system("Rule")("status", "passed"),
            system("Rule")("evidence_kind", "symbolic"),
        ))),
        system("Rule")(
            "conditions",
            system("Association")(
                system("Rule")("consistency", "satisfiable"),
                system("Rule")("input_validity", "implied"),
                system("Rule")("generated", "satisfiable"),
            ),
        ),
    )
    raw = export(system("HoldComplete")(expression), target_format="wxf")
    runtime = ScriptedRuntime([{"status": "ok", "wxf_base64": base64.b64encode(raw).decode("ascii"), "engine_version": "test"}, envelope()])
    worker = _client(harness, runtime)
    session = _session(harness)
    archived = worker.run(_task(session, "root"))
    assert archived["execution_status"] == "succeeded", archived
    record = harness.read_record(session, archived["outputs"]["result"]["record_id"], role="premise")
    assert record.kind == "engine_object"
    assert record.payload_wxf is not None and record.payload_wxf != raw
    assert record.payload["unmapped_heads"] == ["System`Root"]
    blocked = worker.run(
        {
            **_task(session, "reuse-root"),
            "inputs": {"expression": {"record_id": record.record_id}},
            "arguments": {"expression": {"input": "expression"}},
        }
    )
    assert blocked["execution_status"] == "validation_failed"
    assert "adapter" in blocked["reason_code"]
    assert runtime.calls == 1


def test_kernel_evaluation_holds_no_database_transaction(harness: Harness, monkeypatch):
    import psycopg

    active = {"n": 0}
    connect = psycopg.connect

    def tracking(*args, **kwargs):
        connection = connect(*args, **kwargs)
        active["n"] += 1
        close = connection.close

        def wrapped_close():
            active["n"] -= 1
            return close()

        connection.close = wrapped_close
        return connection

    monkeypatch.setattr(psycopg, "connect", tracking)
    runtime = ScriptedRuntime([envelope()])
    client = _client(harness, runtime)
    seen = {}
    original = client.worker.pool.evaluate

    def evaluate(*args, **kwargs):
        seen["open"] = active["n"]
        return original(*args, **kwargs)

    client.worker.pool.evaluate = evaluate
    result = client.run(_task(_session(harness), "outside"))
    assert result["execution_status"] == "succeeded"
    assert seen["open"] == 0
