"""Tests for the synthetic data generator and the database layer.

Run with:  pytest
No API key or internet needed.
"""

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from magnus_pulse.data.db import get_engine, table_row_counts
from magnus_pulse.data.seed_synthetic import (
    END_DATE,
    START_DATE,
    generate_synthetic_data,
    planted_story_metrics,
)


# Fixtures `data` and `db_url` come from tests/conftest.py.


# --- The generator -----------------------------------------------------------

def test_same_seed_gives_identical_data(data):
    again = generate_synthetic_data()
    for table in data:
        pd.testing.assert_frame_equal(data[table], again[table])


def test_shape_of_the_world(data):
    assert len(data["clients"]) == 8
    assert set(data["campaigns"]["platform"]) == {"google_ads", "meta_ads"}
    assert data["seo_keywords"]["is_near_me"].any()


def test_dates_cover_six_months(data):
    for table in ("ad_metrics_daily", "website_traffic_daily"):
        assert data[table]["date"].min() == START_DATE
        assert data[table]["date"].max() == END_DATE


def test_numbers_are_sane(data):
    ads = data["ad_metrics_daily"]
    numeric = ["impressions", "clicks", "spend", "leads", "conversions", "revenue"]
    assert (ads[numeric] >= 0).all().all()
    assert (ads["clicks"] <= ads["impressions"]).all()
    positions = data["seo_keywords"]["position"]
    assert positions.between(1, 100).all()


def test_campaigns_only_have_data_while_running(data):
    ads = data["ad_metrics_daily"].merge(
        data["campaigns"], left_on="campaign_id", right_on="id", suffixes=("", "_c")
    )
    assert (ads["date"] >= ads["start_date"]).all()
    ended = ads[ads["end_date"].notna()]
    assert (ended["date"] <= ended["end_date"]).all()


# --- The four planted stories -----------------------------------------------

def test_planted_stories_are_visible(data):
    s = planted_story_metrics(data)
    assert s["vidyapath_meta_cpl_change_pct"] > 25  # STORY 1: CPL spike
    assert s["smilecraft_avg_position_latest_week"] < s["smilecraft_avg_position_first_week"] - 15  # STORY 2
    assert s["ironcore_organic_change_pct"] < -15  # STORY 3: organic drop
    assert s["top_roas_client_this_week"] == "Aranya Skin Co."  # STORY 4
    assert s["top_roas_this_week"] > s["second_roas_this_week"] * 1.3  # ...and clearly on top


# --- The database ------------------------------------------------------------

def test_database_row_counts_match_generator(db_url, data):
    counts = table_row_counts(get_engine(db_url))
    for table, df in data.items():
        assert counts[table] == len(df)
    assert counts["audit_log"] == 0


def test_dates_are_stored_as_plain_iso_text(db_url):
    # LLM-written SQL will compare dates as text, e.g. date >= '2026-12-07'.
    with get_engine(db_url).connect() as conn:
        value = conn.execute(text("SELECT MAX(date) FROM ad_metrics_daily")).scalar_one()
    assert value == END_DATE.isoformat()


def test_read_only_engine_can_select(db_url):
    with get_engine(db_url, read_only=True).connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM clients")).scalar_one() == 8


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM clients",
        "UPDATE clients SET name = 'hacked'",
        "INSERT INTO audit_log (question, status) VALUES ('x', 'ok')",
        "DROP TABLE clients",
    ],
)
def test_read_only_engine_blocks_writes(db_url, sql):
    with get_engine(db_url, read_only=True).connect() as conn:
        with pytest.raises(OperationalError):
            conn.execute(text(sql))


def test_ensure_seeded_builds_a_missing_database_once(tmp_path):
    from magnus_pulse.data.seed_synthetic import ensure_seeded

    engine = get_engine(f"sqlite:///{tmp_path / 'new.db'}")
    assert ensure_seeded(engine) is True   # empty -> seeds
    assert ensure_seeded(engine) is False  # already there -> leaves it alone
    assert table_row_counts(engine)["clients"] == 8
    engine.dispose()
