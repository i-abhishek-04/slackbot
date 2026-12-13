"""Data page: import campaign exports, add clients, update campaigns, reset the demo, see the audit log.

All checks and database writes happen in magnus_pulse/data/importer.py and
magnus_pulse/data/manage.py. This file only draws the screen.
"""

import common  # first: sets up imports, database and LLM
import streamlit as st

from magnus_pulse.analytics.kpis import client_names
from magnus_pulse.data.importer import (
    ImportFileError,
    prepare_import,
    read_upload,
    run_import,
    sample_meta_export,
    template_csv,
)
from magnus_pulse.data.manage import add_client, client_campaigns, recent_audit_log, update_campaign
from magnus_pulse.data.models import BUSINESS_GOALS, CAMPAIGN_STATUSES
from magnus_pulse.data.seed_synthetic import seed_database

PLATFORM_CHOICES = {"Use the file's platform column": None, "Google Ads": "google_ads", "Meta Ads": "meta_ads"}

common.page_setup("Data", "🗂️")
read_engine, write_engine = common.get_engines()
state = st.session_state
state.setdefault("uploader_key", 0)

st.title("🗂️ Data")
st.caption("Bring in new numbers, manage clients and campaigns, or reset the demo.")

for key in ("data_success",):  # a message saved before the last rerun
    if key in state:
        st.success(state.pop(key), icon="✅")

tab_import, tab_client, tab_campaign, tab_admin = st.tabs(
    ["📥 Import export", "➕ Add client", "✏️ Update campaign", "♻️ Reset & audit log"])

# --- Import -------------------------------------------------------------------------------
with tab_import:
    st.markdown("Upload a daily **campaign export** from Google Ads or Meta Ads Manager (CSV or Excel). "
                "Common column names from both platforms are recognised automatically.")
    a, b = st.columns(2)
    a.download_button("Download blank template (CSV)", template_csv(), "magnus_pulse_template.csv",
                      "text/csv", on_click="ignore", width="stretch")
    b.download_button("Download a sample Meta export to try", sample_meta_export(),
                      "sample_meta_export_smilecraft_oct2026.csv", "text/csv", on_click="ignore",
                      width="stretch")

    clients = client_names(read_engine)
    c1, c2 = st.columns(2)
    client = c1.selectbox("Client", clients, key="import_client")
    platform_label = c2.selectbox("Platform", list(PLATFORM_CHOICES), key="import_platform",
                                  help="Meta exports usually have no platform column: choose Meta Ads.")
    upload = st.file_uploader("Campaign export", type=["csv", "xlsx"], key=f"upload_{state.uploader_key}")

    if upload is not None:
        try:
            raw = read_upload(upload.name, upload.getvalue())
        except ImportFileError as e:
            st.error(str(e), icon="🚫")
        else:
            plan = prepare_import(raw, write_engine, client, PLATFORM_CHOICES[platform_label])
            for error in plan.errors:
                st.error(error, icon="🚫")
            for warning in plan.warnings:
                st.warning(warning, icon="⚠️")

            if plan.column_mapping:
                with st.expander("How your columns were understood"):
                    st.dataframe({"Your column": list(plan.column_mapping),
                                  "Saved as": list(plan.column_mapping.values())}, hide_index=True)
            if plan.ok:
                df = plan.data
                m = st.columns(4)
                m[0].metric("Rows", f"{len(df):,}")
                m[1].metric("Campaigns", df["campaign"].nunique())
                m[2].metric("From", f"{df['date'].min():%d %b %Y}")
                m[3].metric("To", f"{df['date'].max():%d %b %Y}")
                st.dataframe(df.head(10), hide_index=True)
                if st.button(f"Import {len(df):,} rows for {client}", type="primary"):
                    result = run_import(plan, write_engine)
                    state.data_success = result.message
                    state.uploader_key += 1  # clears the file box
                    st.rerun()
            else:
                st.info("Fix the problems above in your file and upload it again. Nothing has been saved.")

# --- Add client ---------------------------------------------------------------------------
with tab_client:
    with st.form("add_client", clear_on_submit=True):
        name = st.text_input("Client name", placeholder="e.g. Chai Point Cafe")
        c1, c2 = st.columns(2)
        industry = c1.text_input("Industry", placeholder="e.g. Cafe Chain")
        city = c2.text_input("City", placeholder="e.g. Chennai")
        goal = c1.selectbox("Main goal", BUSINESS_GOALS,
                            format_func=lambda g: "Leads (judge by CPL)" if g == "leads" else "Sales (judge by ROAS)")
        budget = c2.number_input("Monthly ad budget (₹)", min_value=0, step=10_000, value=100_000)
        manager = st.text_input("Account manager", placeholder="e.g. Priya Sharma")
        if st.form_submit_button("Add client", type="primary"):
            try:
                add_client(write_engine, name, industry, city, goal, budget, manager)
            except ValueError as e:
                st.error(str(e), icon="🚫")
            else:
                state.data_success = (f"Added {name.strip()}. Import their campaign export in the "
                                      "“Import export” tab to see their numbers.")
                st.rerun()

# --- Update campaign ----------------------------------------------------------------------
with tab_campaign:
    client = st.selectbox("Client", client_names(read_engine), key="campaign_client")
    campaigns = client_campaigns(read_engine, client)
    if campaigns.empty:
        st.info("This client has no campaigns yet. They are created automatically when you import an export.")
    else:
        st.dataframe(campaigns.drop(columns=["id"]), hide_index=True,
                     column_config={"daily_budget": st.column_config.NumberColumn("Daily budget (₹)", format="%.0f")})
        options = dict(zip(campaigns["name"], campaigns.itertuples()))
        chosen = options[st.selectbox("Campaign", list(options), key="campaign_pick")]
        with st.form("update_campaign"):
            c1, c2 = st.columns(2)
            status = c1.selectbox("Status", CAMPAIGN_STATUSES, index=CAMPAIGN_STATUSES.index(chosen.status))
            budget = c2.number_input("Daily budget (₹)", min_value=0.0, step=500.0, value=float(chosen.daily_budget))
            if st.form_submit_button("Save changes", type="primary"):
                try:
                    state.data_success = update_campaign(write_engine, int(chosen.id), status, budget)
                except ValueError as e:
                    st.error(str(e), icon="🚫")
                else:
                    st.rerun()

# --- Reset and audit log --------------------------------------------------------------------
with tab_admin:
    st.markdown("**Reset the demo database**")
    st.caption("Deletes everything (imports, new clients, the audit log) and rebuilds the original "
               "synthetic data for 8 clients. Useful after experimenting, or if a visitor changed things.")
    confirm = st.checkbox("I understand that all changes will be lost")
    if st.button("Reset demo data", disabled=not confirm):
        with st.spinner("Rebuilding the demo data..."):
            seed_database(write_engine)
        for key in ("turns", "pulse_summaries", "report_client", "report_month"):
            state.pop(key, None)
        if "memory" in state:
            state.memory.clear()
        state.data_success = "The demo data has been reset to the original 8 clients."
        st.rerun()

    st.divider()
    st.markdown("**Audit log**: every question asked on the Ask page, with the SQL that ran")
    log = recent_audit_log(read_engine)
    if log.empty:
        st.caption("No questions yet.")
    else:
        st.dataframe(log, hide_index=True, column_config={
            "created_at": st.column_config.DatetimeColumn("When (UTC)", format="DD MMM, HH:mm"),
            "generated_sql": st.column_config.TextColumn("SQL", width="large"),
        })
