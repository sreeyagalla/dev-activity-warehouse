"""Answer a question from the governed metrics, or refuse.

    question -> router (rules or LLM) -> catalog entry + params
             -> validation (dates in window, enums)        -> refusal if invalid
             -> fixed SQL on the dbt marts (read-only)      -> rows
             -> template answer from rows                   -> grounding check
             -> optional LLM rephrasing                     -> grounding check, else template
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

import duckdb

from .catalog import CATALOG, Refusal, Window
from .grounding import numbers_in, row_values, ungrounded_numbers
from .router_rules import RulesRouter

DEFAULT_DB = Path(__file__).resolve().parents[1] / "warehouse.duckdb"


class GroundingError(AssertionError):
    """A template produced a number not present in its query results. A bug, never shown to users."""


@dataclass
class Answer:
    status: str  # answered | refused
    text: str
    question: str
    router: str
    intent: str | None = None
    params: dict = field(default_factory=dict)
    definition: str | None = None
    caveats: list = field(default_factory=list)
    sql: list = field(default_factory=list)
    source_models: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    refusal_code: str | None = None
    template_text: str | None = None
    rephrasing_rejected: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["params"] = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in self.params.items()}
        d["rows"] = [{k: (float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, (int, bool)) else v)
                      for k, v in r.items()} for r in self.rows]
        d["rephrasing_rejected"] = [str(n) for n in self.rephrasing_rejected]
        return d


def connect(db_path: str | Path | None = None) -> duckdb.DuckDBPyConnection:
    path = Path(db_path or os.environ.get("WAREHOUSE_PATH", DEFAULT_DB))
    return duckdb.connect(str(path), read_only=True)  # the assistant can never write


def make_router(mode: str | None = None):
    mode = (mode or os.environ.get("ASSISTANT_ROUTER", "auto")).lower()
    if mode == "rules":
        return RulesRouter()
    from .router_llm import LLMRouter, llm_available

    if mode == "llm" or (mode == "auto" and llm_available()):
        return LLMRouter()
    return RulesRouter()


def ask(question: str, con: duckdb.DuckDBPyConnection, router=None, window: Window | None = None) -> Answer:
    router = router or RulesRouter()
    window = window or Window.load(con)

    routed = router.route(question, window)
    if isinstance(routed, Refusal):
        return Answer("refused", routed.message, question, router.name, refusal_code=routed.code)

    intent, raw_params = routed
    entry = CATALOG[intent]
    params = entry.validate(raw_params, window)
    if isinstance(params, Refusal):
        return Answer("refused", params.message, question, router.name, intent=intent, refusal_code=params.code)

    result = entry.run(con, params)

    bad = ungrounded_numbers(result.text, row_values(result.rows))
    if bad:
        raise GroundingError(f"template for {intent} produced numbers not in its results: {bad}")

    text, rejected = result.text, []
    rephrased, rejected = router.phrase(question, result.text)
    if rephrased:
        text = rephrased

    return Answer(
        status="answered",
        text=text,
        question=question,
        router=router.name,
        intent=intent,
        params=params,
        definition=result.definition,
        caveats=result.caveats,
        sql=result.sql,
        source_models=result.source_models,
        rows=result.rows,
        template_text=result.text,
        rephrasing_rejected=rejected,
    )


__all__ = ["Answer", "GroundingError", "ask", "connect", "make_router", "numbers_in"]
