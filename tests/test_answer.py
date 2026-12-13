"""Tests for the answer writer, follow-up memory, rate limit and number formatting."""

import pandas as pd
import pytest

from magnus_pulse.analytics.kpis import format_inr
from magnus_pulse.core.answer import (
    find_unverified_numbers,
    fallback_summary,
    split_suggestion,
    write_answer,
)
from magnus_pulse.core.assistant import ask
from magnus_pulse.core.llm import FakeLLM
from magnus_pulse.core.memory import ConversationMemory
from magnus_pulse.core.nl_to_sql import QueryOutcome
from magnus_pulse.core.rate_limit import RateLimiter
from magnus_pulse.data.db import get_engine

CPL_TABLE = pd.DataFrame({
    "client": ["Skyline Habitat Developers", "LedgerLoop"],
    "cost_per_lead": [632.81, 420.88],
    "leads": [428, 318],
})


def ok_outcome(df=CPL_TABLE, question="Worst Meta CPL last month?"):
    return QueryOutcome(question=question, status="ok", sql="SELECT 1", data=df)


# --- Number verification (the "never invent numbers" rule) ------------------------

@pytest.mark.parametrize("text", [
    "Skyline had the worst CPL at ₹632.81 from 428 leads.",
    "Skyline's CPL was about ₹633.",                 # rounded is fine
    "LedgerLoop came second at ₹420.9.",             # rounded to 1 decimal is fine
    "There are 2 clients in the list.",              # small counts are ignored
    "Between 2026-11-01 and 2026-11-30 in 2026...",  # dates and years are ignored
])
def test_numbers_from_the_table_are_verified(text):
    assert find_unverified_numbers(text, CPL_TABLE) == []


def test_invented_numbers_are_flagged():
    text = "Skyline's CPL was ₹632.81, up 38% from ₹458.50 the month before."
    assert find_unverified_numbers(text, CPL_TABLE) == ["38", "458.50"]


def test_indian_commas_are_understood():
    df = pd.DataFrame({"total_spend": [632810.5]})
    assert find_unverified_numbers("Total spend was ₹6,32,810.50.", df) == []


def test_ratio_written_as_percentage_is_verified():
    df = pd.DataFrame({"ctr": [0.0123]})
    assert find_unverified_numbers("CTR was 1.23%.", df) == []


def test_negative_numbers_are_verified_and_sign_flips_flagged():
    df = pd.DataFrame({"change_pct": [-28.5], "pos_gain": [28.5]})
    assert find_unverified_numbers("Organic traffic changed by -28.5%.", df) == []
    assert find_unverified_numbers("Organic traffic dropped 28.5%.", df) == []
    assert find_unverified_numbers("Wrong sign: -632.81.", df) == ["-632.81"]
    assert find_unverified_numbers("Positive only table: -28.5%.", pd.DataFrame({"gain": [28.5]})) == ["-28.5"]


# --- Writing the answer --------------------------------------------------------------

def test_answer_is_labelled_and_suggestion_split_off():
    llm = FakeLLM(["**Skyline Habitat Developers** had the worst CPL at **₹632.81**.\n"
                   "Suggestion: Review the lead form targeting."])
    answer = write_answer(ok_outcome(), llm)
    assert answer.kind == "data" and answer.label == "📊 Calculated from data"
    assert answer.text == "**Skyline Habitat Developers** had the worst CPL at **₹632.81**."
    assert answer.suggestion == "Review the lead form targeting."
    assert answer.unverified_numbers == []


def test_llm_only_sees_the_result_rows():
    llm = FakeLLM(["Fine."])
    write_answer(ok_outcome(), llm)
    sent = llm.calls[0][1][0].content
    assert "Skyline Habitat Developers,632.81,428" in sent
    assert "SELECT" not in sent  # no SQL, no schema: just question + rows


def test_falls_back_to_plain_answer_when_llm_fails():
    answer = write_answer(ok_outcome(pd.DataFrame({"total_leads": [1055]})), FakeLLM([]))
    assert answer.text == "The result is **1,055**."
    assert answer.kind == "data" and not answer.used_llm


@pytest.mark.parametrize("status, kind", [("cannot_answer", "info"), ("rejected", "error"), ("error", "error")])
def test_failures_are_explained_without_the_llm(status, kind):
    llm = FakeLLM([])
    answer = write_answer(QueryOutcome(question="q", status=status, message="Reason."), llm)
    assert answer.kind == kind and "Reason." in answer.text
    assert llm.calls == []


def test_empty_result_says_so_plainly():
    answer = write_answer(ok_outcome(CPL_TABLE.iloc[0:0]), FakeLLM([]))
    assert answer.text == "No matching data was found for that question."


def test_split_suggestion_without_suggestion():
    assert split_suggestion("Just the facts.") == ("Just the facts.", None)


def test_fallback_summary_for_many_rows():
    assert fallback_summary(CPL_TABLE) == "Found 2 rows. See the table below."


# --- ask() end to end, with memory ------------------------------------------------------

def test_ask_remembers_turns_for_follow_ups(scratch_db_url):
    read_engine = get_engine(scratch_db_url, read_only=True)
    write_engine = get_engine(scratch_db_url)
    memory = ConversationMemory(max_turns=2)
    llm = FakeLLM(["```sql\nSELECT COUNT(*) AS n FROM clients\n```", "There are **8** clients."])
    result = ask("How many clients?", llm, memory, read_engine=read_engine, write_engine=write_engine)
    assert result.answer.text == "There are **8** clients."
    assert len(memory) == 1
    assert [m.role for m in memory.history()] == ["user", "assistant"]


def test_memory_keeps_only_recent_successful_turns():
    memory = ConversationMemory(max_turns=2)
    for i in range(3):
        memory.add(QueryOutcome(question=f"q{i}", status="ok", sql="SELECT 1"))
    memory.add(QueryOutcome(question="broken", status="error", message="x"))
    assert [m.content for m in memory.history() if m.role == "user"] == ["q1", "q2"]


# --- Rate limit -------------------------------------------------------------------------

def test_rate_limit_per_minute_and_per_session():
    now = [0.0]
    limiter = RateLimiter(per_minute=2, per_session=3, clock=lambda: now[0])
    assert limiter.allow() is None and limiter.allow() is None
    assert "wait" in limiter.allow()          # 3rd question within a minute
    now[0] = 61
    assert limiter.allow() is None            # a minute later: allowed again
    assert "demo limit" in limiter.allow()    # session total reached


# --- Formatting -------------------------------------------------------------------------

@pytest.mark.parametrize("amount, expected", [
    (999, "₹999"), (632810.7, "₹6,32,811"), (12345678, "₹1,23,45,678"), (-1500, "-₹1,500"),
])
def test_format_inr(amount, expected):
    assert format_inr(amount) == expected


def test_daily_limit_is_shared_and_resets_each_day():
    import datetime as dt
    import threading

    from magnus_pulse.core.rate_limit import DailyLimiter

    day = [dt.date(2026, 12, 13)]
    limiter = DailyLimiter(per_day=50, today=lambda: day[0])
    results = []
    threads = [threading.Thread(target=lambda: results.append(limiter.allow())) for _ in range(80)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(None) == 50  # exactly the budget, even with 80 visitors at once
    assert "budget for today" in limiter.allow()
    day[0] = dt.date(2026, 12, 14)
    assert limiter.allow() is None  # a new day, a new budget
