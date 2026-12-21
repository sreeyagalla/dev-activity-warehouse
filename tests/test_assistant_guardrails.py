"""Guardrails: refusals, read-only access, grounding checks, and the LLM path.

The LLM path is tested against a fake client that returns scripted responses
in the Anthropic SDK's shape, so no API key, network call or cost is involved.
These tests check what the code does with whatever the model returns; they do
not measure how well a real model routes questions.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import duckdb
import pytest

from assistant import catalog
from assistant.catalog import Window
from assistant.engine import GroundingError, ask, connect
from assistant.grounding import numbers_in, ungrounded_numbers
from assistant.router_llm import LLMRouter, build_tools
from assistant.router_rules import RulesRouter

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def window(warehouse):
    return Window.load(warehouse)


# --------------------------------------------------------------------------- #
# Grounding helpers (pure functions)
# --------------------------------------------------------------------------- #
def test_numbers_in_ignores_dates_and_separators():
    assert numbers_in("On 2026-12-03 there were 31,638 developers (64.8%).") == [Decimal("31638"), Decimal("64.8")]


def test_ungrounded_numbers_compares_by_value():
    allowed = numbers_in("31,638 of 48,788 (64.8%)")
    assert ungrounded_numbers("About 31638 out of 48788, i.e. 64.8%.", allowed) == []
    assert ungrounded_numbers("Roughly 32,000 developers, 65%.", allowed) == [Decimal("32000"), Decimal("65")]


# --------------------------------------------------------------------------- #
# Refusals: say so instead of guessing
# --------------------------------------------------------------------------- #
REFUSALS = {
    "Forecast active developers for next week": "unsupported_concept",
    "What is our revenue this month?": "unsupported_concept",
    "What's the churn rate?": "unsupported_concept",
    "How many active developers were there on 2025-01-01?": "date_out_of_window",
    "How many unique developers were active this week in total?": "not_a_governed_metric",
    "Why is the count lower than ours?": "needs_date",
    "DROP TABLE marts.fct_events": "out_of_scope",
    "What's the weather in Paris?": "out_of_scope",
    "": "out_of_scope",
}


@pytest.mark.parametrize("question, code", REFUSALS.items())
def test_refuses_unsupported_questions(warehouse, window, question, code):
    a = ask(question, warehouse, router=RulesRouter(), window=window)
    assert a.status == "refused"
    assert a.refusal_code == code
    assert a.sql == [] and a.rows == []  # no query ran
    assert numbers_in(a.text) == []  # a refusal states no figures (dates are not figures)


def test_every_answer_is_grounded_in_its_rows(warehouse, window):
    from assistant.grounding import row_values

    day = max(window.dates).isoformat()
    questions = [
        f"active developers on {day}", "active developers", f"active developers who pushed code on {day}",
        f"breakdown on {day}", "PR reviews by humans", "PR reviews by bots", "pull requests opened by AI agents",
        "is the pipeline healthy?", "how do you define an active developer?",
    ]
    for q in questions:
        a = ask(q, warehouse, router=RulesRouter(), window=window)
        assert a.status == "answered", q
        assert ungrounded_numbers(a.text, row_values(a.rows)) == [], q


def test_assistant_connection_is_read_only(warehouse):
    con = connect()
    try:
        with pytest.raises(duckdb.Error):
            con.execute("create table marts.should_not_exist as select 1")
    finally:
        con.close()


def test_broken_template_is_caught(warehouse, window, monkeypatch):
    """If a template ever states a number that isn't in its query results, the engine raises instead of answering."""
    entry = catalog.CATALOG["pipeline_health"]
    original = entry.run

    def bad_run(con, params):
        result = original(con, params)
        result.text += " Engagement grew 37%."
        return result

    monkeypatch.setattr(entry, "run", bad_run)
    with pytest.raises(GroundingError):
        ask("can I trust this data?", warehouse, router=RulesRouter(), window=window)


# --------------------------------------------------------------------------- #
# LLM router with a fake client
# --------------------------------------------------------------------------- #
class FakeClient:
    """Mimics client.beta.messages.create(...) and records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


def tool_call(name, **inputs):
    return SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(type="tool_use", name=name, input=inputs)])


def text_reply(text, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)])


def test_llm_request_shape(warehouse, window):
    day = window.last.isoformat()
    client = FakeClient([tool_call("active_developers", start_date=day, end_date=day, definition="canonical")])
    ask(f"active devs {day}?", warehouse, router=LLMRouter(client=client, rephrase=False), window=window)
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["tool_choice"] == {"type": "auto"}  # forced tool choice is rejected on this model
    assert req["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in req["betas"]
    assert window.first.isoformat() in req["system"] and window.last.isoformat() in req["system"]
    names = {t["name"] for t in req["tools"]}
    assert names == set(catalog.CATALOG) | {"cannot_answer"}
    for t in req["tools"]:
        schema = t["input_schema"]
        assert t["strict"] is True and schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        # the model only ever fills dates and enums; it is never offered SQL or numbers to supply
        for prop in schema["properties"].values():
            assert prop.get("format") == "date" or "enum" in prop or t["name"] == "cannot_answer"


def test_llm_route_gives_same_answer_as_rules(warehouse, window):
    day = window.last.isoformat()
    client = FakeClient([tool_call("active_developers", start_date=day, end_date=day, definition="canonical")])
    via_llm = ask(f"devs {day}", warehouse, router=LLMRouter(client=client, rephrase=False), window=window)
    via_rules = ask(f"active developers on {day}", warehouse, router=RulesRouter(), window=window)
    assert via_llm.router == "llm" and via_llm.status == "answered"
    assert via_llm.text == via_rules.text


@pytest.mark.parametrize(
    "response, code",
    [
        (tool_call("cannot_answer", reason="Forecasts are not in the catalog."), "llm_declined"),
        (text_reply("There were probably around 30,000 developers."), "llm_declined"),  # free text, no tool
        (SimpleNamespace(stop_reason="refusal", content=[]), "llm_declined"),
        (tool_call("run_sql", query="select 1"), "llm_declined"),  # not a catalog tool
        (tool_call("active_developers", start_date="2025-01-01", end_date="2025-01-01", definition="canonical"),
         "date_out_of_window"),
    ],
)
def test_llm_cannot_bypass_guardrails(warehouse, window, response, code):
    a = ask("anything", warehouse, router=LLMRouter(client=FakeClient([response]), rephrase=False), window=window)
    assert a.status == "refused" and a.refusal_code == code
    assert a.sql == []
    assert "30,000" not in a.text


def test_rephrasing_with_an_invented_number_is_rejected(warehouse, window):
    day = window.last.isoformat()
    client = FakeClient([
        tool_call("active_developers", start_date=day, end_date=day, definition="canonical"),
        text_reply(f"Activity was strong on {day}, up 12% on the day before."),
    ])
    a = ask(f"devs {day}", warehouse, router=LLMRouter(client=client), window=window)
    assert a.status == "answered"
    assert a.text == a.template_text  # fell back to the template
    assert Decimal("12") in a.rephrasing_rejected


def test_rephrasing_that_keeps_only_grounded_numbers_is_used(warehouse, window):
    day = window.last.isoformat()
    template = ask(f"active developers on {day}", warehouse, router=RulesRouter(), window=window).text
    count = template.split("There were ")[1].split(" ")[0]  # e.g. "24,904"
    rephrased = f"{count} people did real development work on GitHub on {day}."
    client = FakeClient([
        tool_call("active_developers", start_date=day, end_date=day, definition="canonical"),
        text_reply(rephrased),
    ])
    a = ask(f"devs {day}", warehouse, router=LLMRouter(client=client), window=window)
    assert a.text == rephrased and a.rephrasing_rejected == []


def test_tools_are_built_from_the_catalog():
    assert [t["name"] for t in build_tools()][:-1] == list(catalog.CATALOG)


# --------------------------------------------------------------------------- #
# Real Anthropic SDK, mock HTTP transport (no network, no key, no cost)
# --------------------------------------------------------------------------- #
def test_llm_router_through_the_real_sdk(warehouse, window):
    """Builds the real SDK request (catches wrong parameter names or shapes) and
    parses a canned API response. Runs when requirements-llm.txt is installed."""
    import json

    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    day = window.last.isoformat()
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.headers), json.loads(request.content)))
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [{"type": "tool_use", "id": "toolu_test", "name": "active_developers",
                         "input": {"start_date": day, "end_date": day, "definition": "canonical"}}],
        })

    client = anthropic.Anthropic(
        api_key="test-key-not-real", max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    a = ask(f"devs on {day}?", warehouse, router=LLMRouter(client=client, rephrase=False), window=window)
    assert a.status == "answered" and a.intent == "active_developers" and a.router == "llm"

    path, headers, body = seen[0]
    assert path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in headers.get("anthropic-beta", "")
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": "low"}
    assert body["tool_choice"] == {"type": "auto"}
    assert all(t["strict"] is True for t in body["tools"])
