"""Independent recomputation of the warehouse's numbers from the raw source files.

Plain Python over the cached GH Archive .json.gz files: no SQL, no dbt models,
no assistant code. Reimplements deduplication, actor classification, the
active-developer definitions, reconciliation buckets, hourly variability, PR
milestones and PR end states from their written definitions.

Shared on purpose because they *are* the definitions rather than logic: the
source contract check (validate_record) and the business-owned seed CSVs.

Used by test_metric_parity.py (warehouse tables) and
test_assistant_grounding.py (assistant answers).
"""

from __future__ import annotations

import csv
import gzip
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import timezone
from pathlib import Path

from ingest.load_gharchive import DEFAULT_CACHE, hour_file_name, load_contract, validate_record

ROOT = Path(__file__).resolve().parents[1]

APP_BOT = re.compile(r"\[bot\]$")
NAME_BOT_CI = re.compile(r"[-_](ro)?bot$", re.IGNORECASE)
NAME_BOT_CAMEL = re.compile(r"[a-z0-9]Bot$")
LIFECYCLE = {"opened": "open", "reopened": "open", "merged": "merged", "closed": "closed"}


def classify(actor_id: int, login: str, agent_ids: set[int]) -> str:
    if actor_id in agent_ids:
        return "ai_agent"
    if APP_BOT.search(login) or NAME_BOT_CI.search(login) or NAME_BOT_CAMEL.search(login):
        return "bot"
    return "human"


def read_seed(name):
    with open(ROOT / "seeds" / f"{name}.csv", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def compute(con) -> dict:
    """con is used only to read which hours the loader marked as loaded (the input list)."""
    manifest = con.execute("select source_hour, status from raw.load_manifest order by 1").fetchall()
    hours = [h.replace(tzinfo=timezone.utc) for h, status in manifest if status == "loaded"]
    contract = load_contract()
    qualifying = {r["event_type"] for r in read_seed("event_types") if r["counts_toward_active_developer"] == "true"}
    agent_ids = {int(r["actor_id"]) for r in read_seed("ai_agent_accounts")}

    events: dict[str, dict] = {}
    accepted = quarantined = 0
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
                accepted += 1
                events[rec["id"]] = rec

    latest: dict[int, tuple] = {}
    for e in events.values():
        key = (e["created_at"], int(e["id"]))
        aid = e["actor"]["id"]
        if aid not in latest or key > latest[aid][0]:
            latest[aid] = (key, e["actor"]["login"])
    actor_type = {aid: classify(aid, login, agent_ids) for aid, (_, login) in latest.items()}

    def new_flags():
        return {"qualifying": False, "push_or_open": False}

    day_flags: dict[tuple, dict] = defaultdict(new_flags)
    hour_flags: dict[tuple, dict] = defaultdict(new_flags)
    reviews: Counter = Counter()
    pr_events: dict[int, list] = defaultdict(list)
    for e in events.values():
        ts = e["created_at"]
        aid = e["actor"]["id"]
        etype, action = e["type"], (e.get("payload") or {}).get("action")
        for flags in (day_flags[(ts[:10], aid)], hour_flags[(ts[:13], aid)]):
            if etype in qualifying:
                flags["qualifying"] = True
            if etype == "PushEvent" or (etype == "PullRequestEvent" and action == "opened"):
                flags["push_or_open"] = True
        if etype == "PullRequestReviewEvent":
            reviews[(ts[:10], actor_type[aid])] += 1
        if etype == "PullRequestEvent":
            pr = (e.get("payload") or {}).get("pull_request") or {}
            if pr.get("id") is not None:
                pr_events[pr["id"]].append((ts, int(e["id"]), action, pr.get("merged"), aid))

    def rollup(flags_by_key):
        out: dict[str, Counter] = defaultdict(Counter)
        for (period, aid), f in flags_by_key.items():
            t = actor_type[aid]
            c = out[period]
            c["active_actors_any_event"] += 1
            if t == "human":
                c["active_humans_any_event"] += 1
                c["active_code_shippers"] += f["push_or_open"]
                c["active_developers"] += f["qualifying"]
        return out

    daily = rollup(day_flags)
    hourly = rollup(hour_flags)

    buckets: dict[str, Counter] = defaultdict(Counter)
    for (day, aid), f in day_flags.items():
        t = actor_type[aid]
        if t == "bot":
            buckets[day]["excluded_bot"] += 1
        elif t == "ai_agent":
            buckets[day]["excluded_ai_agent"] += 1
        elif not f["qualifying"]:
            buckets[day]["excluded_no_qualifying_activity"] += 1
        else:
            buckets[day]["counted_active_developer"] += 1

    # Hour-to-hour coefficient of variation per definition, over every loaded hour.
    hour_keys = [h.strftime("%Y-%m-%dT%H") for h in hours]
    cv = {}
    for definition in ("active_actors_any_event", "active_humans_any_event", "active_code_shippers", "active_developers"):
        values = [hourly[k][definition] for k in hour_keys]
        cv[definition] = statistics.stdev(values) / statistics.mean(values)

    # PR milestones and end state.
    opened_per_day, merged_per_day = Counter(), Counter()
    opened_by_type, merged_by_type = Counter(), Counter()
    prs_terminal = prs_terminal_with_open = 0
    for evs in pr_events.values():
        evs.sort()
        opens = [(ts, eid, aid) for ts, eid, a, _, aid in evs if a == "opened"]
        merges = [ts for ts, _, a, m, _ in evs if a == "merged" or (a == "closed" and m is True)]
        author_type = actor_type[min(opens)[2]] if opens else "unknown_opened_before_window"
        if opens:
            day = min(opens)[0][:10]
            opened_per_day[day] += 1
            opened_by_type[(day, author_type)] += 1
        if merges:
            day = max(merges)[:10]
            merged_per_day[day] += 1
            merged_by_type[(day, author_type)] += 1
        states = [
            "merged" if (a == "closed" and m is True) else LIFECYCLE[a]
            for _, _, a, m, _ in evs
            if a in LIFECYCLE
        ]
        if states and states[-1] in ("merged", "closed"):
            prs_terminal += 1
            prs_terminal_with_open += bool(opens)

    return {
        "manifest": manifest,
        "loaded_hours": len(hours),
        "event_count": len(events),
        "accepted": accepted,
        "quarantined": quarantined,
        "actor_count": len(actor_type),
        "actor_type_counts": Counter(actor_type.values()),
        "daily": daily,
        "buckets": buckets,
        "cv": cv,
        "reviews": reviews,
        "pr_count": len(pr_events),
        "opened_per_day": opened_per_day,
        "merged_per_day": merged_per_day,
        "opened_by_type": opened_by_type,
        "merged_by_type": merged_by_type,
        "prs_terminal": prs_terminal,
        "prs_terminal_with_open": prs_terminal_with_open,
    }
