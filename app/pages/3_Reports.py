"""Reports page: a monthly client report, previewed on screen and downloadable as Excel.

Everything is calculated by analytics/kpis.py (Pandas) and written to Excel by
analytics/reports.py. No AI is used here, so reports are instant, free and
always the same for the same data.
"""

import calendar

import common  # first: sets up imports, database and LLM
import streamlit as st

from magnus_pulse.analytics.charts import make_chart
from magnus_pulse.analytics.kpis import available_months, client_month_report, client_names, format_inr
from magnus_pulse.analytics.reports import build_excel, excel_filename, parse_report_request

common.page_setup("Reports", "📄")
read_engine, _ = common.get_engines()
clients = client_names(read_engine)
months = available_months(read_engine)  # newest first; months[0] is the current, unfinished month

state = st.session_state
state.setdefault("report_client", clients[0])
state.setdefault("report_month", months[1] if len(months) > 1 else months[0])  # last full month


def month_label(ym: tuple[int, int]) -> str:
    return f"{calendar.month_name[ym[1]]} {ym[0]}" + (" (month to date)" if ym == months[0] else "")


def apply_typed_request() -> None:
    """Runs when the text box changes: fill the two dropdowns from the typed request."""
    req = parse_report_request(state.report_request, clients, months)
    if req.client:
        state.report_client = req.client
    if req.month:
        state.report_month = (req.year, req.month)
    state.report_problems = req.problems


# KPI tiles per client type: (metric, how to show it, delta colouring)
TILES = {
    "leads": [("Ad spend", "inr", "off"), ("Leads", "count", "normal"),
              ("Cost per lead (CPL)", "inr2", "inverse"), ("Qualified leads", "count", "normal"),
              ("CTR", "pct", "normal")],
    "sales": [("Ad spend", "inr", "off"), ("Revenue", "inr", "normal"), ("ROAS", "x", "normal"),
              ("Orders", "count", "normal"), ("Average order value", "inr2", "normal")],
}


def show(value, kind: str) -> str:
    if value is None or value != value:  # None or NaN (e.g. CPL with 0 leads)
        return "–"
    return {"inr": format_inr(value), "inr2": format_inr(value, 2), "count": f"{value:,.0f}",
            "pct": f"{value:.2%}", "x": f"{value:.2f}x"}[kind]


# --- Page ---------------------------------------------------------------------------------
st.title("📄 Client reports")
st.text_input("Type a request", key="report_request", on_change=apply_typed_request,
              placeholder="e.g. “November report for SmileCraft” or “Aranya last month”")
for problem in state.get("report_problems", []):
    st.warning(problem, icon="🤔")

left, right = st.columns(2)
left.selectbox("Client", clients, key="report_client")
right.selectbox("Month", months, key="report_month", format_func=month_label)

report = client_month_report(read_engine, state.report_client, *state.report_month)
c, period = report.client, report.period

st.divider()
head, download = st.columns([3, 1], vertical_alignment="center")
head.subheader(f"{c['name']} · {period.label}")
head.caption(f"{c['industry']} · {c['city']} · Account manager: {c['account_manager']} · "
             f"compared with {period.prev_label}")
download.download_button(
    "⬇️ Download Excel report",
    build_excel(report),
    file_name=excel_filename(report),
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    type="primary",
    on_click="ignore",
    width="stretch",
)

if report.campaigns.empty:
    st.info(f"No ad data for {c['name']} in {period.label} yet. "
            "Import a Google Ads or Meta export on the **Data** page.", icon="📭")
    st.stop()

kpis = report.kpis.set_index("metric")
for col, (metric, kind, colour) in zip(st.columns(5), TILES[c["business_goal"]]):
    value, change = kpis.loc[metric, "this_period"], kpis.loc[metric, "change_pct"]
    has_change = change is not None and change == change  # (NaN != NaN)
    col.metric(metric, show(value, kind), f"{change:+.1f}%" if has_change else None, delta_color=colour)

st.markdown("**Highlights** · 📊 calculated from data")
st.markdown("\n".join(f"- {h}" for h in report.highlights))

result_col, result_title = ("leads", "Daily leads") if report.is_leads_client else ("revenue", "Daily revenue (₹)")
chart_left, chart_right = st.columns(2)
for col, cols, title in ((chart_left, ["date", "spend"], "Daily ad spend (₹)"),
                         (chart_right, ["date", result_col], result_title)):
    fig = make_chart(report.daily[cols], title=title)
    if fig is not None:
        col.plotly_chart(fig, key=f"daily_{cols[1]}")

tab_campaigns, tab_seo, tab_traffic = st.tabs(["Campaigns", "SEO keywords", "Website traffic"])
with tab_campaigns:
    efficiency = "cpl" if report.is_leads_client else "roas"
    fig = make_chart(report.campaigns[["campaign", efficiency]].dropna(),
                     title="Cost per lead by campaign (₹)" if efficiency == "cpl" else "ROAS by campaign")
    if fig is not None:
        st.plotly_chart(fig, key="campaign_efficiency")
    st.dataframe(
        report.campaigns, hide_index=True,
        column_order=["campaign", "platform", "status", "impressions", "clicks", "spend",
                      "leads" if report.is_leads_client else "revenue", "conversions", "ctr", "cpc", efficiency],
        column_config={
            "spend": st.column_config.NumberColumn("Spend (₹)", format="%.0f"),
            "revenue": st.column_config.NumberColumn("Revenue (₹)", format="%.0f"),
            "conversions": "Qualified leads" if report.is_leads_client else "Orders",
            "ctr": st.column_config.NumberColumn("CTR", format="percent"),
            "cpc": st.column_config.NumberColumn("CPC (₹)", format="%.2f"),
            "cpl": st.column_config.NumberColumn("CPL (₹)", format="%.2f"),
            "roas": st.column_config.NumberColumn("ROAS", format="%.2fx"),
        },
    )
with tab_seo:
    st.caption("Google position: 1 = top result. “change” = places gained this month (positive is better).")
    st.dataframe(report.seo, hide_index=True)
with tab_traffic:
    st.dataframe(report.traffic, hide_index=True, column_config={
        "change_pct": st.column_config.NumberColumn("Change vs previous", format="%+.1f%%")})
