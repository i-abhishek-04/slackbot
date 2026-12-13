"""Tests for automatic chart selection."""

import pandas as pd

from magnus_pulse.analytics.charts import ChartSpec, choose_chart, make_chart


def test_single_value_gets_no_chart():
    assert choose_chart(pd.DataFrame({"total_leads": [1055]})) is None


def test_ranking_gets_horizontal_bar_of_first_measure_only():
    df = pd.DataFrame({"client": ["A", "B", "C"], "cost_per_lead": [600.0, 400.0, 200.0],
                       "leads": [10, 20, 30]})
    # spend and leads are different units -> one measure, never two y-axes
    assert choose_chart(df) == ChartSpec("hbar", "client", ["cost_per_lead"])


def test_long_monthly_comparison_gets_grouped_bars_by_platform():
    df = pd.DataFrame({"month": ["2026-09", "2026-09", "2026-10", "2026-10"],
                       "platform": ["google_ads", "meta_ads"] * 2, "spend": [1.0, 2.0, 3.0, 4.0]})
    assert choose_chart(df) == ChartSpec("bar", "month", ["spend"], color="platform")


def test_wide_columns_of_the_same_measure_are_drawn_together():
    df = pd.DataFrame({"month": [f"2026-{m:02d}" for m in range(6, 13)],
                       "google_spend": range(7), "meta_spend": range(7)})
    assert choose_chart(df) == ChartSpec("line", "month", ["google_spend", "meta_spend"])


def test_daily_series_gets_line_chart_with_date_axis():
    df = pd.DataFrame({"date": pd.date_range("2026-11-01", periods=30).strftime("%Y-%m-%d"),
                       "sessions": range(30)})
    fig = make_chart(df)
    assert fig.data[0].type == "scatter" and fig.data[0].mode == "lines+markers"
    assert fig.layout.xaxis.type != "category"


def test_month_labels_stay_as_written():
    df = pd.DataFrame({"month": ["2026-09", "2026-10", "2026-11"], "spend": [1, 2, 3]})
    assert make_chart(df).layout.xaxis.type == "category"


def test_seo_positions_are_drawn_with_1_at_the_top():
    df = pd.DataFrame({"date": ["2026-11-01", "2026-11-08", "2026-11-15"], "position": [9, 6, 4]})
    assert make_chart(df).layout.yaxis.autorange == "reversed"


def test_text_only_table_gets_no_chart():
    assert choose_chart(pd.DataFrame({"name": ["a", "b"], "status": ["active", "paused"]})) is None


def test_ids_are_not_treated_as_measures():
    assert choose_chart(pd.DataFrame({"id": [1, 2], "client_id": [3, 4], "name": ["a", "b"]})) is None


def test_same_name_keeps_same_colour():
    df = pd.DataFrame({"month": ["2026-10", "2026-11"] * 2, "platform": ["meta_ads"] * 2 + ["google_ads"] * 2,
                       "spend": [1, 2, 3, 4]})
    colours = {trace.name: trace.marker.color for trace in make_chart(df).data}
    swapped = {trace.name: trace.marker.color for trace in make_chart(df.iloc[::-1]).data}
    assert colours == swapped
