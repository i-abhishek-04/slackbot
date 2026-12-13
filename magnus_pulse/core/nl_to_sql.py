"""Natural language -> SQL -> safety check -> results.

The flow for one question:

    question
      -> build_system_prompt()   schema + rules + ready-made date ranges
      -> llm.complete()          the LLM writes one SQL query
      -> extract_sql()           pull the SQL out of the reply
      -> check_sql()             the SQL guard (see sql_guard.py)
      -> run_select()            run it on the READ-ONLY connection, with a timeout
      -> log_question()          record what happened in audit_log

If the SQL is rejected by the guard or fails in the database, we send the
error back to the LLM once and let it correct itself ("self-repair").

Design choice: the LLM is bad at calendar arithmetic, so we never ask it
what "last week" means. We work out the exact dates in Python and put them
in the prompt.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
from dataclasses import dataclass
from typing import Literal

import pandas as pd
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError

from magnus_pulse.core.llm import LLMError, LLMProvider, Message
from magnus_pulse.core.sql_guard import check_sql
from magnus_pulse.data.db import QueryTimeout, get_engine, log_question, run_select
from magnus_pulse.data.models import AdMetricDaily, Client
from magnus_pulse.data.schema import schema_for_llm

logger = logging.getLogger(__name__)

Status = Literal["ok", "cannot_answer", "rejected", "error"]


@dataclass
class QueryOutcome:
    """Everything the UI (or terminal) needs to show for one question."""

    question: str
    status: Status
    sql: str | None = None  # the exact SQL that ran (or was attempted)
    data: pd.DataFrame | None = None  # result rows when status == "ok"
    message: str | None = None  # explanation when status != "ok"
    attempts: int = 0  # LLM calls used (1, or 2 after a self-repair)
    duration_ms: int = 0

    def as_history(self) -> list[Message]:
        """This turn as two chat messages, so a follow-up question has context."""
        if self.status == "ok" and self.sql:
            reply = f"```sql\n{self.sql}\n```"
        else:
            reply = f"CANNOT_ANSWER: {self.message}"
        return [Message("user", self.question), Message("assistant", reply)]


# ---------------------------------------------------------------------------
# Prompt building
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are a careful data analyst at a digital marketing agency in India.
Write ONE SQLite query that answers the user's question using ONLY the tables below.

How to reply:
- Reply with the SQL inside a single ```sql code block and nothing else.
- If these tables cannot answer the question, reply exactly:
  CANNOT_ANSWER: <one short sentence explaining what data is missing>

SQL rules:
- Read-only: a single SELECT (WITH ... SELECT is fine). Never modify data.
- Use only the tables and columns listed below. Put text values in single quotes.
- Dates are TEXT in 'YYYY-MM-DD' format. Use the exact date ranges given below;
  never use date('now') or CURRENT_DATE.
- Compute ratios from sums, guarding against division by zero, for example:
  CPL (cost per lead) = SUM(spend) / NULLIF(SUM(leads), 0)
  ROAS = SUM(revenue) / NULLIF(SUM(spend), 0)
  CTR = 1.0 * SUM(clicks) / NULLIF(SUM(impressions), 0)
  CPC = SUM(spend) / NULLIF(SUM(clicks), 0)
- Round money (INR) to 2 decimals and percentages to 1 decimal.
- Show client and campaign names, not just ids. Give every computed column a clear
  snake_case alias (e.g. total_spend, cost_per_lead).
- For "which/best/worst" questions, return a ranked list (most relevant first) with the
  metric, so the answer can be checked against the alternatives.
- For trends or comparisons over time, return one row per period
  (e.g. strftime('%Y-%m', date) AS month), ordered by period.
- platform values are 'google_ads' and 'meta_ads' ("Meta" = Facebook/Instagram ads).
- SEO: lower position is better. Ranking changes compare positions between dates.
- If the question follows on from earlier messages ("that client", "its campaigns"),
  use the conversation to resolve what it refers to.

Clients (exact names): {client_names}

Dates. The data runs from {first_date} to {today}. Treat {today} ({weekday}) as today.
{date_ranges}

Tables:
{schema}
"""


def date_ranges(today: dt.date) -> dict[str, tuple[dt.date, dt.date]]:
    """Exact start/end dates for common phrases, relative to `today` (inclusive)."""
    this_week_start = today - dt.timedelta(days=today.weekday())  # Monday
    this_month_start = today.replace(day=1)
    last_month_end = this_month_start - dt.timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    three_months_start = (last_month_start - dt.timedelta(days=1)).replace(day=1)
    three_months_start = (three_months_start - dt.timedelta(days=1)).replace(day=1)
    return {
        "today": (today, today),
        "yesterday": (today - dt.timedelta(days=1), today - dt.timedelta(days=1)),
        "this week (Mon-Sun)": (this_week_start, today),
        "last week (previous Mon-Sun)": (
            this_week_start - dt.timedelta(days=7),
            this_week_start - dt.timedelta(days=1),
        ),
        "last 7 days": (today - dt.timedelta(days=6), today),
        "last 30 days": (today - dt.timedelta(days=29), today),
        "this month (month to date)": (this_month_start, today),
        "last month": (last_month_start, last_month_end),
        "last 3 months (the 3 most recent full months)": (three_months_start, last_month_end),
    }


def build_system_prompt(engine: Engine | None = None) -> str:
    """Fill the prompt template with the schema, client names and date ranges."""
    engine = engine or get_engine(read_only=True)
    with engine.connect() as conn:
        first_date, today = conn.execute(
            select(func.min(AdMetricDaily.date), func.max(AdMetricDaily.date))
        ).one()
        names = conn.execute(select(Client.name).order_by(Client.name)).scalars().all()

    if today is None:
        raise RuntimeError("The database has no data. Run: python -m magnus_pulse.data.seed_synthetic")

    ranges = "\n".join(
        f"- {label}: {start} to {end}" if start != end else f"- {label}: {start}"
        for label, (start, end) in date_ranges(today).items()
    )
    return SYSTEM_PROMPT.format(
        client_names=", ".join(f"'{n}'" for n in names),
        first_date=first_date,
        today=today,
        weekday=today.strftime("%A"),
        date_ranges=ranges,
        schema=schema_for_llm(),
    )


# ---------------------------------------------------------------------------
# Reading the LLM's reply
# ---------------------------------------------------------------------------
_CODE_BLOCK = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_CANNOT = re.compile(r"CANNOT_ANSWER\s*:?\s*(.*)", re.DOTALL | re.IGNORECASE)


def extract_sql(reply: str) -> tuple[str | None, str | None]:
    """Return (sql, None), or (None, reason) if the LLM said CANNOT_ANSWER, or (None, None)."""
    text = reply.strip()

    cannot = _CANNOT.search(text)
    if cannot and not _CODE_BLOCK.search(text):
        reason = cannot.group(1).strip().strip("`").strip()
        return None, reason or "The available data cannot answer this question."

    block = _CODE_BLOCK.search(text)
    if block:
        return block.group(1).strip() or None, None

    if re.match(r"(SELECT|WITH)\b", text, re.IGNORECASE):
        return text, None
    return None, None


# ---------------------------------------------------------------------------
# The full pipeline
# ---------------------------------------------------------------------------
def run_question(
    question: str,
    llm: LLMProvider,
    history: list[Message] | None = None,
    read_engine: Engine | None = None,
    write_engine: Engine | None = None,
    session_id: str | None = None,
    max_attempts: int = 2,
) -> QueryOutcome:
    """Answer `question` with SQL. Never raises for normal failures: check `.status`."""
    started = time.monotonic()
    read_engine = read_engine or get_engine(read_only=True)
    write_engine = write_engine or get_engine()

    def finish(status: Status, **kwargs) -> QueryOutcome:
        outcome = QueryOutcome(
            question=question,
            status=status,
            duration_ms=int((time.monotonic() - started) * 1000),
            **kwargs,
        )
        _audit(write_engine, outcome, session_id)
        return outcome

    try:
        system = build_system_prompt(read_engine)
    except Exception as e:
        return finish("error", message=f"Database problem: {e}")

    messages = list(history or []) + [Message("user", question)]
    status: Status = "error"
    problem = "The AI did not return a SQL query."
    sql: str | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            reply = llm.complete(system, messages)
        except LLMError as e:
            return finish("error", sql=sql, message=str(e), attempts=attempt)
        messages.append(Message("assistant", reply))

        sql, cannot = extract_sql(reply)
        if cannot:
            return finish("cannot_answer", message=cannot, attempts=attempt)

        if sql is None:
            status, problem = "error", "The AI did not return a SQL query."
        else:
            guard = check_sql(sql)
            if not guard.ok:
                status, problem = "rejected", f"Blocked by the safety check: {guard.reason}"
            else:
                sql = guard.sql
                try:
                    data = run_select(sql, read_engine)
                except QueryTimeout as e:
                    return finish("error", sql=sql, message=str(e), attempts=attempt)
                except SQLAlchemyError as e:
                    status, problem = "error", f"The database rejected the query: {_short_db_error(e)}"
                else:
                    return finish("ok", sql=sql, data=data, attempts=attempt)

        # Self-repair: show the LLM what went wrong and let it try again.
        messages.append(Message(
            "user",
            f"That did not work. {problem}\n"
            "Reply with a corrected query in a ```sql block, or CANNOT_ANSWER: <reason>.",
        ))

    return finish(status, sql=sql, message=problem, attempts=max_attempts)


def _short_db_error(e: SQLAlchemyError) -> str:
    original = getattr(e, "orig", None)
    return str(original or e).splitlines()[0][:200]


def _audit(engine: Engine, outcome: QueryOutcome, session_id: str | None) -> None:
    """Record the outcome. A logging failure must never break the user's answer."""
    try:
        log_question(
            engine,
            question=outcome.question,
            status=outcome.status,
            generated_sql=outcome.sql,
            error_message=outcome.message if outcome.status != "ok" else None,
            row_count=len(outcome.data) if outcome.data is not None else None,
            duration_ms=outcome.duration_ms,
            session_id=session_id,
        )
    except Exception:
        logger.warning("Could not write to audit_log", exc_info=True)
