"""Metric parity: recompute the headline numbers from the raw source files in
plain Python and require exact equality with what dbt built.

This is the test that says the warehouse numbers are right, not just that the
SQL runs. The independent side (tests/independent.py) reads the cached GH
Archive .json.gz files directly and reimplements the logic in plain Python.

Requires a loaded warehouse and a completed `dbt build`; skipped otherwise.
"""

from __future__ import annotations

from collections import defaultdict

import pytest

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def con(warehouse):
    return warehouse


# --------------------------------------------------------------------------- #
# Parity assertions
# --------------------------------------------------------------------------- #
def test_event_and_actor_counts_match(con, independent):
    assert con.execute("select count(*) from marts.fct_events").fetchone()[0] == independent["event_count"]
    assert con.execute("select count(*) from marts.dim_actors").fetchone()[0] == independent["actor_count"]
    assert con.execute("select sum(rows_quarantined) from raw.load_manifest").fetchone()[0] == independent["quarantined"]
    warehouse_types = dict(con.execute("select actor_type, count(*) from marts.dim_actors group by 1").fetchall())
    assert warehouse_types == dict(independent["actor_type_counts"])


def test_daily_active_developer_definitions_match(con, independent):
    rows = con.execute(
        "select strftime(date_day, '%Y-%m-%d'), active_actors_any_event, active_humans_any_event, "
        "active_code_shippers, active_developers from metrics.metrics_active_developers_daily order by 1"
    ).fetchall()
    assert len(rows) == len(independent["daily"]) > 0
    for day, a, b, c, canonical in rows:
        expected = independent["daily"][day]
        assert (a, b, c, canonical) == (
            expected["active_actors_any_event"],
            expected["active_humans_any_event"],
            expected["active_code_shippers"],
            expected["active_developers"],
        ), day


def test_reconciliation_buckets_match(con, independent):
    rows = con.execute(
        "select strftime(date_day, '%Y-%m-%d'), bucket, actor_count from reports.rpt_active_developer_reconciliation"
    ).fetchall()
    got: dict[str, dict] = defaultdict(dict)
    for day, bucket, n in rows:
        got[day][bucket] = n
    assert got == {day: dict(c) for day, c in independent["buckets"].items()}


def test_review_activity_matches(con, independent):
    rows = con.execute(
        "select strftime(date_day, '%Y-%m-%d'), actor_type, review_events from metrics.metrics_review_activity_daily"
    ).fetchall()
    assert {(d, t): n for d, t, n in rows} == dict(independent["reviews"])


def test_pull_request_flow_matches(con, independent):
    assert con.execute("select count(*) from marts.fct_pull_requests").fetchone()[0] == independent["pr_count"]
    rows = con.execute(
        "select strftime(date_day, '%Y-%m-%d'), sum(prs_opened), sum(prs_merged) "
        "from metrics.metrics_pull_request_flow_daily group by 1"
    ).fetchall()
    assert {d: o for d, o, _ in rows if o} == dict(independent["opened_per_day"])
    assert {d: m for d, _, m in rows if m} == dict(independent["merged_per_day"])


def test_definition_stability_matches(con, independent):
    rows = dict(con.execute("select definition, coefficient_of_variation from reports.rpt_metric_definition_stability").fetchall())
    assert rows == {k: round(v, 4) for k, v in independent["cv"].items()}


def test_pipeline_health_matches(con, independent):
    rows_read, quarantined, dupes, fact_rows, terminal, terminal_open = con.execute(
        "select rows_read, rows_quarantined, duplicate_rows_removed, fact_rows, prs_terminal, "
        "prs_terminal_with_open_observed from reports.rpt_pipeline_health"
    ).fetchone()
    assert rows_read == independent["accepted"] + independent["quarantined"]
    assert quarantined == independent["quarantined"]
    assert dupes == independent["accepted"] - independent["event_count"]
    assert fact_rows == independent["event_count"]
    assert (terminal, terminal_open) == (independent["prs_terminal"], independent["prs_terminal_with_open"])


def test_pull_request_flow_by_author_type_matches(con, independent):
    rows = con.execute(
        "select strftime(date_day, '%Y-%m-%d'), author_type, prs_opened, prs_merged from metrics.metrics_pull_request_flow_daily"
    ).fetchall()
    assert {(d, t): o for d, t, o, _ in rows if o} == dict(independent["opened_by_type"])
    assert {(d, t): m for d, t, _, m in rows if m} == dict(independent["merged_by_type"])
