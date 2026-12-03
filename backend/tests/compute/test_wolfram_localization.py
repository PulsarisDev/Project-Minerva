from minerva.ir.unparser import Compiler
from minerva.worker.derivative_check import derivative_outcome
from minerva.worker.programs import build_program
from wolframclient.language.expression import WLSymbol


def test_task_clock_is_localized_in_outer_program_module():
    program = build_program(
        compiler=Compiler(), operator_id="algebra.simplify",
        arguments={"expression": {"int": "1"}}, consistency="satisfiable",
        validity="implied", assumptions={"const": "true"}, query_seconds=1,
        symbols={}, wall_seconds=1,
    )
    local_names = {item.name for item in program.args[0].args}
    assert "minervaStarted" in local_names
    assert program.head.name == "System`Block"
    assert "$Assumptions" in local_names


def test_derivative_helper_and_clock_are_localized_as_one_program():
    args = (WLSymbol("x"), WLSymbol("x"), 1, 1, True, 1)
    own = derivative_outcome(*args, own_clock=True)
    shared = derivative_outcome(*args, own_clock=False)
    own_names = {item.name for item in own.args[0].args}
    shared_names = {item.name for item in shared.args[0].args}
    assert {
        "mdF", "mdVar", "mdCand", "mdAssumptions", "mdOrder", "mdVars", "mdCenters",
        "mdWall", "mdBudgetSeconds", "mdCap", "mdDiag", "mdApprox", "minervaStarted",
    } <= own_names
    assert own.head.name == "System`Block"
    assert shared.head.name == "System`Block"
    assert "minervaStarted" not in shared_names
    assert {"mdF", "mdCand", "mdApprox", "mdDiag"} <= shared_names


def _assignments(expr):
    found = []
    seen = set()

    def visit(node):
        if node is None or id(node) in seen:
            return
        seen.add(id(node))
        head = getattr(getattr(node, "head", None), "name", None)
        args = getattr(node, "args", ())
        if head == "System`Set" and args and getattr(args[0], "name", None) == "minervaStarted":
            found.append(args[1])
        for arg in args:
            visit(arg)
        child = getattr(node, "head", None)
        if child is not node:
            visit(child)

    visit(expr)
    return found


def test_shared_clock_is_set_once_and_derivative_check_does_not_reset_it():
    program = build_program(
        compiler=Compiler(), operator_id="calculus.differentiate",
        arguments={"expression": {"sym": "sym_x"}, "variable": "sym_x"},
        consistency="satisfiable", validity="implied", assumptions={"const": "true"},
        query_seconds=0.25, condition_total_seconds=0.5, symbols={"sym_x": {}},
        wall_seconds=1,
    )
    assignments = _assignments(program)
    assert len(assignments) == 1
    assert getattr(getattr(assignments[0], "head", None), "name", None) == "System`AbsoluteTime"
    assert "TimeRemaining" not in repr(program)


def test_assumption_boundary_is_explicit_and_does_not_clear_global_state():
    program = build_program(
        compiler=Compiler(), operator_id="algebra.simplify",
        arguments={"expression": {"sym": "sym_x"}}, consistency="satisfiable",
        validity="implied", assumptions={"call": "gt", "args": [{"sym": "sym_x"}, {"int": "0"}]},
        query_seconds=1, symbols={"sym_x": {}}, wall_seconds=1,
    )
    rendered = repr(program)
    assert "ClearAll" not in rendered
    assert "ClearSystemCache" not in rendered
    assert rendered.count("Block") >= 2
    assert "$Assumptions" in rendered
