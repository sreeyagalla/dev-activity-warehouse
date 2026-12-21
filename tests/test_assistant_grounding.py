"""The assistant's answers contain only true numbers.

For each supported question type, this test asks the assistant a natural-
language question, extracts every number from the answer text, and requires
the multiset of numbers to equal the numbers computed independently from the
raw source files (tests/independent.py: plain Python, no SQL, no dbt, no
assistant code). Nothing extra, nothing missing, nothing off by rounding.

The rule-based router is used here so the test needs no API key; the LLM router
feeds the same validation, SQL and templates (see test_assistant_guardrails.py).
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

import pytest

from assistant.catalog import Window
from assistant.engine import ask
from assistant.grounding import numbers_in
from assistant.router_rules import RulesRouter

pytestmark = pytest.mark.integration


def D(x) -> Decimal:
    return Decimal(str(x)).normalize()


def pct(share: float) -> Decimal:
    """How answers show a share: percent, one decimal."""
    return D(round(share * 100, 1))


def answer_numbers(text: str) -> Counter:
    return Counter(numbers_in(text))


@pytest.fixture(scope="module")
def window(warehouse):
    return Window.load(warehouse)


@pytest.fixture(scope="module")
def days(window):
    return sorted(d.isoformat() for d in window.dates)


def run(question, warehouse, window):
    a = ask(question, warehouse, router=RulesRouter(), window=window)
    assert a.status == "answered", (question, a.text)
    return a


def test_single_day_active_developers(warehouse, window, days, independent):
    for day in days:
        a = run(f"How many active developers were there on {day}?", warehouse, window)
        assert a.intent == "active_developers" and a.params["definition"] == "canonical"
        assert answer_numbers(a.text) == Counter([D(independent["daily"][day]["active_developers"])])


def test_active_developers_over_a_range(warehouse, window, days, independent):
    if len(days) < 2:
        pytest.skip("needs at least two loaded days")
    a = run(f"Active developers from {days[0]} to {days[-1]}", warehouse, window)
    values = [independent["daily"][d]["active_developers"] for d in days]
    # each day's value, then the highest and the lowest; no total (daily distinct counts aren't additive)
    assert answer_numbers(a.text) == Counter([D(v) for v in values] + [D(max(values)), D(min(values))])


def test_non_canonical_definition_on_request(warehouse, window, days, independent):
    day = days[-1]
    a = run(f"How many active developers including bots on {day}?", warehouse, window)
    assert a.params["definition"] == "any_event"
    assert answer_numbers(a.text) == Counter([D(independent["daily"][day]["active_actors_any_event"])])


def test_gap_breakdown(warehouse, window, days, independent):
    for day in days:
        a = run(f"Why is the active developer count lower than ours on {day}?", warehouse, window)
        assert a.intent == "active_developer_gap"
        b = independent["buckets"][day]
        total = sum(b.values())
        # the report stores shares rounded to 6 places; the answer shows them as a percent with one decimal
        share = lambda n: pct(round(n / total, 6))  # noqa: E731
        expected = [D(total), D(b["counted_active_developer"]), share(b["counted_active_developer"])]
        for bucket in ("excluded_no_qualifying_activity", "excluded_bot", "excluded_ai_agent"):
            if b[bucket]:
                expected += [D(b[bucket]), share(b[bucket])]
        assert answer_numbers(a.text) == Counter(expected), day


def test_review_share_all_types(warehouse, window, independent):
    a = run("What share of PR reviews came from each reviewer type?", warehouse, window)
    by_type = Counter()
    for (_, t), n in independent["reviews"].items():
        by_type[t] += n
    total = sum(by_type.values())
    expected = [D(total)] + [x for n in by_type.values() for x in (D(n), pct(n / total))]
    assert answer_numbers(a.text) == Counter(expected)


def test_review_share_ai_agents(warehouse, window, independent):
    a = run("What share of PR reviews came from AI agents?", warehouse, window)
    assert a.params["actor_type"] == "ai_agent"
    total = sum(independent["reviews"].values())
    ai = sum(n for (_, t), n in independent["reviews"].items() if t == "ai_agent")
    assert answer_numbers(a.text) == Counter([D(ai), D(total), pct(ai / total)])


def test_pull_requests_by_bots_on_a_day(warehouse, window, days, independent):
    day = days[-1]
    a = run(f"How many PRs did bots open on {day}?", warehouse, window)
    assert a.params["author_type"] == "bot"
    opened = independent["opened_by_type"][(day, "bot")]
    merged = independent["merged_by_type"][(day, "bot")]
    assert answer_numbers(a.text) == Counter([D(opened), D(merged)])


def test_pull_requests_total(warehouse, window, independent):
    a = run("How many pull requests were opened and merged?", warehouse, window)
    assert answer_numbers(a.text) == Counter(
        [D(sum(independent["opened_per_day"].values())), D(sum(independent["merged_per_day"].values()))]
    )


def test_pipeline_health(warehouse, window, independent):
    a = run("Can I trust this data?", warehouse, window)
    statuses = Counter(status for _, status in independent["manifest"])
    completeness = round(independent["prs_terminal_with_open"] / independent["prs_terminal"], 6)
    expected = [
        D(statuses["loaded"]), D(len(independent["manifest"])), D(statuses["missing_upstream"]), D(statuses["failed"]),
        D(independent["accepted"] + independent["quarantined"]),
        D(independent["quarantined"]),
        D(independent["accepted"] - independent["event_count"]),
        D(independent["event_count"]),
        D(round(completeness * 100, 2)),
        D(independent["prs_terminal_with_open"]), D(independent["prs_terminal"]),
    ]
    assert answer_numbers(a.text) == Counter(expected)


def test_definition_answer(warehouse, window, independent):
    a = run("What counts as an active developer?", warehouse, window)
    cv = {k: D(f"{round(round(v, 4), 2):.2f}") for k, v in independent["cv"].items()}
    assert answer_numbers(a.text) == Counter(cv.values())
