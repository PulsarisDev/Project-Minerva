import os
import uuid

import pytest

from minerva.harness import Harness, HarnessError

pytestmark = pytest.mark.postgres

DSN = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://minerva:minerva@127.0.0.1:5432/minerva_test",
)


@pytest.fixture
def harness():
    schema = f"t_{uuid.uuid4().hex[:12]}"
    store = Harness(DSN, schema=schema)
    store.init_schema()
    try:
        yield store
    finally:
        store.drop_schema()


def _symbols():
    return {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}}


def test_context_revision_is_immutable_and_uses_compare_and_swap(harness: Harness):
    session = harness.create_session()
    first = harness.create_context_revision(
        session,
        expected_revision=0,
        symbols=_symbols(),
        shared_assumptions=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    assert first == 1
    harness.create_context_revision(session, expected_revision=1, symbols=_symbols(), shared_assumptions=[])
    with pytest.raises(HarnessError, match="conflict"):
        harness.create_context_revision(session, expected_revision=1, symbols=_symbols(), shared_assumptions=[])
    assert harness.context_at(session, 1)["assumptions"][0]["call"] == "gt"
    assert harness.current_revision(session) == 2


def test_register_record_assigns_input_definition_and_rejects_forged_status(harness: Harness):
    session = harness.create_session()
    harness.create_context_revision(session, expected_revision=0, symbols=_symbols(), shared_assumptions=[])
    record = harness.register_record(
        session,
        context_revision=1,
        kind="expression",
        payload={"value": {"sym": "sym_x"}},
        validity=[{"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}],
    )
    assert record.acceptance_basis == "input_definition"
    assert record.acceptance_status == "accepted"
    assert record.validity[0]["call"] == "gt"
    with pytest.raises(TypeError):
        harness.register_record(
            session,
            context_revision=1,
            kind="expression",
            payload={"value": {"sym": "sym_x"}},
            acceptance_basis="verification_passed",
        )
    plain = harness.register_record(session, context_revision=1, kind="expression", payload={"value": {"int": "1"}})
    with pytest.raises(HarnessError, match="define a declared sym_ symbol"):
        harness.register_record(
            session,
            context_revision=1,
            kind="function",
            payload={"parameters": [{"id": "u", "type": "scalar"}], "body": {"param": "u"}},
            reconstruction_dependencies=[plain.record_id],
        )
    with pytest.raises(HarnessError, match="analytic"):
        harness.register_record(
            session,
            context_revision=1,
            kind="series",
            payload={"series_semantics": "analytic_taylor", "point": {"int": "0"}, "variable": "sym_x"},
        )


def test_function_registration_extracts_symbols_and_rejects_raw_code(harness: Harness):
    session = harness.create_session()
    symbols = {**_symbols(), "sym_delta": {"display_name": "delta", "kind": "scalar", "domain": "reals"}}
    harness.create_context_revision(session, expected_revision=0, symbols=symbols, shared_assumptions=[])
    record = harness.register_record(
        session,
        context_revision=1,
        kind="function",
        payload={
            "parameters": [{"id": "u", "type": "scalar"}],
            "body": {"call": "add", "args": [{"param": "u"}, {"sym": "sym_delta"}]},
        },
    )
    assert record.payload["free_symbols"] == ["sym_delta"]
    with pytest.raises(Exception):
        harness.register_record(
            session,
            context_revision=1,
            kind="function",
            payload={"parameters": [{"id": "u", "type": "scalar"}], "body": {"call": "Run", "args": [{"param": "u"}]}},
        )


def test_premise_role_blocks_unaccepted_records_but_verification_role_can_read_them(harness: Harness):
    session = harness.create_session()
    started = harness.begin_task(
        session,
        "task-1",
        request_hash="abc",
        canonicalization_version="minerva.jcs/1",
        defaults_version="minerva.defaults/2",
        context_revision=None,
        manifest={"content_hash": "abc"},
    )
    harness.finish_task(
        session,
        "task-1",
        attempt_id=started["attempt_id"],
        execution_status="succeeded",
        solver_outcome="computed",
        output_commit_status="committed",
        result={"execution_status": "succeeded"},
        records=[
            {
                "record_id": "rec-bad",
                "kind": "expression",
                "type_spec": {},
                "payload": {"value": {"sym": "sym_x"}},
                "payload_wxf": None,
                "payload_hash": "p",
                "content_hash": "r",
                "validity": [],
                "relation": "equivalent",
                "series_semantics": None,
                "acceptance_status": "needs_review",
                "acceptance_basis": "verification_passed",
                "manifest_id": started["manifest_id"],
                "check_ids": [],
            }
        ],
    )
    with pytest.raises(HarnessError, match="not accepted"):
        harness.read_record(session, "rec-bad", role="premise")
    assert harness.read_record(session, "rec-bad", role="verification_subject").acceptance_status == "needs_review"


def test_retry_creates_an_attempt_only_when_requested(harness: Harness):
    session = harness.create_session()
    started = harness.begin_task(
        session,
        "task-fail",
        request_hash="same",
        canonicalization_version="minerva.jcs/1",
        defaults_version="minerva.defaults/2",
        context_revision=None,
        manifest={"content_hash": "same"},
    )
    harness.finish_task(
        session,
        "task-fail",
        attempt_id=started["attempt_id"],
        execution_status="timed_out",
        solver_outcome=None,
        output_commit_status="not_committed",
        result={"execution_status": "timed_out", "output_commit_status": "not_committed"},
    )
    assert harness.count_attempts(session, "task-fail") == 1
    retried = harness.start_retry(session, "task-fail")
    assert retried["manifest"]["content_hash"] == "same"
    assert harness.count_attempts(session, "task-fail") == 2


def test_a_second_output_commit_is_rejected(harness: Harness):
    session = harness.create_session()
    started = harness.begin_task(
        session,
        "task-once",
        request_hash="same",
        canonicalization_version="minerva.jcs/1",
        defaults_version="minerva.defaults/2",
        context_revision=None,
        manifest={"content_hash": "same"},
    )
    record = {
        "record_id": "rec-1",
        "kind": "expression",
        "type_spec": {},
        "payload": {"value": {"int": "1"}},
        "payload_hash": "p",
        "content_hash": "r",
        "validity": [],
        "acceptance_status": "accepted",
        "acceptance_basis": "verification_passed",
        "manifest_id": started["manifest_id"],
    }
    harness.finish_task(
        session,
        "task-once",
        attempt_id=started["attempt_id"],
        execution_status="succeeded",
        solver_outcome="computed",
        output_commit_status="committed",
        result={"ok": True},
        records=[record],
    )
    with pytest.raises(HarnessError, match="already committed"):
        harness.finish_task(
            session,
            "task-once",
            attempt_id=started["attempt_id"],
            execution_status="succeeded",
            solver_outcome="computed",
            output_commit_status="committed",
            result={"ok": True},
            records=[{**record, "record_id": "rec-2", "content_hash": "r2"}],
        )


def test_sessions_cannot_read_each_others_records(harness: Harness):
    first = harness.create_session()
    second = harness.create_session()
    harness.create_context_revision(first, expected_revision=0, symbols=_symbols(), shared_assumptions=[])
    record = harness.register_record(first, context_revision=1, kind="expression", payload={"value": {"int": "42"}})
    with pytest.raises(HarnessError, match="isolation"):
        harness.read_record(second, record.record_id)
