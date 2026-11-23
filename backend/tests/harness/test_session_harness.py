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


def test_committed_record_keeps_its_validity_conditions(harness: Harness):
    session = harness.create_session()
    harness.commit_record(
        session,
        ref="r1",
        kind="expression",
        payload={"wolfram": "x^2"},
        status="verified",
        validity=[{"head": "Greater", "args": ["m", 0]}],
        provenance={"operator": "simplify"},
    )
    loaded = harness.resolve(session, "r1", require_verified=True)
    assert loaded.payload["wolfram"] == "x^2"
    assert loaded.validity == [{"head": "Greater", "args": ["m", 0]}]
    assert loaded.provenance["operator"] == "simplify"


def test_new_version_does_not_change_the_old_reference(harness: Harness):
    session = harness.create_session()
    harness.commit_record(
        session,
        ref="a@v1",
        kind="assumption_set",
        payload={"assumptions": ["m > 0"]},
        status="verified",
        validity=[],
        provenance={},
    )
    harness.commit_record(
        session,
        ref="a@v2",
        kind="assumption_set",
        payload={"assumptions": ["m > 0", "hbar > 0"]},
        status="verified",
        validity=[],
        provenance={"replaces": "a@v1"},
    )
    assert harness.resolve(session, "a@v1").payload["assumptions"] == ["m > 0"]
    assert harness.resolve(session, "a@v2").payload["assumptions"] == ["m > 0", "hbar > 0"]


def test_session_assumptions_are_active_without_being_repeated_on_the_task(harness: Harness):
    session = harness.create_session()
    assumptions = [{"head": "Greater", "args": ["m", 0]}]
    harness.set_assumptions(session, assumptions)
    assert harness.active_assumptions(session) == assumptions


def test_failed_record_cannot_be_used_as_a_verified_fact(harness: Harness):
    session = harness.create_session()
    harness.commit_record(
        session,
        ref="bad",
        kind="expression",
        payload={"wolfram": "1/0"},
        status="failed",
        validity=[],
        provenance={},
    )
    with pytest.raises(HarnessError, match="not verified"):
        harness.resolve(session, "bad", require_verified=True)
    assert harness.resolve(session, "bad").status == "failed"


def test_whitelisted_function_can_be_referenced_and_raw_code_cannot(harness: Harness):
    session = harness.create_session()
    harness.commit_function(
        session,
        ref="f1",
        name="f",
        args=["x"],
        body={"head": "Power", "args": ["x", 2]},
    )
    assert harness.resolve(session, "f1", require_verified=True).payload["name"] == "f"
    with pytest.raises(HarnessError, match="whitelist"):
        harness.commit_function(
            session,
            ref="f2",
            name="g",
            args=["x"],
            body={"head": "Run", "args": ["x"]},
        )


def test_sessions_cannot_read_each_others_records(harness: Harness):
    first = harness.create_session()
    second = harness.create_session()
    harness.commit_record(
        first,
        ref="secret",
        kind="expression",
        payload={"wolfram": "42"},
        status="verified",
        validity=[],
        provenance={},
    )
    with pytest.raises(HarnessError, match="isolation"):
        harness.resolve(second, "secret")
