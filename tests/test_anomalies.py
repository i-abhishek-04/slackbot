"""Tests for the Weekly Pulse: anomaly rules, scorecard and AI summary."""

import datetime as dt

import pandas as pd
import pytest

from magnus_pulse.analytics.anomalies import (
    Thresholds,
    available_weeks,
    run_rules,
    weekly_pulse,
)
from magnus_pulse.core.llm import FakeLLM
from magnus_pulse.core.pulse import alerts_as_text, summarize_pulse

EMPTY_TRAFFIC = pd.DataFrame(columns=["client", "date", "source", "sessions", "period"])
EMPTY_SEO = pd.DataFrame(columns=["client", "date", "position"])


def ads_frame(rows):
    """rows: (client, platform, objective, period, spend, leads, conversions, revenue)"""
    cols = ["client", "platform", "objective", "period", "spend", "leads", "conversions", "revenue"]
    df = pd.DataFrame(rows, columns=cols)
    df["business_goal"] = df["objective"]
    return df


# --- The planted stories on the real synthetic data ----------------------------------

@pytest.fixture(scope="module")
def latest(read_engine):
    return weekly_pulse(read_engine)


def test_latest_week_flags_exactly_the_planted_stories(latest):
    found = {(a.client, a.metric, a.severity) for a in latest.alerts}
    assert found == {
        ("VidyaPath Learning", "cpl", "warning"),               # STORY 1
        ("SmileCraft Dental", "seo_position", "good"),          # STORY 2
        ("IronCore Fitness Studio", "organic_sessions", "warning"),  # STORY 3
        ("IronCore Fitness Studio", "seo_position", "warning"),      # ...and why
        ("Aranya Skin Co.", "roas_best", "good"),               # STORY 4
    }


def test_alert_text_carries_the_numbers(latest):
    cpl = next(a for a in latest.alerts if a.metric == "cpl")
    assert cpl.title == "VidyaPath Learning: Meta cost per lead up 44%"
    assert "₹201 → ₹289" in cpl.detail


def test_problems_are_listed_before_good_news(latest):
    severities = [a.severity for a in latest.alerts]
    assert severities == sorted(severities, key=["critical", "warning", "good", "info"].index)


def test_week_ranges(latest, read_engine):
    assert (latest.week_start, latest.week_end) == (dt.date(2026, 12, 7), dt.date(2026, 12, 13))
    assert (latest.prev_start, latest.prev_end) == (dt.date(2026, 11, 30), dt.date(2026, 12, 6))
    weeks = available_weeks(read_engine)
    assert weeks[0] == dt.date(2026, 12, 13) and len(weeks) == 25
    assert all(w.weekday() == 6 for w in weeks)  # every week ends on a Sunday


def test_scorecard_has_one_row_per_client_with_blanks_where_not_relevant(latest):
    card = latest.scorecard.set_index("client")
    assert len(card) == 8
    assert pd.isna(card.loc["Aranya Skin Co.", "cpl"])  # sales client: no CPL
    assert pd.isna(card.loc["SmileCraft Dental", "roas"])  # leads client: no ROAS
    assert card.loc["IronCore Fitness Studio", "organic_change_pct"] < -15


# --- Rules on tiny hand-made tables --------------------------------------------------------

def test_cpl_spike_is_flagged_and_doubling_is_critical():
    ads = ads_frame([
        ("A", "meta_ads", "leads", "last", 10000, 100, 10, 0),
        ("A", "meta_ads", "leads", "this", 10000, 75, 8, 0),    # CPL 100 -> 133 (+33%)
        ("B", "meta_ads", "leads", "last", 10000, 100, 10, 0),
        ("B", "meta_ads", "leads", "this", 10000, 40, 4, 0),    # CPL 100 -> 250 (+150%)
    ])
    alerts = {a.client: a for a in run_rules(ads, EMPTY_TRAFFIC, EMPTY_SEO) if a.metric == "cpl"}
    assert alerts["A"].severity == "warning" and alerts["A"].change_pct == 33.3
    assert alerts["B"].severity == "critical"


def test_small_volumes_never_raise_alerts():
    ads = ads_frame([
        ("Tiny", "google_ads", "leads", "last", 1000, 4, 1, 0),
        ("Tiny", "google_ads", "leads", "this", 1000, 1, 0, 0),  # -75% leads, but only 4 -> 1
    ])
    assert [a for a in run_rules(ads, EMPTY_TRAFFIC, EMPTY_SEO) if a.metric in ("cpl", "leads")] == []


def test_organic_rise_is_good_news():
    traffic = pd.DataFrame({
        "client": ["A", "A"], "date": [dt.date(2026, 1, 1)] * 2, "source": ["organic"] * 2,
        "sessions": [1000, 1300], "period": ["last", "this"],
    })
    alerts = run_rules(ads_frame([]), traffic, EMPTY_SEO)
    assert [(a.metric, a.severity, a.change_pct) for a in alerts] == [("organic_sessions", "good", 30.0)]


def test_thresholds_are_configurable():
    ads = ads_frame([
        ("A", "meta_ads", "leads", "last", 10000, 100, 10, 0),
        ("A", "meta_ads", "leads", "this", 10000, 85, 8, 0),  # CPL +17.6%
    ])
    assert not [a for a in run_rules(ads, EMPTY_TRAFFIC, EMPTY_SEO) if a.metric == "cpl"]
    strict = Thresholds(cpl_change=0.10)
    assert [a for a in run_rules(ads, EMPTY_TRAFFIC, EMPTY_SEO, strict) if a.metric == "cpl"]


def test_no_data_means_no_alerts():
    assert run_rules(ads_frame([]), EMPTY_TRAFFIC, EMPTY_SEO) == []


# --- AI summary ------------------------------------------------------------------------------

def test_summary_gets_only_the_computed_alerts(latest):
    llm = FakeLLM(["- VidyaPath Learning: Meta cost per lead up 44% (₹201 → ₹289).\n- Focus: fix the lead forms."])
    summary = summarize_pulse(latest, llm)
    sent = llm.calls[0][1][0].content
    assert sent == alerts_as_text(latest)
    assert "[WARNING] VidyaPath Learning: Meta cost per lead up 44%" in sent
    assert summary.used_llm and summary.unverified_numbers == []


def test_summary_flags_invented_numbers(latest):
    summary = summarize_pulse(latest, FakeLLM(["- VidyaPath's CPL rose 61% to ₹350."]))
    assert summary.unverified_numbers == ["61", "350"]


def test_summary_falls_back_without_ai(latest):
    summary = summarize_pulse(latest, FakeLLM([]))  # FakeLLM with no replies = AI failure
    assert not summary.used_llm
    assert summary.text.startswith("- VidyaPath Learning: Meta cost per lead up 44%.")
    assert summarize_pulse(latest, None).text == summary.text
