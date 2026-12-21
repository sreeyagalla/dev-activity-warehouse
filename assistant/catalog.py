"""The metric catalog: the only questions the assistant can answer.

Each entry is a governed metric from the dbt marts with:
  * a parameter schema (dates and enums only; free text never reaches SQL),
  * one or more fixed, parameterised SQL queries against tested models,
  * a template that turns the result rows into an answer.

A router (rule-based or LLM) may only pick an entry and fill its parameters.
It never writes SQL and never produces a number.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable

import duckdb

# --------------------------------------------------------------------------- #
# Shared types
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Window:
    """Dates that have loaded data, read from marts.dim_hours."""

    first: date
    last: date
    dates: frozenset

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection) -> "Window":
        rows = con.execute(
            "select distinct date_day from marts.dim_hours where load_status = 'loaded' order by 1"
        ).fetchall()
        if not rows:
            raise RuntimeError("no loaded hours in marts.dim_hours; build the warehouse first")
        dates = [r[0] for r in rows]
        return cls(dates[0], dates[-1], frozenset(dates))


@dataclass
class Refusal:
    code: str  # out_of_scope | unsupported_concept | date_out_of_window | needs_date | not_a_governed_metric | llm_declined
    message: str


@dataclass
class Result:
    text: str
    rows: list[dict]
    sql: list[str]
    source_models: list[str]
    definition: str
    caveats: list[str] = field(default_factory=list)


def _query(con, sql: str, params: list) -> list[dict]:
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _fmt_int(n) -> str:
    return f"{int(n):,}"


def _fmt_pct(share) -> str:
    return f"{round(float(share) * 100, 1)}%"


def _iso(d: date) -> str:
    return d.isoformat()


SAMPLE_CAVEAT = (
    "Counts are of activity captured in GH Archive, which in this period behaves like a "
    "partial sample of GitHub, not GitHub's full population."
)

# --------------------------------------------------------------------------- #
# Parameter validation shared by entries
# --------------------------------------------------------------------------- #


def _validate_range(params: dict, window: Window) -> dict | Refusal:
    start, end = params.get("start_date"), params.get("end_date")
    if start is None and end is None:
        start, end = window.first, window.last
    elif start is None or end is None:
        start = end = start or end
    if isinstance(start, str):
        start = date.fromisoformat(start)
    if isinstance(end, str):
        end = date.fromisoformat(end)
    if end < start:
        start, end = end, start
    if start < window.first or end > window.last:
        return Refusal(
            "date_out_of_window",
            f"The warehouse only has data from {_iso(window.first)} to {_iso(window.last)}. "
            f"I can't answer for {_iso(start)}" + ("" if start == end else f" to {_iso(end)}") + " without guessing.",
        )
    return {**params, "start_date": start, "end_date": end}


def _period(params) -> str:
    s, e = params["start_date"], params["end_date"]
    return f"on {_iso(s)}" if s == e else f"from {_iso(s)} to {_iso(e)}"


# --------------------------------------------------------------------------- #
# Catalog entries
# --------------------------------------------------------------------------- #


@dataclass
class Entry:
    name: str
    description: str
    # JSON Schema properties for the LLM tool (all required; strict mode).
    properties: dict
    validate: Callable[[dict, Window], dict | Refusal]
    run: Callable[[duckdb.DuckDBPyConnection, dict], Result]


DEFINITION_COLUMNS = {
    "canonical": ("active_developers", "active developers (canonical definition)"),
    "any_event": ("active_actors_any_event", "actors with any activity, bots included (definition A, not canonical)"),
    "humans_any_event": ("active_humans_any_event", "humans with any activity, stars and forks included (definition B, not canonical)"),
    "code_shippers": ("active_code_shippers", "humans who pushed or opened a PR (definition C, not canonical)"),
}

CANONICAL_DEFINITION = (
    "Active developers (canonical): distinct human actors with at least one qualifying collaboration "
    "event (pull requests, PR reviews, issues, issue and commit comments, discussions). Bots and curated "
    "AI-agent accounts are excluded. Source of truth: macros/active_developer_definitions.sql."
)

DATE_PROPS = {
    "start_date": {"type": "string", "format": "date", "description": "First day, YYYY-MM-DD."},
    "end_date": {"type": "string", "format": "date", "description": "Last day, YYYY-MM-DD. Same as start_date for a single day."},
}


# -- active developers ------------------------------------------------------- #
def _validate_active(params, window):
    out = _validate_range(params, window)
    if isinstance(out, Refusal):
        return out
    out["definition"] = out.get("definition") or "canonical"
    if out["definition"] not in DEFINITION_COLUMNS:
        return Refusal("out_of_scope", f"Unknown definition {out['definition']!r}.")
    return out


def _run_active(con, p) -> Result:
    column, label = DEFINITION_COLUMNS[p["definition"]]  # column comes from a fixed whitelist
    sql = (
        f"select strftime(date_day, '%Y-%m-%d') as date_day, {column} as value "
        "from metrics.metrics_active_developers_daily where date_day between ?::date and ?::date order by date_day"
    )
    rows = _query(con, sql, [p["start_date"], p["end_date"]])
    if len(rows) == 1:
        text = f"There were {_fmt_int(rows[0]['value'])} {label} on {rows[0]['date_day']}."
    else:
        per_day = "; ".join(f"{r['date_day']}: {_fmt_int(r['value'])}" for r in rows)
        hi = max(rows, key=lambda r: r["value"])
        lo = min(rows, key=lambda r: r["value"])
        text = (
            f"Daily {label} {_period(p)}: {per_day}. "
            f"Highest: {_fmt_int(hi['value'])} on {hi['date_day']}; lowest: {_fmt_int(lo['value'])} on {lo['date_day']}. "
            "These are daily distinct counts, so they can't be added into a period total "
            "(the same developer is active on many days)."
        )
    caveats = [SAMPLE_CAVEAT]
    if p["definition"] == "code_shippers":
        caveats.append("This definition depends on PushEvent, which this feed captures only in some hours.")
    return Result(text, rows, [sql], ["metrics_active_developers_daily"], CANONICAL_DEFINITION, caveats)


# -- reconciliation ---------------------------------------------------------- #
BUCKET_LABELS = {
    "counted_active_developer": "counted as active developers",
    "excluded_no_qualifying_activity": "humans with no qualifying activity, e.g. only stars, forks or pushes",
    "excluded_bot": "bots",
    "excluded_ai_agent": "AI agents",
}


def _validate_gap(params, window):
    if params.get("start_date") is None and params.get("end_date") is None:
        return Refusal(
            "needs_date",
            f"Which day? The breakdown is per day; data covers {_iso(window.first)} to {_iso(window.last)}.",
        )
    out = _validate_range(params, window)
    if isinstance(out, Refusal):
        return out
    if out["start_date"] != out["end_date"]:
        return Refusal("needs_date", "The breakdown is per day; please ask about a single day.")
    return out


def _run_gap(con, p) -> Result:
    sql = (
        "select bucket, actor_count, share_of_all_actors, sum(actor_count) over () as total_actors "
        "from reports.rpt_active_developer_reconciliation where date_day = ?::date order by actor_count desc"
    )
    rows = _query(con, sql, [p["start_date"]])
    by_bucket = {r["bucket"]: r for r in rows}
    total = rows[0]["total_actors"]
    counted = by_bucket["counted_active_developer"]
    excluded = [r for r in rows if r["bucket"] != "counted_active_developer"]
    parts = "; ".join(
        f"{_fmt_int(r['actor_count'])} {BUCKET_LABELS[r['bucket']]} ({_fmt_pct(r['share_of_all_actors'])})" for r in excluded
    )
    text = (
        f"On {_iso(p['start_date'])}, {_fmt_int(total)} actors had any activity and "
        f"{_fmt_int(counted['actor_count'])} ({_fmt_pct(counted['share_of_all_actors'])}) counted as active developers. "
        f"Excluded: {parts}. Each actor is in exactly one bucket, so the buckets add up to the total."
    )
    return Result(text, rows, [sql], ["rpt_active_developer_reconciliation"], CANONICAL_DEFINITION, [SAMPLE_CAVEAT])


# -- review activity --------------------------------------------------------- #
ACTOR_TYPE_LABELS = {"human": "humans", "ai_agent": "AI agents", "bot": "bots"}
ACTOR_TYPE_SUBJECT = {"human": "Humans", "ai_agent": "AI agents", "bot": "Bots"}


def _validate_reviews(params, window):
    out = _validate_range(params, window)
    if isinstance(out, Refusal):
        return out
    out["actor_type"] = out.get("actor_type") or "all"
    if out["actor_type"] not in ("all", "human", "bot", "ai_agent"):
        return Refusal("out_of_scope", f"Unknown reviewer type {out['actor_type']!r}.")
    return out


def _run_reviews(con, p) -> Result:
    sql = (
        "with r as (select actor_type, sum(review_events) as review_events "
        "from metrics.metrics_review_activity_daily where date_day between ?::date and ?::date group by actor_type) "
        "select actor_type, review_events, sum(review_events) over () as total_reviews, "
        "review_events / sum(review_events) over () as share from r order by review_events desc"
    )
    rows = _query(con, sql, [p["start_date"], p["end_date"]])
    total = rows[0]["total_reviews"]
    if p["actor_type"] == "all":
        parts = ", ".join(
            f"{ACTOR_TYPE_LABELS[r['actor_type']]} {_fmt_int(r['review_events'])} ({_fmt_pct(r['share'])})" for r in rows
        )
        text = f"{_fmt_int(total)} PR reviews were captured {_period(p)}: {parts}."
    else:
        r = next(r for r in rows if r["actor_type"] == p["actor_type"])
        text = (
            f"{ACTOR_TYPE_SUBJECT[r['actor_type']]} submitted {_fmt_int(r['review_events'])} of "
            f"{_fmt_int(total)} captured PR reviews {_period(p)} ({_fmt_pct(r['share'])})."
        )
    caveats = [
        SAMPLE_CAVEAT,
        "AI agents means accounts on the curated list in seeds/ai_agent_accounts.csv, so their share is a lower bound.",
    ]
    definition = "PR reviews = PullRequestReviewEvent. Reviewer type comes from dim_actors."
    return Result(text, rows, [sql], ["metrics_review_activity_daily"], definition, caveats)


# -- pull request flow ------------------------------------------------------- #
AUTHOR_TYPES = ("all", "human", "bot", "ai_agent", "unknown_opened_before_window")
AUTHOR_LABELS = {
    "human": "human-authored",
    "bot": "bot-authored",
    "ai_agent": "AI-agent-authored",
    "unknown_opened_before_window": "opened-before-the-window (author unknown)",
}


def _validate_prs(params, window):
    out = _validate_range(params, window)
    if isinstance(out, Refusal):
        return out
    out["author_type"] = out.get("author_type") or "all"
    if out["author_type"] not in AUTHOR_TYPES:
        return Refusal("out_of_scope", f"Unknown author type {out['author_type']!r}.")
    return out


def _run_prs(con, p) -> Result:
    sql = (
        "select coalesce(author_type, 'all') as author_type, sum(prs_opened) as prs_opened, sum(prs_merged) as prs_merged "
        "from metrics.metrics_pull_request_flow_daily where date_day between ?::date and ?::date "
        "group by rollup(author_type) order by author_type"
    )
    rows = _query(con, sql, [p["start_date"], p["end_date"]])
    r = next((r for r in rows if r["author_type"] == p["author_type"]), None)
    if r is None:
        text = f"No {AUTHOR_LABELS.get(p['author_type'], '')} pull requests were captured {_period(p)}."
    else:
        label = "" if p["author_type"] == "all" else AUTHOR_LABELS[p["author_type"]] + " "
        text = (
            f"{_period(p).capitalize()}, {_fmt_int(r['prs_opened'])} {label}pull requests were opened and "
            f"{_fmt_int(r['prs_merged'])} were merged (as captured in the feed)."
        )
    caveats = [
        SAMPLE_CAVEAT,
        "The feed rarely captures both the open and the merge of the same PR, so opened and merged counts "
        "describe different PRs and are not a merge rate.",
    ]
    definition = "Opened = first 'opened' event of a PR; merged = its merge event (action=merged, or legacy closed+merged=true)."
    return Result(text, rows, [sql], ["metrics_pull_request_flow_daily"], definition, caveats)


# -- pipeline health --------------------------------------------------------- #
def _validate_none(params, window):
    return {}


def _run_health(con, p) -> Result:
    sql_health = (
        "select hours_requested, hours_loaded, hours_missing_upstream, hours_failed, rows_read, rows_quarantined, "
        "duplicate_rows_removed, fact_rows, prs_terminal, prs_terminal_with_open_observed, "
        "round(pr_lifecycle_completeness * 100, 2) as pr_lifecycle_completeness_pct "
        "from reports.rpt_pipeline_health"
    )
    sql_capture = (
        "select event_type from reports.rpt_event_type_capture_coverage "
        "where is_intermittently_captured order by event_type"
    )
    h = _query(con, sql_health, [])[0]
    flagged = [r["event_type"] for r in _query(con, sql_capture, [])]
    text = (
        f"{_fmt_int(h['hours_loaded'])} of {_fmt_int(h['hours_requested'])} requested hours loaded "
        f"({_fmt_int(h['hours_missing_upstream'])} missing upstream, {_fmt_int(h['hours_failed'])} failed). "
        f"{_fmt_int(h['rows_read'])} source records were read; quarantined by the source contract: "
        f"{_fmt_int(h['rows_quarantined'])}; duplicates removed: {_fmt_int(h['duplicate_rows_removed'])}; "
        f"{_fmt_int(h['fact_rows'])} events reached the warehouse. "
        f"PR lifecycle completeness is {h['pr_lifecycle_completeness_pct']}%: only "
        f"{_fmt_int(h['prs_terminal_with_open_observed'])} of {_fmt_int(h['prs_terminal'])} finished PRs have their "
        "opened event captured. "
        + (
            "Event types captured only intermittently (excluded from the canonical metric): " + ", ".join(flagged) + "."
            if flagged
            else "No event type is captured intermittently."
        )
    )
    rows = [h] + [{"intermittently_captured_event_type": t} for t in flagged]
    return Result(
        text, rows, [sql_health, sql_capture], ["rpt_pipeline_health", "rpt_event_type_capture_coverage"],
        "Pipeline health summary built by dbt; the same checks run as tests on every build.", [],
    )


# -- metric definition ------------------------------------------------------- #
def _run_definition(con, p) -> Result:
    sql_types = "select event_type from marts.dim_event_types where counts_toward_active_developer order by event_type"
    sql_stab = (
        "select definition, coefficient_of_variation from reports.rpt_metric_definition_stability order by definition"
    )
    types = [r["event_type"] for r in _query(con, sql_types, [])]
    stab = {r["definition"]: r["coefficient_of_variation"] for r in _query(con, sql_stab, [])}
    cv = lambda k: f"{round(float(stab[k]), 2):.2f}"  # noqa: E731
    text = (
        "An active developer is a distinct human actor with at least one qualifying event: "
        + ", ".join(types)
        + ". Bots and curated AI-agent accounts are excluded. It is the canonical definition because it is the "
        f"most stable hour to hour: coefficient of variation {cv('active_developers')}, against "
        f"{cv('active_code_shippers')} for humans who pushed or opened a PR, {cv('active_actors_any_event')} for any "
        f"actor and {cv('active_humans_any_event')} for humans with any event. Push-based counting swings because "
        "this feed captures PushEvent only in some hours."
    )
    rows = [{"qualifying_event_type": t} for t in types] + [
        {"definition": k, "coefficient_of_variation": v} for k, v in sorted(stab.items())
    ]
    return Result(
        text, rows, [sql_types, sql_stab], ["dim_event_types", "rpt_metric_definition_stability"], CANONICAL_DEFINITION, []
    )


CATALOG: dict[str, Entry] = {
    e.name: e
    for e in [
        Entry(
            "active_developers",
            "Daily active developers for a day or a date range. Optionally under a non-canonical definition.",
            {
                **DATE_PROPS,
                "definition": {
                    "type": "string",
                    "enum": list(DEFINITION_COLUMNS),
                    "description": "canonical unless the user explicitly asks to include bots (any_event), "
                    "humans with any activity (humans_any_event) or pushers/PR openers (code_shippers).",
                },
            },
            _validate_active,
            _run_active,
        ),
        Entry(
            "active_developer_gap",
            "For one day: why the canonical active-developer count is lower than the count of all active "
            "actors, broken into exclusion buckets (bots, AI agents, no qualifying activity).",
            dict(DATE_PROPS),
            _validate_gap,
            _run_gap,
        ),
        Entry(
            "review_activity",
            "PR reviews submitted in a period, split by reviewer type (human, bot, AI agent), with shares.",
            {
                **DATE_PROPS,
                "actor_type": {"type": "string", "enum": ["all", "human", "bot", "ai_agent"]},
            },
            _validate_reviews,
            _run_reviews,
        ),
        Entry(
            "pull_request_flow",
            "Pull requests opened and merged in a period, optionally for one author type.",
            {**DATE_PROPS, "author_type": {"type": "string", "enum": list(AUTHOR_TYPES)}},
            _validate_prs,
            _run_prs,
        ),
        Entry(
            "pipeline_health",
            "Whether the data can be trusted: load completeness, contract quarantine, duplicates, PR lifecycle "
            "completeness, intermittently captured event types.",
            {},
            _validate_none,
            _run_health,
        ),
        Entry(
            "metric_definition",
            "What counts as an active developer, and why that definition was chosen over the alternatives.",
            {},
            _validate_none,
            _run_definition,
        ),
    ]
}
