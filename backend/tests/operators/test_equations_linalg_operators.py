import pytest

from minerva.worker import Worker

pytestmark = pytest.mark.wolfram

CASES = [
    ("solve", {"equations": {"head": "Equal", "args": ["x", 1]}, "variables": "x"}, "verified"),
    ("solve", {"equations": {"head": "Equal", "args": [{"head": "Plus", "args": ["x", 1]}, 0]}, "variables": "x"}, "verified"),
    ("solve", {"equations": {"head": "Equal", "args": [{"head": "Power", "args": ["x", 2]}, 1]}, "variables": "x"}, "verified"),
    ("linear_solve", {"matrix": [[1, 0], [0, 1]], "rhs": [2, 3]}, "verified"),
    ("linear_solve", {"matrix": [[2, 0], [0, 2]], "rhs": [2, 4]}, "verified"),
    ("linear_solve", {"matrix": [[1, 1], [0, 1]], "rhs": [3, 1]}, "verified"),
    ("eigensystem", {"matrix": [[2, 0], [0, 3]]}, "verified"),
    ("eigensystem", {"matrix": [[1, 0], [0, 1]]}, "verified"),
    ("eigensystem", {"matrix": [[0, 1], [1, 0]]}, "verified"),
    ("fourier", {"expr": {"head": "Exp", "args": [{"head": "Times", "args": [-1, {"head": "Abs", "args": ["x"]}]}]}, "var": "x", "freq_var": "w"}, "verified"),
    ("fourier", {"expr": {"head": "Exp", "args": [{"head": "Times", "args": [-1, {"head": "Power", "args": ["x", 2]}]}]}, "var": "x", "freq_var": "w"}, "verified"),
    ("fourier", {"expr": {"head": "DiracDelta", "args": ["x"]}, "var": "x", "freq_var": "w"}, "verified"),
    ("ode", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x"]}, "x"]}, {"head": "u", "args": ["x"]}]}, "func": "u", "var": "x"}, "verified"),
    ("ode", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x"]}, "x"]}, 1]}, "func": "u", "var": "x"}, "verified"),
    ("ode", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x"]}, "x"]}, 0]}, "func": "u", "var": "x"}, "verified"),
    ("pde", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x", "t"]}, "t"]}, 0]}, "func": "u", "vars": ["x", "t"], "conditions": {"head": "Equal", "args": [{"head": "u", "args": ["x", 0]}, 1]}}, "verified"),
    ("pde", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x", "t"]}, "x"]}, {"head": "u", "args": ["x", "t"]}]}, "func": "u", "vars": ["x", "t"], "conditions": {"head": "Equal", "args": [{"head": "u", "args": [0, "t"]}, 1]}}, "verified"),
    ("pde", {"equation": {"head": "Equal", "args": [{"head": "D", "args": [{"head": "u", "args": ["x", "t"]}, "t"]}, 0]}, "func": "u", "vars": ["x", "t"]}, "insufficient_parameters"),
]


@pytest.mark.parametrize(("operator", "inputs", "status"), CASES, ids=[f"{item[0]}-{index}" for index, item in enumerate(CASES)])
def test_operator_reports_the_expected_status(worker: Worker, operator: str, inputs: dict, status: str):
    assert worker.run({"operator": operator, "inputs": inputs})["status"] == status
