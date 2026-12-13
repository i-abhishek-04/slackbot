"""Tests for the monthly client report: KPIs, periods, highlights, Excel file and request parsing."""

import datetime as dt
import io

import pytest
from openpyxl import load_workbook

from magnus_pulse.analytics.kpis import (
    available_months,
    client_month_report,
    client_names,
    report_period,
)
from magnus_pulse.analytics.reports import (
    SUMMARY_HEADER_ROW,
    build_excel,
    excel_filename,
    parse_report_request,
)

LAST_DAY = dt.date(2026, 12, 13)


@pytest.fixture(scope="module")
def smile_nov(read_engine):
    return client_month_report(read_engine, "SmileCraft Dental", 2026, 11)


@pytest.fixture(scope="module")
def aranya_nov(read_engine):
    return client_month_report(read_engine, "Aranya Skin Co.", 2026, 11)


# --- Periods -----------------------------------------------------------------------------

def test_full_month_compares_with_whole_previous_month():
    p = report_period(2026, 11, LAST_DAY)
    assert (p.start, p.end, p.prev_start, p.prev_end) == (
        dt.date(2026, 11, 1), dt.date(2026, 11, 30), dt.date(2026, 10, 1), dt.date(2026, 10, 31))
    assert not p.is_partial and p.label == "November 2026"


def test_current_month_compares_like_for_like():
    p = report_period(2026, 12, LAST_DAY)
    assert p.is_partial
    assert (p.prev_start, p.prev_end) == (dt.date(2026, 11, 1), dt.date(2026, 11, 13))
    assert p.label == "1–13 Dec 2026 (month to date)"


def test_partial_month_handles_shorter_previous_month():
    p = report_period(2026, 3, dt.date(2026, 3, 30))  # 1-30 Mar vs February (28 days)
    assert p.prev_end == dt.date(2026, 2, 28)


def test_available_months_newest_first(read_engine):
    months = available_months(read_engine)
    assert months[0] == (2026, 12) and months[-1] == (2026, 6) and len(months) == 7


# --- KPI numbers match a direct Pandas calculation -------------------------------------------

def test_totals_match_the_raw_data(smile_nov, data):
    ads = data["ad_metrics_daily"].merge(data["campaigns"], left_on="campaign_id", right_on="id")
    ads = ads[(ads["client_id"] == 2) & (ads["date"] >= dt.date(2026, 11, 1)) & (ads["date"] <= dt.date(2026, 11, 30))]
    assert smile_nov.totals["spend"] == pytest.approx(ads["spend"].sum())
    assert smile_nov.totals["leads"] == ads["leads"].sum()
    kpis = smile_nov.kpis.set_index("metric")["this_period"]
    assert kpis["Cost per lead (CPL)"] == pytest.approx(ads["spend"].sum() / ads["leads"].sum())


def test_leads_and_sales_clients_get_different_kpis(smile_nov, aranya_nov):
    assert "Cost per lead (CPL)" in set(smile_nov.kpis["metric"]) and "ROAS" not in set(smile_nov.kpis["metric"])
    assert "ROAS" in set(aranya_nov.kpis["metric"]) and "Leads" not in set(aranya_nov.kpis["metric"])


def test_first_month_has_no_comparison(read_engine):
    june = client_month_report(read_engine, "SmileCraft Dental", 2026, 6)
    assert june.kpis["previous_period"].isna().all() and june.kpis["change_pct"].isna().all()


def test_highlights_are_built_from_the_numbers(smile_nov):
    text = "\n".join(smile_nov.highlights)
    assert "Leads: **931**" in text
    assert "Most efficient campaign: **SmileCraft | Meta | Free Dental Checkup**" in text
    assert "“dentist near me” climbed from position 12 to 5" in text


def test_unknown_client_is_an_error(read_engine):
    with pytest.raises(ValueError):
        client_month_report(read_engine, "Nobody Ltd", 2026, 11)


# --- The Excel file ------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def smile_xlsx(smile_nov):
    return load_workbook(io.BytesIO(build_excel(smile_nov)))


def test_workbook_has_all_sheets_and_charts(smile_xlsx):
    assert smile_xlsx.sheetnames == ["Summary", "Campaigns", "Daily", "SEO", "Website traffic"]
    assert len(smile_xlsx["Summary"]._charts) == 2  # daily spend + daily leads
    assert len(smile_xlsx["Campaigns"]._charts) == 1  # CPL by campaign


def test_derived_numbers_are_live_formulas(smile_xlsx):
    summary, campaigns = smile_xlsx["Summary"], smile_xlsx["Campaigns"]
    first = SUMMARY_HEADER_ROW + 1
    labels = {summary.cell(r, 1).value: r for r in range(first, first + 9)}
    assert summary.cell(labels["Ad spend"], 2).value == "=Campaigns!F5"  # links to Campaigns total
    cpl = labels["Cost per lead (CPL)"]
    assert summary.cell(cpl, 2).value == f'=IFERROR(B{labels["Ad spend"]}/B{labels["Leads"]},"")'
    assert summary.cell(cpl, 4).value == f'=IFERROR((B{cpl}-C{cpl})/C{cpl},"")'
    assert campaigns["A5"].value == "Total" and campaigns["F5"].value == "=SUM(F2:F4)"


def test_values_and_formats(smile_xlsx, smile_nov):
    campaigns = smile_xlsx["Campaigns"]
    assert sum(campaigns.cell(r, 6).value for r in range(2, 5)) == pytest.approx(smile_nov.totals["spend"])
    assert "₹" in campaigns["F2"].number_format  # rupees, Indian grouping
    assert campaigns["I2"].number_format == "0.0%"  # CTR
    assert campaigns["A2"].font.name == "Arial"


def test_excel_filename_is_safe(aranya_nov):
    assert excel_filename(aranya_nov) == "Aranya_Skin_Co._2026-11_report.xlsx"


# --- "November report for SmileCraft" ---------------------------------------------------------------

@pytest.mark.parametrize("text, client, month", [
    ("November report for SmileCraft Dental", "SmileCraft Dental", (2026, 11)),
    ("report for aranya last month", "Aranya Skin Co.", (2026, 11)),
    ("skyline dec", "Skyline Habitat Developers", (2026, 12)),
    ("Smilecraft dentl report october 2026", "SmileCraft Dental", (2026, 10)),  # typo
    ("vidya path nov", "VidyaPath Learning", (2026, 11)),                        # split name
    ("ledgerloop sept", "LedgerLoop", (2026, 9)),
    ("woodnest this month", "WoodNest Furniture", (2026, 12)),
])
def test_parse_report_request(read_engine, text, client, month):
    req = parse_report_request(text, client_names(read_engine), available_months(read_engine))
    assert req.ok and req.client == client and (req.year, req.month) == month


def test_parse_report_request_explains_problems(read_engine):
    clients, months = client_names(read_engine), available_months(read_engine)
    unknown = parse_report_request("November report for Client A", clients, months)
    assert not unknown.ok and "Which client?" in unknown.problems[0]
    no_data = parse_report_request("ironcore march", clients, months)
    assert no_data.client == "IronCore Fitness Studio" and "no data for March" in no_data.problems[0]
