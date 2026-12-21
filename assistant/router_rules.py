"""Deterministic router: the default, needs no API key.

Maps a question to a catalog entry and parameters with keyword rules and date
parsing. When it is not confident, it refuses instead of guessing.
"""

from __future__ import annotations

import re
from datetime import date

from .catalog import Refusal, Window

MONTHS = {
    m: i
    for i, names in enumerate(
        [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
         ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
         ("dec", "december")],
        start=1,
    )
    for m in names
}

# Things the warehouse does not model. Checked first so that e.g.
# "forecast active developers" is refused rather than answered with history.
UNSUPPORTED = re.compile(
    r"\b(forecast|predict(ion|ed)?|projection|next (week|month|year)|tomorrow|future|"
    r"revenue|mrr|arr|churn|retention|price|pricing|cost|salary|salaries|sentiment|nps|"
    r"why did .* (quit|leave)|who is the best)\b"
)
WEEKLY_DISTINCT = re.compile(r"\b(weekly|monthly|unique|distinct|total)\b.*\b(active|developers?|users?)\b|"
                             r"\b(active|developers?)\b.*\b(this|the|per) (week|month)\b.*\b(unique|distinct|total)\b")


def parse_dates(q: str, window: Window) -> list[date]:
    found: list[date] = []
    for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", q):
        found.append(date(int(y), int(m), int(d)))
    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))
    for mon, day, year in re.findall(rf"\b({month_names})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", q):
        found.append(date(int(year) if year else window.first.year, MONTHS[mon], int(day)))
    for day, mon, year in re.findall(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_names})\b(?:,?\s+(\d{{4}}))?", q):
        found.append(date(int(year) if year else window.first.year, MONTHS[mon], int(day)))
    return sorted(set(found))


def _date_params(dates: list[date]) -> dict:
    if not dates:
        return {"start_date": None, "end_date": None}
    return {"start_date": dates[0], "end_date": dates[-1]}


def route(question: str, window: Window) -> tuple[str, dict] | Refusal:
    q = question.lower().strip()
    if not q:
        return Refusal("out_of_scope", "Ask a question about developer activity in the warehouse.")

    if UNSUPPORTED.search(q):
        return Refusal(
            "unsupported_concept",
            "That isn't something this warehouse measures. It holds historical GitHub activity only: no "
            "forecasts, money, retention or sentiment. I won't estimate it.",
        )

    try:
        dates = parse_dates(q, window)
    except ValueError:
        return Refusal("out_of_scope", "I couldn't read that date. Use YYYY-MM-DD, e.g. " + window.first.isoformat() + ".")
    dp = _date_params(dates)

    def has(*words):
        return any(re.search(rf"\b{w}", q) for w in words)

    if has("trust", "data quality", "quality", "quarantin", "pipeline", "fresh", "missing", "complete",
           "health", "duplicate", "reliab"):
        return "pipeline_health", {}

    if has("defin", "what is an active", "what counts", "what does .*active.* mean", "how do you count",
           "how is .* counted", "why not count", "why don.t you count", "why .* push", "canonical"):
        return "metric_definition", {}

    if has("why .*(lower|different|smaller|less)", "gap", "excluded", "exclusion", "breakdown", "break down",
           "reconcil", "lower than"):
        return "active_developer_gap", dp

    if has("review"):
        actor = "ai_agent" if has("ai\\b", "agents?\\b", "llms?\\b", "copilot") else \
                "bot" if has("bot") else "human" if has("human", "people", "person") else "all"
        return "review_activity", {**dp, "actor_type": actor}

    if has("pull request", "prs?\\b", "merged", "merges", "opened"):
        author = "ai_agent" if has("ai\\b", "agents?\\b", "llms?\\b", "copilot") else "bot" if has("bot") else \
                 "human" if has("human", "people") else "all"
        return "pull_request_flow", {**dp, "author_type": author}

    if has("active", "developers?", "devs?\\b", "contributors?", "users?"):
        if WEEKLY_DISTINCT.search(q):
            return Refusal(
                "not_a_governed_metric",
                "There is no governed weekly (or total) distinct active-developer metric, and daily distinct "
                "counts can't be added together. I can give daily values for a date range instead.",
            )
        if has("includ.* bot", "with bots", "bots included", "all actors", "any event", "everyone", "naive"):
            definition = "any_event"
        elif has("push", "shipp", "commit"):
            definition = "code_shippers"
        elif has("star", "fork") or (has("human") and has("any")):
            definition = "humans_any_event"
        else:
            definition = "canonical"
        return "active_developers", {**dp, "definition": definition}

    return Refusal(
        "out_of_scope",
        "I can only answer from the warehouse's governed metrics: daily active developers, why that count "
        "excludes some actors on a given day, PR reviews by reviewer type (human / bot / AI agent), pull "
        "requests opened and merged, pipeline health, and what the active-developer definition is.",
    )


class RulesRouter:
    name = "rules"

    def route(self, question: str, window: Window):
        return route(question, window)

    def phrase(self, question: str, draft: str):
        return None, []
