"""Tests for importing campaign exports and for the Data page's client/campaign functions."""

import datetime as dt
import io

import pandas as pd
import pytest
from sqlalchemy import func, select

from magnus_pulse.analytics.kpis import client_month_report
from magnus_pulse.data.db import get_engine
from magnus_pulse.data.importer import (
    ImportFileError,
    map_columns,
    parse_dates,
    prepare_import,
    read_upload,
    run_import,
    sample_meta_export,
    template_csv,
    validate_export,
)
from magnus_pulse.data.manage import add_client, client_campaigns, recent_audit_log, update_campaign
from magnus_pulse.data.models import AdMetricDaily, Campaign


def csv(text: str) -> pd.DataFrame:
    return read_upload("export.csv", text.strip().encode("utf-8"))


@pytest.fixture(scope="module")
def engine(scratch_db_url):
    """These tests write, so they use their own scratch database."""
    return get_engine(scratch_db_url)


# --- Reading files -------------------------------------------------------------------------

def test_reads_excel_files():
    buffer = io.BytesIO()
    pd.DataFrame({"Day": [dt.datetime(2026, 10, 5)], "Campaign": ["X"], "Impr.": [100], "Clicks": [5],
                  "Cost": [50.0]}).to_excel(buffer, index=False)
    plan = validate_export(read_upload("export.xlsx", buffer.getvalue()), "google_ads")
    assert plan.ok and plan.data["date"].iloc[0] == dt.date(2026, 10, 5)


@pytest.mark.parametrize("name, content, message", [
    ("export.csv", b"", "empty"),
    ("export.pdf", b"%PDF-1.4", ".csv or .xlsx"),
    ("export.csv", b"Day,Campaign,Impr.,Clicks,Cost\n", "no data rows"),
])
def test_unreadable_files_get_clear_messages(name, content, message):
    with pytest.raises(ImportFileError, match=message):
        read_upload(name, content)


# --- Column names from different platforms ------------------------------------------------------

def test_google_ads_and_meta_column_names_are_recognised():
    google, missing = map_columns(["Day", "Campaign", "Impr.", "Clicks", "Cost", "Conversions", "Conv. value"])
    assert not missing and google["Impr."] == "impressions" and google["Conv. value"] == "revenue"
    meta, missing = map_columns(["Reporting starts", "Campaign name", "Impressions", "Link clicks",
                                 "Amount spent (INR)", "Leads"])
    assert not missing and meta["Amount spent (INR)"] == "spend" and meta["Link clicks"] == "clicks"


def test_missing_columns_are_named():
    plan = validate_export(csv("Day,Campaign,Clicks\n2026-10-01,X,5"))
    assert plan.errors == ["Missing required column(s): impressions, spend. Columns found: Day, Campaign, Clicks."]


# --- Dates ------------------------------------------------------------------------------------------

def test_dates_year_first_are_never_read_day_first():
    parsed = parse_dates(pd.Series(["2026-10-05", "05/10/2026", "2026/10/05", "5 Oct 2026",
                                    dt.datetime(2026, 10, 5), "31/13/2026"]))
    assert parsed.iloc[:5].dt.date.tolist() == [dt.date(2026, 10, 5)] * 5  # not 10 May!
    assert pd.isna(parsed.iloc[5])


# --- Validation finds every problem, with row numbers ------------------------------------------------

def test_every_problem_is_reported_with_spreadsheet_rows():
    plan = validate_export(csv("""
Day,Campaign,Impr.,Clicks,Cost,Platform
2026-10-01,A,100,10,"₹1,200.50",Google Ads
31/13/2026,A,50,5,-5,tiktok
2026-10-03,,x,5,10,google
"""))
    assert plan.errors == [
        "Dates not understood in row 3 (use e.g. 2026-10-31 or 31/10/2026).",
        "Campaign name is empty in row 4.",
        "Unknown platform in row 3 (use Google Ads or Meta).",
        "'impressions' is not a number in row 4.",
        "'spend' is negative in row 3.",
    ]


def test_money_formats_and_blank_cells_are_understood():
    plan = validate_export(csv("""
Day,Campaign,Impr.,Clicks,Cost,Conversions
2026-10-01,A,"1,000",10,"₹1,200.50",
2026-10-02,A,800,8,,2
"""), default_platform="meta_ads")
    assert plan.ok
    assert plan.data["spend"].tolist() == [1200.5, 0.0]
    assert plan.data["impressions"].tolist() == [1000, 800]
    assert plan.data["conversions"].tolist() == [0, 2]  # blank means 0
    assert (plan.data["platform"] == "meta_ads").all()


@pytest.mark.parametrize("body, message", [
    ("2026-10-01,A,100,200,10", "Clicks are higher than impressions in row 2"),
    ("2026-10-01,A,100,2.5,10", "'clicks' must be a whole number in row 2"),
    ("2026-10-01,A,100,5,10\n2026-10-01,A,90,4,9", "more than once in rows 2, 3"),
])
def test_impossible_numbers_and_duplicates_are_rejected(body, message):
    plan = validate_export(csv("Day,Campaign,Impr.,Clicks,Cost\n" + body), "google_ads")
    assert any(message in e for e in plan.errors)


def test_platform_is_needed_from_file_or_user():
    plan = validate_export(csv("Day,Campaign,Impr.,Clicks,Cost\n2026-10-01,A,100,5,10"))
    assert "no platform column" in plan.errors[0]


def test_template_is_a_valid_import():
    assert validate_export(read_upload("t.csv", template_csv())).ok


# --- Importing into the database -----------------------------------------------------------------

def test_sample_meta_export_imports_with_clear_message(engine, scratch_db_url):
    raw = read_upload("meta.csv", sample_meta_export())
    plan = prepare_import(raw, engine, "SmileCraft Dental", default_platform="meta_ads")
    assert plan.ok and plan.new_campaigns == ["SmileCraft | Meta | Diwali Smile Offer"]

    result = run_import(plan, engine)
    assert result.message == "Imported 31 rows for SmileCraft Dental, Oct 2026 (1 new campaign)."

    with engine.connect() as conn:
        campaign = conn.execute(select(Campaign).where(Campaign.name == "SmileCraft | Meta | Diwali Smile Offer")).one()
    assert campaign.objective == "leads" and campaign.status == "active"  # from the client's goal
    # ...and the October report now includes it
    report = client_month_report(get_engine(scratch_db_url, read_only=True), "SmileCraft Dental", 2026, 10)
    assert "SmileCraft | Meta | Diwali Smile Offer" in set(report.campaigns["campaign"])


def test_reimporting_replaces_rows_instead_of_double_counting(engine):
    raw = csv("Day,Campaign,Impr.,Clicks,Cost,Leads\n2026-10-01,SmileCraft | Search | Retest,100,5,500,2\n"
              "2026-10-02,SmileCraft | Search | Retest,100,5,500,2")
    run_import(prepare_import(raw, engine, "SmileCraft Dental", "google_ads"), engine)

    fixed = csv("Day,Campaign,Impr.,Clicks,Cost,Leads\n2026-10-01,SmileCraft | Search | Retest,120,6,600,3")
    plan = prepare_import(fixed, engine, "SmileCraft Dental", "google_ads")
    assert plan.rows_to_replace == 1  # only 1 Oct is in the corrected file
    result = run_import(plan, engine)
    assert result.message == "Imported 1 rows for SmileCraft Dental, Oct 2026 (1 earlier row replaced)."

    with engine.connect() as conn:
        rows = conn.execute(select(AdMetricDaily.date, AdMetricDaily.spend)
                            .join(Campaign, Campaign.id == AdMetricDaily.campaign_id)
                            .where(Campaign.name == "SmileCraft | Search | Retest")
                            .order_by(AdMetricDaily.date)).all()
    assert [(r.date.day, r.spend) for r in rows] == [(1, 600.0), (2, 500.0)]


def test_campaign_of_another_client_is_refused(engine):
    raw = csv("Day,Campaign,Impr.,Clicks,Cost\n2026-10-01,Aranya | Search | Brand,100,5,10")
    plan = prepare_import(raw, engine, "SmileCraft Dental", "google_ads")
    assert plan.errors == ["Campaign 'Aranya | Search | Brand' belongs to a different client."]
    with pytest.raises(ValueError):
        run_import(plan, engine)


def test_future_dates_give_a_warning(engine):
    raw = csv("Day,Campaign,Impr.,Clicks,Cost\n2026-12-20,SmileCraft | Search | Future,100,5,10")
    plan = prepare_import(raw, engine, "SmileCraft Dental", "google_ads")
    assert plan.ok and any("will move forward" in w for w in plan.warnings)


# --- Clients and campaigns --------------------------------------------------------------------------

def test_add_client_and_reject_duplicates(engine):
    add_client(engine, "Chai Point Cafe", "Cafe Chain", "Chennai", "sales", 150000, "Priya Sharma")
    with pytest.raises(ValueError, match="already exists"):
        add_client(engine, "chai point cafe", "Cafe", "Chennai", "sales", 1, "Priya")


def test_add_client_explains_every_missing_field(engine):
    with pytest.raises(ValueError) as e:
        add_client(engine, " ", "", "Pune", "leads", -5, "Rahul")
    assert str(e.value) == "Client name is required. Monthly budget can't be negative. Industry is required."


def test_update_campaign_sets_end_date_when_ended(engine):
    campaigns = client_campaigns(engine, "IronCore Fitness Studio")
    gym = campaigns[campaigns["name"] == "IronCore | Search | Gym Near Me"].iloc[0]
    message = update_campaign(engine, int(gym["id"]), "ended", 0)
    assert message == "Updated 'IronCore | Search | Gym Near Me': status active → ended, daily budget ₹0."
    updated = client_campaigns(engine, "IronCore Fitness Studio").set_index("name").loc[gym["name"]]
    assert updated["status"] == "ended" and updated["end_date"] == dt.date(2026, 12, 13)
    with pytest.raises(ValueError):
        update_campaign(engine, int(gym["id"]), "deleted", 10)


def test_recent_audit_log_is_newest_first(engine):
    from magnus_pulse.data.db import log_question
    log_question(engine, "first?", "ok")
    log_question(engine, "second?", "rejected")
    assert recent_audit_log(engine, limit=2)["question"].tolist() == ["second?", "first?"]


def test_import_count_matches_database(engine):
    with engine.connect() as conn:
        n = conn.execute(select(func.count()).select_from(AdMetricDaily)
                         .join(Campaign, Campaign.id == AdMetricDaily.campaign_id)
                         .where(Campaign.name == "SmileCraft | Meta | Diwali Smile Offer")).scalar_one()
    assert n == 31
