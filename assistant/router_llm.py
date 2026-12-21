"""Optional LLM router (Claude). Used only when credentials are available.

The model sees one tool per catalog entry plus `cannot_answer`. Its only job is
to pick a tool and fill typed parameters (dates and enums). It never sees SQL,
never writes SQL and never supplies numbers. Every parameter it returns goes
through the same validation as the rule-based router.

Optionally it also rephrases the template answer. The rephrasing goes through
the number-grounding check (assistant/grounding.py), and if it contains any
number the template answer didn't, it is discarded.
"""

from __future__ import annotations

import os
from datetime import date

from .catalog import CATALOG, Refusal, Window
from .grounding import numbers_in, ungrounded_numbers

DEFAULT_MODEL = "claude-opus-5-5"

CANNOT_ANSWER = {
    "name": "cannot_answer",
    "description": "Call this when no other tool answers the question exactly: anything not in the catalog "
    "(forecasts, money, retention, sentiment, other datasets), dates outside the loaded window, or totals "
    "of daily distinct counts across days.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"reason": {"type": "string", "description": "One sentence on why it can't be answered."}},
        "required": ["reason"],
        "additionalProperties": False,
    },
}


def build_tools() -> list[dict]:
    tools = []
    for entry in CATALOG.values():
        tools.append(
            {
                "name": entry.name,
                "description": entry.description,
                "strict": True,
                "input_schema": {
                    "type": "object",
                    "properties": entry.properties,
                    "required": list(entry.properties),
                    "additionalProperties": False,
                },
            }
        )
    tools.append(CANNOT_ANSWER)
    return tools


def system_prompt(window: Window) -> str:
    return (
        "You route questions about a developer-activity data warehouse to exactly one tool. "
        f"Loaded data covers {window.first.isoformat()} to {window.last.isoformat()} (UTC). "
        "Always call exactly one tool; never answer in text. "
        "If no date is given, use the whole loaded window. For a single day, set start_date and end_date to the same day. "
        "Use the canonical definition unless the user explicitly asks for another one. "
        "If the question cannot be answered exactly by one tool, call cannot_answer; do not approximate."
    )


PHRASING_SYSTEM = (
    "Rewrite the draft answer for a non-technical reader in at most three sentences. "
    "Use only numbers that appear in the draft, written the same way. Do not add totals, averages, differences, "
    "roundings or any other number. Keep dates in YYYY-MM-DD form."
)


class LLMRouter:
    name = "llm"

    def __init__(self, client=None, model: str | None = None, rephrase: bool = True):
        if client is None:
            import anthropic  # optional dependency: pip install -r requirements-llm.txt

            client = anthropic.Anthropic()
        self.client = client
        self.model = model or os.environ.get("ASSISTANT_MODEL", DEFAULT_MODEL)
        self.rephrase = rephrase

    def _create(self, **kwargs):
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=4096,
            # Opus 5.5 always thinks; routing is simple, so keep effort low.
            output_config={"effort": "low"},
            # Server-side refusal fallback, routed by refusal category.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            **kwargs,
        )

    def route(self, question: str, window: Window):
        resp = self._create(
            system=system_prompt(window),
            tools=build_tools(),
            # Forced tool choice is rejected on this model; auto + strict schemas + the prompt instead.
            tool_choice={"type": "auto"},
            messages=[{"role": "user", "content": question}],
        )
        if resp.stop_reason == "refusal":
            return Refusal("llm_declined", "The model declined this request.")
        call = next((b for b in resp.content if getattr(b, "type", None) == "tool_use"), None)
        if call is None:
            # No tool call means no grounded answer: refuse rather than relay free text.
            return Refusal("llm_declined", "I couldn't map that question to a governed metric.")
        if call.name == "cannot_answer":
            return Refusal("llm_declined", str(call.input.get("reason", "Not answerable from the warehouse.")))
        if call.name not in CATALOG:
            return Refusal("llm_declined", "The model picked a tool that isn't in the catalog.")
        params = dict(call.input)
        for key in ("start_date", "end_date"):
            if isinstance(params.get(key), str):
                try:
                    params[key] = date.fromisoformat(params[key])
                except ValueError:
                    return Refusal("out_of_scope", f"Invalid date {params[key]!r}.")
        return call.name, params

    def phrase(self, question: str, draft: str) -> tuple[str | None, list]:
        """Return (rephrased text or None, ungrounded numbers found)."""
        if not self.rephrase:
            return None, []
        resp = self._create(
            system=PHRASING_SYSTEM,
            messages=[{"role": "user", "content": f"Question: {question}\n\nDraft answer: {draft}"}],
        )
        if resp.stop_reason != "end_turn":
            return None, []
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
        if not text:
            return None, []
        bad = ungrounded_numbers(text, numbers_in(draft))
        return (None, bad) if bad else (text, [])


def llm_available() -> bool:
    """Auto mode uses the LLM only when a credential env var is set and the SDK is installed.
    (ASSISTANT_ROUTER=llm forces it, e.g. after `ant auth login`.)"""
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True
