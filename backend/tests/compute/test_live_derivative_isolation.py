"""Consecutive real-kernel derivative checks must not share helpers or results."""

import json
import os
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.wolfram


def _ready() -> bool:
    try:
        with urllib.request.urlopen(f"{_base()}/health", timeout=2) as response:
            return json.load(response).get("status") == "available"
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return False


def _base() -> str:
    return os.environ.get("MINERVA_COMPUTE_URL", "http://127.0.0.1:8080").rstrip("/")


def _differentiate(expression: dict, order: int, assumption: dict) -> dict:
    request = {
        "schema_version": "minerva.compute-request/1",
        "operator": {"id": "calculus.differentiate", "version": "1"},
        "symbols": {"sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"}},
        "assumptions": [assumption],
        "arguments": {"expression": expression, "variable": "sym_x", "order": order},
        "publish": {"ports": ["derivative"]},
    }
    raw = json.dumps(request).encode()
    call = urllib.request.Request(
        f"{_base()}/api/v1/compute", data=raw,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(call, timeout=120) as response:
        body = json.load(response)
    outcome = body["outcome"]
    assert outcome["execution_status"] == "succeeded", body
    assert outcome["checks"][0]["status"] == "passed"
    assert outcome["checks"][0]["method"] == "numeric_derivative"
    text = json.dumps(outcome["outputs"]["derivative"]["payload"])
    assert "mdF" not in text and "mdCand" not in text and "mdApprox" not in text
    return outcome


def test_consecutive_derivative_orders_and_assumptions_do_not_cross():
    if not _ready():
        pytest.skip("compute service is not available")
    positive = {"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]}
    negative = {"call": "lt", "args": [{"sym": "sym_x"}, {"int": "0"}]}
    cubic = {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "3"}]}
    square = {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}
    first = _differentiate(cubic, 1, positive)
    second = _differentiate(square, 2, negative)
    assert first["outputs"]["derivative"]["payload"] == {
        "call": "mul", "args": [{"int": "3"}, {"call": "pow", "args": [{"sym": "sym_x"}, {"int": "2"}]}],
    }
    assert second["outputs"]["derivative"]["payload"] == {"int": "2"}
    assert first["checks"][0]["numeric_config"]["order"] == "1"
    assert second["checks"][0]["numeric_config"]["order"] == "2"
    assert first["outputs"]["derivative"]["validity"] == [positive]
    assert second["outputs"]["derivative"]["validity"] == [negative]
    assert float(first["checks"][0]["numeric_config"]["center"]["value"]) > 0
    assert float(second["checks"][0]["numeric_config"]["center"]["value"]) < 0
