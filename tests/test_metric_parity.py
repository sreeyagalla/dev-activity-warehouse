"""Metric parity: recompute the headline numbers from the raw source files in
plain Python and require exact equality with what dbt built.

This is the test that says the warehouse numbers are right, not just that the
SQL runs. The Python here reads the cached GH Archive .json.gz files directly
and reimplements deduplication, actor classification, the active-developer
definitions, reconciliation buckets and PR milestones from the written
definitions, with no SQL and no dbt models. Two pieces are shared on purpose
because they *are* the definitions rather than logic: the source contract check
(validate_record) and the business-owned seed CSVs.

Requires a loaded warehouse and a completed `dbt build`; skipped otherwise.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pytest

from ingest.load_gharchive import DEFAULT_CACHE, hour_file_name, load_contract, validate_record

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("WAREHOUSE_PATH", ROOT / "warehouse.duckdb"))

pytestmark = pytest.mark.integration


def _warehouse_ready() -> bool:
    if not DB.exists():
        return False
    con = duckdb.connect(str(DB), read_only=True)
    try:
        con.execute("select 1 from metrics.metrics_active_developers_daily limit 1")
        return True
    except duckdb.Error:
        return False
    finally:
        con.close()


if not _warehouse_ready():
    pytest.skip("warehouse not built: run the loader and `dbt build` first", allow_module_level=True)


# --------------------------------------------------------------------------- #
# Independent recomputation
# --------------------------------------------------------------------------- #
APP_BOT = re.compile(r"\[bot\]$")
NAME_BOT_CI = re.compile(r"[-_](ro)?bot$", re.IGNORECASE)
NAME_BOT_CAMEL = re.compile(r"[a-z0-9]Bot$")


def classify(actor_id: int, login: str, agent_ids: set[int]) -> str:
    if actor_id in agent_ids:
        return "ai_agent"
    if APP_BOT.search(login) or NAME_BOT_CI.search(login) or NAME_BOT_CAMEL.search(login):
        return "bot"
    return "human"


def read_seed(name):
    with open(ROOT / "seeds" / f"{name}.csv", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect(str(DB), read_only=True)
    yield c
    c.close()


@pytest.fixture(scope="module")
def independent(con):
    """Everything recomputed from the raw files. Uses the manifest only to know which hours were loaded."""
    hours = [
        r[0].replace(tzinfo=timezone.utc)
        for r in con.execute("select source_hour from raw.load_manifest where status = 'loaded' order by 1").fetchall()
    ]
    contract = load_contract()
    qualifying = {r["event_type"] for r in read_seed("event_types") if r["counts_toward_active_developer"] == "true"}
    agent_ids = {int(r["actor_id"]) for r in read_seed("ai_agent_accounts")}

    events: dict[str, dict] = {}  # dedupe on id
    quarantined = 0
    for hour in hours:
        with gzip.open(Path(DEFAULT_CACHE) / hour_file_name(hour), "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    quarantined += 1
                    continue
                if validate_record(rec, hour, contract):
                    quarantined += 1
                    continue
                events[rec["id"]] = rec

    # Latest login per actor, by (created_at, numeric id).
    latest: dict[int, tuple] = {}
    for e in events.values():
        key = (e["created_at"], int(e["id"]))
        aid = e["actor"]["id"]
        if aid not in latest or key > latest[aid][0]:
            latest[aid] = (key, e["actor"]["login"])
    actor_type = {aid: classify(aid, login, agent_ids) for aid, (_, login) in latest.items()}

    # Actor-day flags.
    flags: dict[tuple, dict] = defaultdict(lambda: {"qualifying": False, "push_or_open": False})
    reviews: Counter = Counter()
    pr_events: dict[int, list] = defaultdict(list)
    for e in events.values():
        day = e["created_at"][:10]
        aid = e["actor"]["id"]
        f = flags[(day, aid)]
        etype, action = e["type"], (e.get("payload") or {}).get("action")
        if etype in qualifying:
            f["qualifying"] = True
        if etype == "PushEvent" or (etype == "PullRequestEvent" and action == "opened"):
            f["push_or_open"] = True
        if etype == "PullRequestReviewEvent":
            reviews[(day, actor_type[aid])] += 1
        if etype == "PullRequestEvent":
            pr = (e.get("payload") or {}).get("pull_request") or {}
            if pr.get("id") is not None:
                pr_events[pr["id"]].append((e["created_at"], action, pr.get("merged")))

    daily: dict[str, Counter] = defaultdict(Counter)
    buckets: dict[str, Counter] = defaultdict(Counter)
    for (day, aid), f in flags.items():
        t = actor_type[aid]
        d = daily[day]
        d["active_actors_any_event"] += 1
        if t == "human":
            d["active_humans_any_event"] += 1
            if f["push_or_open"]:
                d["active_code_shippers"] += 1
            if f["qualifying"]:
                d["active_developers"] += 1
        if t == "bot":
            buckets[day]["excluded_bot"] += 1
        elif t == "ai_agent":
            buckets[day]["excluded_ai_agent"] += 1
        elif not f["qualifying"]:
            buckets[day]["excluded_no_qualifying_activity"] += 1
        else:
            buckets[day]["counted_active_developer"] += 1

    # PR milestones: opened_at = first "opened"; merged_at = last merge
    # (action=merged, or legacy closed+merged=true).
    opened_per_day, merged_per_day = Counter(), Counter()
    for evs in pr_events.values():
        opens = [ts for ts, a, _ in evs if a == "opened"]
        merges = [ts for ts, a, m in evs if a == "merged" or (a == "closed" and m is True)]
        if opens:
            opened_per_day[min(opens)[:10]] += 1
        if merges:
            merged_per_day[max(merges)[:10]] += 1

    return {
        "event_count": len(events),
        "quarantined": quarantined,
        "actor_count": len(actor_type),
        "actor_type_counts": Counter(actor_type.values()),
        "daily": daily,
        "buckets": buckets,
        "reviews": reviews,
        "pr_count": len(pr_events),
        "opened_per_day": opened_per_day,
        "merged_per_day": merged_per_day,
    }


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
