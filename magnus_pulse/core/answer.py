"""Turn query results into a short, trustworthy answer in plain English.

Trust rules from the brief, and how this file enforces them:

* "Numbers must come from query results, never invented."
  The LLM only sees the result table and is told not to calculate new
  numbers. Afterwards `find_unverified_numbers()` checks every number in the
  answer against the table, and the UI shows a warning if any don't match.
* "Label answers: Calculated from data vs AI suggestion."
  The factual part and the optional "Suggestion:" line are kept separate
  so the UI can label each one.
* "If the data can't answer the question, say so plainly."
  Failures and CANNOT_ANSWER become a clear message, written without an LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from magnus_pulse.core.llm import LLMError, LLMProvider, Message
from magnus_pulse.core.nl_to_sql import QueryOutcome

DATA_LABEL = "📊 Calculated from data"
SUGGESTION_LABEL = "💡 AI suggestion"
MAX_ROWS_FOR_LLM = 50  # the LLM sees at most this many result rows

ANSWER_PROMPT = """You explain database query results to a busy account manager at an
Indian digital marketing agency.

Rules:
- Answer the question in 1-3 short sentences.
- Use ONLY numbers that appear in the result table. Do not calculate new numbers
  (no totals, averages, differences or percentage changes) unless they are in the table.
- Write money with the rupee sign and commas, e.g. ₹6,32,810.50. Do not write "lakh" or "crore".
- A ratio column such as a CTR of 0.0123 may be written as 1.23%.
- Use client and campaign names exactly as they appear in the table.
- If the table is empty or does not answer the question, say so plainly.
- No headings, no tables. You may put the key number in **bold**.
- Optionally end with ONE practical marketing suggestion on its own line, starting with
  "Suggestion:". It must not contain any numbers. Skip it if nothing useful comes to mind.
"""


@dataclass
class Answer:
    text: str
    kind: Literal["data", "info", "error"]  # data = from query results
    suggestion: str | None = None
    unverified_numbers: list[str] = field(default_factory=list)
    used_llm: bool = False

    @property
    def label(self) -> str:
        return {"data": DATA_LABEL, "info": "ℹ️ Not in the data", "error": "⚠️ Could not answer"}[self.kind]


def write_answer(outcome: QueryOutcome, llm: LLMProvider) -> Answer:
    """Write the human answer for a QueryOutcome (uses the LLM only when there is data)."""
    if outcome.status == "cannot_answer":
        return Answer(f"I can't answer that from the data we have. {outcome.message}", kind="info")
    if outcome.status == "rejected":
        return Answer(f"I couldn't build a safe query for that question. {outcome.message}", kind="error")
    if outcome.status == "error":
        return Answer(outcome.message or "Something went wrong.", kind="error")

    df = outcome.data
    if df is None or df.empty:
        return Answer("No matching data was found for that question.", kind="data")

    try:
        reply = llm.complete(ANSWER_PROMPT, [Message("user", _answer_request(outcome.question, df))])
    except LLMError:
        return Answer(fallback_summary(df), kind="data")  # still a correct, if plain, answer

    text, suggestion = split_suggestion(reply)
    unverified = find_unverified_numbers(reply, df, outcome.question)
    return Answer(text, kind="data", suggestion=suggestion, unverified_numbers=unverified, used_llm=True)


def _answer_request(question: str, df: pd.DataFrame) -> str:
    shown = df.head(MAX_ROWS_FOR_LLM).round(2)
    note = f", first {MAX_ROWS_FOR_LLM} shown" if len(df) > MAX_ROWS_FOR_LLM else ""
    return f"Question: {question}\n\nResult table ({len(df)} rows{note}):\n{shown.to_csv(index=False)}"


def split_suggestion(reply: str) -> tuple[str, str | None]:
    """Separate the factual text from an optional final 'Suggestion:' line."""
    match = re.search(r"^\s*\**suggestion\**\s*:\s*(.+)", reply, re.IGNORECASE | re.MULTILINE | re.DOTALL)
    if not match:
        return reply.strip(), None
    return reply[: match.start()].strip(), match.group(1).strip() or None


def fallback_summary(df: pd.DataFrame) -> str:
    """A plain answer that needs no LLM (used when the LLM is unavailable)."""
    if df.shape == (1, 1):
        return f"The result is **{_fmt(df.iat[0, 0])}**."
    if len(df) == 1:
        parts = ", ".join(f"{col}: {_fmt(val)}" for col, val in df.iloc[0].items())
        return f"Result: {parts}."
    return f"Found {len(df)} rows. See the table below."


def _fmt(value) -> str:
    if isinstance(value, (bool, np.bool_)):
        return str(value)
    if isinstance(value, (int, np.integer)):
        return f"{int(value):,}"
    if isinstance(value, (float, np.floating)):
        return f"{float(value):,.2f}"
    return str(value)


# ---------------------------------------------------------------------------
# Number verification
# ---------------------------------------------------------------------------
_DATES = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b")
_NUMBERS = re.compile(r"(?<![\d.])-?\d[\d,]*(?:\.\d+)?")


def find_unverified_numbers(text: str, df: pd.DataFrame, question: str = "") -> list[str]:
    """Numbers in `text` that don't match any value in `df` (allowing for rounding).

    Ignored on purpose: dates, years and small whole numbers (1-31), which are
    usually days, counts or ranks rather than measured values.
    """
    known = _numbers_in_table(df) + [float(len(df))]
    known += [_to_float(n) for n in _NUMBERS.findall(_DATES.sub(" ", question))]

    unverified: list[str] = []
    for raw in _NUMBERS.findall(_DATES.sub(" ", text)):
        raw = raw.rstrip(",")
        value = _to_float(raw)
        if value.is_integer() and (abs(value) <= 31 or 1900 <= value <= 2100):
            continue
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        tolerance = 0.5 * 10 ** -decimals + 1e-9  # "₹633" matches 632.81; "5.3" matches 5.26
        # Unsigned numbers in prose (e.g. "dropped 28.5%") can match negative table values (-28.5).
        candidates = known if raw.startswith("-") else known + [abs(k) for k in known]
        if not any(abs(k - value) <= tolerance or abs(k * 100 - value) <= tolerance for k in candidates):
            if raw not in unverified:
                unverified.append(raw)
    return unverified


def _numbers_in_table(df: pd.DataFrame) -> list[float]:
    values = pd.to_numeric(df.to_numpy().ravel(), errors="coerce")
    return [float(v) for v in values if pd.notna(v)]


def _to_float(raw: str) -> float:
    return float(raw.replace(",", ""))
