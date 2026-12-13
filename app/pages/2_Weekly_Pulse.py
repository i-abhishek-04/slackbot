"""Weekly Pulse page: an automatic health check across all clients.

The numbers and alerts come from analytics/anomalies.py (plain Pandas rules).
The AI summary comes from core/pulse.py and only explains those numbers.
"""

import datetime as dt

import common  # first: sets up imports, database and LLM
import pandas as pd
import streamlit as st

from magnus_pulse.analytics.anomalies import Alert, Thresholds, available_weeks, weekly_pulse
from magnus_pulse.analytics.kpis import format_inr
from magnus_pulse.core.pulse import SUMMARY_LABEL, alerts_as_text, summarize_pulse

BADGES = {"critical": ("Critical", "red"), "warning": ("Needs attention", "orange"),
          "good": ("Good news", "green"), "info": ("FYI", "blue")}

common.page_setup("Weekly Pulse", "🩺")
read_engine, _ = common.get_engines()
llm, _ = common.get_llm()
state = st.session_state
state.setdefault("pulse_summaries", {})  # alert text -> summary, so we call the AI once per week


def week_label(week_end: dt.date) -> str:
    return f"{week_end - dt.timedelta(days=6):%d %b} – {week_end:%d %b %Y}"


def alert_card(alert: Alert) -> None:
    with st.container(border=True):
        label, color = BADGES[alert.severity]
        st.badge(label, color=color)
        st.markdown(f"**{alert.icon} {alert.title}**")
        st.caption(alert.detail)


def delta(now: float, before: float) -> str | None:
    return f"{(now - before) / before * 100:+.1f}%" if before else None


# --- Page --------------------------------------------------------------------------------
st.title("🩺 Weekly Pulse")
weeks = available_weeks(read_engine)
week_end = st.selectbox("Week", weeks, format_func=lambda w: week_label(w) + (" (latest)" if w == weeks[0] else ""))
report = weekly_pulse(read_engine, week_end)
st.caption(f"This week ({report.week_start:%d %b} – {report.week_end:%d %b}) compared with "
           f"the week before ({report.prev_start:%d %b} – {report.prev_end:%d %b}). "
           "All numbers are calculated by code from the database.")

t = report.totals
cols = st.columns(4)
cols[0].metric("Ad spend", format_inr(t["spend_this"]), delta(t["spend_this"], t["spend_last"]),
               delta_color="off")
cols[1].metric("Leads", f"{t['leads_this']:,.0f}", delta(t["leads_this"], t["leads_last"]))
cols[2].metric("Ad revenue", format_inr(t["revenue_this"]), delta(t["revenue_this"], t["revenue_last"]))
cols[3].metric("Alerts needing attention", len(report.attention))

# --- AI summary (cached per week, so revisiting a week costs no extra AI calls) ---------
with st.container(border=True):
    key = alerts_as_text(report)
    if key not in state.pulse_summaries:
        blocked = common.check_ai_quota() if llm else None
        with st.spinner("Writing the summary..."):
            state.pulse_summaries[key] = summarize_pulse(report, None if blocked else llm)
    summary = state.pulse_summaries[key]
    st.caption(SUMMARY_LABEL if summary.used_llm else "📊 Summary of the alerts (AI not available, built by code)")
    st.markdown(summary.text)
    if summary.unverified_numbers:
        st.warning("Check before sharing: these numbers in the summary don't appear in the alerts: "
                   + ", ".join(summary.unverified_numbers), icon="⚠️")

# --- Alert cards --------------------------------------------------------------------------
left, right = st.columns(2)
with left:
    st.subheader(f"Needs attention ({len(report.attention)})")
    for alert in report.attention:
        alert_card(alert)
    if not report.attention:
        st.success("Nothing needs attention this week.", icon="✅")
with right:
    st.subheader(f"Good news ({len(report.good_news)})")
    for alert in report.good_news:
        alert_card(alert)
if report.info:
    with st.expander(f"💸 Budget pacing notes ({len(report.info)})"):
        for alert in report.info:
            alert_card(alert)

# --- Scorecard ----------------------------------------------------------------------------
st.subheader("Client scorecard")
pct = "{:+.1f}%".format
FORMATS = {
    "spend": format_inr, "spend_change_pct": pct, "leads": "{:,.0f}".format,
    "leads_change_pct": pct, "cpl": "₹{:,.2f}".format, "cpl_change_pct": pct, "roas": "{:.2f}x".format,
    "roas_change_pct": pct, "organic_sessions": "{:,.0f}".format, "organic_change_pct": pct,
    "avg_seo_position": "{:.1f}".format,
}
# Format as text so blank cells (e.g. CPL for a sales client) show "–" instead of "None".
display = report.scorecard.copy()
for col, fmt in FORMATS.items():
    display[col] = report.scorecard[col].map(lambda v, f=fmt: "–" if pd.isna(v) else f(v))
right = lambda label, **kw: st.column_config.TextColumn(label, alignment="right", **kw)  # noqa: E731
st.dataframe(
    display,
    hide_index=True,
    column_config={
        "client": st.column_config.TextColumn("Client", pinned=True), "goal": "Goal",
        "spend": right("Spend"), "spend_change_pct": right("Spend Δ"), "leads": right("Leads"),
        "leads_change_pct": right("Leads Δ"), "cpl": right("CPL"), "cpl_change_pct": right("CPL Δ"),
        "roas": right("ROAS"), "roas_change_pct": right("ROAS Δ"), "organic_sessions": right("Organic sessions"),
        "organic_change_pct": right("Organic Δ"), "avg_seo_position": right("Avg SEO position", help="Lower is better"),
    },
)
st.download_button("Download scorecard (CSV)", report.scorecard.to_csv(index=False).encode("utf-8"),
                   file_name=f"weekly_pulse_{report.week_end}.csv", mime="text/csv", on_click="ignore")

th = Thresholds()
with st.expander("How are alerts decided?"):
    st.markdown(
        f"- **Cost per lead** (per client and platform) up or down **{th.cpl_change:.0%}** or more\n"
        f"- **Leads** down **{th.leads_change:.0%}** or more\n"
        f"- **ROAS** (sales clients) up or down **{th.roas_change:.0%}** or more; plus the week's best ROAS\n"
        f"- **Organic traffic** down **{th.organic_drop:.0%}** or up **{th.organic_rise:.0%}** or more\n"
        f"- **Ad spend** changed **{th.spend_change:.0%}** or more (budget pacing)\n"
        f"- **SEO**: average keyword position moved **{th.seo_positions:.0f}+ places** in {th.seo_weeks} weeks\n"
        f"- A change of twice the threshold is marked **critical**. Rules need at least "
        f"{th.min_leads} leads, {th.min_orders} orders or {th.min_sessions} sessions, "
        "so small numbers don't cause false alarms."
    )
