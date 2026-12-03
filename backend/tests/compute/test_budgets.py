import pytest

from minerva.compute.budgets import BudgetError, ConditionBudget, resolve_limits


def test_limits_reject_bool_nonpositive_and_over_cap_without_rounding():
    for value in (True, 0, -1, 120001):
        with pytest.raises(BudgetError, match="wall_time_ms"):
            resolve_limits({"wall_time_ms": value})
    limits = resolve_limits({"wall_time_ms": 250, "condition_total_ms": 200, "condition_query_ms": 50})
    assert limits.wall_time_ms == 250
    assert limits.condition_query_ms == 50
    assert limits.condition_total_ms == 200
    assert limits.wall_time_ms / 1000 == 0.25


def test_omitted_child_budgets_tighten_to_parent_and_explicit_ones_must_fit():
    limits = resolve_limits({"wall_time_ms": 300})
    assert limits.condition_total_ms == 300
    assert limits.condition_query_ms == 300
    with pytest.raises(BudgetError, match="condition_total_ms"):
        resolve_limits({"wall_time_ms": 300, "condition_total_ms": 400})
    with pytest.raises(BudgetError, match="condition_query_ms"):
        resolve_limits({"condition_total_ms": 100, "condition_query_ms": 101})


def test_server_caps_tighten_default_limits_and_reject_larger_requests():
    caps = {"wall_time_ms": 800, "output_bytes": 500,
            "condition_total_ms": 500, "condition_query_ms": 250}
    limits = resolve_limits({}, server_caps=caps)
    assert limits.wall_time_ms == 800
    assert limits.condition_total_ms == 500
    with pytest.raises(BudgetError, match="wall_time_ms"):
        resolve_limits({"wall_time_ms": 801}, server_caps=caps)


def test_condition_total_budget_is_spent_across_queries():
    now = [0.0]
    budget = ConditionBudget(total_ms=100, query_ms=80, clock=lambda: now[0])
    first = budget.begin_query()
    assert first == pytest.approx(0.08)
    now[0] = 0.06
    budget.end_query()
    assert budget.begin_query() == pytest.approx(0.04)
    now[0] = 0.101
    budget.end_query()
    assert budget.begin_query() is None
