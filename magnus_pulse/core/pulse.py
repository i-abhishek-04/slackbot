"""AI summary of the Weekly Pulse.

The division of labour is strict:
  * analytics/anomalies.py computes every number (Pandas, tested);
  * the LLM only receives those finished alerts as text and writes a short
    briefing. It is told not to calculate anything.

We then check that every number in the summary appears in the alerts we
sent. If the LLM is unavailable, a plain summary is built without it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from magnus_pulse.analytics.anomalies import PulseReport
from magnus_pulse.core.answer import find_unverified_numbers
from magnus_pulse.core.llm import LLMError, LLMProvider, Message

SUMMARY_LABEL = "💡 AI summary of the numbers above"

PULSE_PROMPT = """You are the analytics lead at an Indian digital marketing agency, writing the
Monday-morning briefing for account managers.

You receive alerts that were already calculated by code. Write 3 to 5 short bullet points
(each starting with "- "): the most urgent problems first, then the good news.
Rules:
- Use only numbers that appear in the alerts, written exactly as they appear. Do not calculate
  anything new.
- If two alerts about the same client look related, say so (e.g. falling rankings and
  falling organic traffic).
- Finish with one bullet starting "- Focus:" naming the single most important action this week.
- No headings, no introduction.
"""


@dataclass
class PulseSummary:
    text: str
    used_llm: bool
    unverified_numbers: list[str] = field(default_factory=list)


def alerts_as_text(report: PulseReport) -> str:
    """The exact text the LLM receives: the week, then one line per alert."""
    lines = [f"Week {report.week_start:%d %b} to {report.week_end:%d %b %Y}, "
             f"compared with {report.prev_start:%d %b} to {report.prev_end:%d %b}."]
    for a in report.alerts:
        lines.append(f"[{a.severity.upper()}] {a.title}. {a.detail}")
    if not report.alerts:
        lines.append("No alerts: every client is within normal ranges this week.")
    return "\n".join(lines)


def summarize_pulse(report: PulseReport, llm: LLMProvider | None) -> PulseSummary:
    source = alerts_as_text(report)
    if llm is not None:
        try:
            text = llm.complete(PULSE_PROMPT, [Message("user", source)]).strip()
            # Numbers in the alert text count as "known" (passed in as the question).
            unverified = find_unverified_numbers(text, pd.DataFrame(), question=source)
            return PulseSummary(text, used_llm=True, unverified_numbers=unverified)
        except LLMError:
            pass
    return PulseSummary(fallback_summary(report), used_llm=False)


def fallback_summary(report: PulseReport) -> str:
    """A plain summary without AI: the top problems and the top good news."""
    if not report.alerts:
        return "- Every client is within normal ranges this week."
    lines = [f"- {a.title}." for a in report.attention[:3]]
    lines += [f"- {a.title}." for a in report.good_news[:2]]
    return "\n".join(lines)
