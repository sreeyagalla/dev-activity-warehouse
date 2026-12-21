"""Number grounding: the check that keeps invented numbers out of answers.

Every answer is first rendered from query results by a fixed template. If an
LLM later rephrases it, the rephrasing may only use numbers that already appear
in the template answer. Any other number (a rounding the template didn't make,
a total it didn't state, a made-up figure) rejects the rephrasing, and the
template answer is used instead.
"""

from __future__ import annotations

import re
from decimal import Decimal

ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> list[Decimal]:
    """All numbers in text, as Decimals. ISO dates are not numbers; thousands separators are ignored."""
    stripped = ISO_DATE.sub(" ", text)
    out = []
    for match in NUMBER.findall(stripped):
        token = match.replace(",", "")
        try:
            out.append(Decimal(token).normalize())
        except ArithmeticError:
            continue
    return out


def ungrounded_numbers(candidate: str, allowed: list[Decimal]) -> list[Decimal]:
    """Numbers in candidate that are not in allowed (compared by value: 31,638 == 31638 == 31638.0)."""
    allowed_set = {a.normalize() for a in allowed}
    return [n for n in numbers_in(candidate) if n not in allowed_set]


def row_values(rows: list[dict]) -> list[Decimal]:
    """Every numeric value in the query results, plus the roundings and
    percentage forms a template is allowed to show."""
    vals: list[Decimal] = []
    for row in rows:
        for v in row.values():
            if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
                continue
            d = Decimal(str(v))
            vals.append(d.normalize())
            for places in (0, 1, 2):
                vals.append(round(d, places).normalize())
                vals.append(round(d * 100, places).normalize())
    return vals
