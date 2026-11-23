import pytest

from minerva.worker import Worker

pytestmark = pytest.mark.wolfram

CASES = [
    ("simplify", {"expr": {"head": "Plus", "args": ["x", "x"]}}, "verified"),
    ("simplify", {"expr": {"head": "Times", "args": [2, "x"]}}, "verified"),
    ("simplify", {"expr": "x"}, "verified"),
    ("substitute", {"expr": "x", "rules": {"head": "Rule", "args": ["x", 2]}}, "verified"),
    ("substitute", {"expr": {"head": "Plus", "args": ["x", 1]}, "rules": {"head": "Rule", "args": ["x", 0]}}, "verified"),
    ("substitute", {"expr": {"head": "Power", "args": ["x", 2]}, "rules": {"head": "Rule", "args": ["x", 3]}}, "verified"),
    ("differentiate", {"expr": {"head": "Power", "args": ["x", 2]}, "var": "x"}, "verified"),
    ("differentiate", {"expr": "x", "var": "x"}, "verified"),
    ("differentiate", {"expr": {"head": "Sin", "args": ["x"]}, "var": "x"}, "verified"),
    ("integrate", {"expr": "x", "var": "x"}, "verified"),
    ("integrate", {"expr": {"head": "Power", "args": ["x", 2]}, "var": "x"}, "verified"),
    ("integrate", {"expr": 1, "var": "x", "lower": 0, "upper": 1}, "verified"),
    ("integrate", {"expr": {"head": "Exp", "args": [{"head": "Times", "args": [-1, {"head": "Power", "args": ["x", 2]}]}]}, "var": "x", "lower": {"head": "Times", "args": [-1, "Infinity"]}, "upper": "Infinity"}, "verified"),
    ("integrate", {"expr": {"head": "DiracDelta", "args": ["x"]}, "var": "x", "lower": -1, "upper": 1}, "verified"),
    ("series", {"expr": {"head": "Exp", "args": ["x"]}, "var": "x", "point": 0, "order": 2}, "verified"),
    ("series", {"expr": {"head": "Sin", "args": ["x"]}, "var": "x", "point": 0, "order": 3}, "verified"),
    ("series", {"expr": {"head": "Plus", "args": [1, "x"]}, "var": "x", "point": 0, "order": 1}, "verified"),
    ("limit", {"expr": "x", "var": "x", "point": 0}, "verified"),
    ("limit", {"expr": {"head": "Divide", "args": [{"head": "Sin", "args": ["x"]}, "x"]}, "var": "x", "point": 0}, "verified"),
    ("limit", {"expr": {"head": "Plus", "args": ["x", 1]}, "var": "x", "point": 1}, "verified"),
    ("extrema", {"expr": {"head": "Power", "args": ["x", 2]}, "variables": "x"}, "verified"),
    ("extrema", {"expr": {"head": "Plus", "args": [{"head": "Power", "args": ["x", 2]}, {"head": "Power", "args": ["y", 2]}]}, "variables": ["x", "y"]}, "verified"),
    ("extrema", {"expr": {"head": "Times", "args": ["x", "x"]}, "variables": "x"}, "verified"),
]


@pytest.mark.parametrize(("operator", "inputs", "status"), CASES, ids=[f"{item[0]}-{index}" for index, item in enumerate(CASES)])
def test_operator_reports_the_expected_status(worker: Worker, operator: str, inputs: dict, status: str):
    assert worker.run({"operator": operator, "inputs": inputs})["status"] == status
