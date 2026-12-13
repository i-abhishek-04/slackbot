"""Home page. Run the app from the repo root with:

    streamlit run app/Home.py

Streamlit finds the other pages automatically in app/pages/.
"""

import common  # first: sets up imports, database and LLM
import streamlit as st

from magnus_pulse.analytics.kpis import data_overview, format_inr

common.page_setup("Home", "📈")
read_engine, _ = common.get_engines()
overview = data_overview(read_engine)

st.title("📈 Magnus Pulse")
st.markdown(
    "#### Answers about your clients' marketing, in seconds, not spreadsheets.\n"
    "An AI analytics assistant for a digital marketing agency: ask questions about "
    "Google Ads, Meta Ads, SEO and website traffic in plain English, and see the numbers, "
    "the chart and the exact SQL behind every answer."
)

cols = st.columns(4)
cols[0].metric("Clients", overview.clients)
cols[1].metric("Active campaigns", overview.active_campaigns)
cols[2].metric("Ad spend, last 30 days", format_inr(overview.spend_last_30_days))
cols[3].metric("Leads, last 30 days", f"{overview.leads_last_30_days:,}")
st.caption(f"Data from {overview.first_date:%d %b %Y} to {overview.last_date:%d %b %Y}. "
           "Clients and numbers are synthetic, generated for this demo.")

st.divider()
features = [
    ("💬 Ask", "Ask questions in plain English. Get an answer, a chart, the data and the SQL.",
     "pages/1_Ask.py"),
    ("🩺 Weekly Pulse", "Automatic health check across all clients: what changed this week.",
     "pages/2_Weekly_Pulse.py"),
    ("📄 Reports", "One-click monthly client reports with KPIs, charts and an Excel export.",
     "pages/3_Reports.py"),
    ("🗂️ Data", "Import campaign exports, add clients, reset the demo data.", "pages/4_Data.py"),
]
for col, (title, text, page) in zip(st.columns(4), features):
    with col.container(border=True, height="stretch"):
        st.markdown(f"**{title}**")
        st.caption(text)
        if page:
            st.page_link(page, label="Open", icon="➡️")
        else:
            st.caption("Coming soon")

st.divider()
st.markdown(
    "**How answers stay trustworthy**\n"
    "- 📊 Numbers come only from database queries. The AI explains them; it never invents them.\n"
    "- 🔒 Every AI-written query passes a SQL safety check and runs on a read-only connection.\n"
    "- 🔍 Every answer shows its SQL and data, so anyone can check it."
)
