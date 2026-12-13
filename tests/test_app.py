"""Smoke tests for the Streamlit pages, run headless with Streamlit's AppTest.

No browser and no API key: the Ask page gets a FakeLLM through
st.session_state["llm_override"], and the app uses a temporary database.
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from magnus_pulse.core.llm import FakeLLM

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture(autouse=True)
def temp_database(monkeypatch, scratch_db_url):
    monkeypatch.setenv("DATABASE_URL", scratch_db_url)


def test_home_page_loads_with_overview_numbers():
    at = AppTest.from_file(str(APP / "Home.py"), default_timeout=60).run()
    assert not at.exception
    assert at.metric[0].value == "8"  # clients


def test_ask_page_without_api_key_shows_setup_message(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    at = AppTest.from_file(str(APP / "pages" / "1_Ask.py"), default_timeout=60).run()
    assert not at.exception
    assert "GEMINI_API_KEY" in at.error[0].value


def test_ask_page_answers_an_example_question():
    at = AppTest.from_file(str(APP / "pages" / "1_Ask.py"), default_timeout=60)
    at.session_state["llm_override"] = FakeLLM([
        "```sql\nSELECT COUNT(*) AS clients FROM clients\n```",
        "We work with **8** clients.\nSuggestion: Review the smallest accounts.",
    ])
    at.run()
    at.button[0].click().run()  # click the first example question

    assert not at.exception
    assert any("We work with **8** clients." in m.value for m in at.markdown)
    assert "📊 Calculated from data" in [c.value for c in at.caption]
    assert "Review the smallest accounts." in at.info[0].value
    assert [e.label for e in at.expander] == ["📋 Data (1 rows)", "🔍 Show SQL"]


def test_weekly_pulse_page_shows_alerts_and_summary():
    at = AppTest.from_file(str(APP / "pages" / "2_Weekly_Pulse.py"), default_timeout=60)
    at.session_state["llm_override"] = FakeLLM(["- Focus: fix VidyaPath's Meta lead forms."])
    at.run()
    assert not at.exception
    assert at.metric[3].value == "3"  # alerts needing attention
    assert any("Focus: fix VidyaPath" in m.value for m in at.markdown)
    assert any("VidyaPath Learning: Meta cost per lead up 44%" in m.value for m in at.markdown)


def test_reports_page_understands_a_typed_request():
    at = AppTest.from_file(str(APP / "pages" / "3_Reports.py"), default_timeout=60).run()
    assert not at.exception
    at.text_input[0].set_value("November report for SmileCraft").run()
    assert not at.exception
    assert at.selectbox[0].value == "SmileCraft Dental"
    assert at.selectbox[1].value == (2026, 11)
    assert any("SmileCraft Dental · November 2026" in h.value for h in at.subheader)
    assert at.metric[1].value == "931"  # leads


def test_data_page_adds_a_client():
    at = AppTest.from_file(str(APP / "pages" / "4_Data.py"), default_timeout=60).run()
    assert not at.exception
    fields = {t.label: t for t in at.text_input}
    fields["Client name"].set_value("Chai Point Cafe")
    fields["Industry"].set_value("Cafe Chain")
    fields["City"].set_value("Chennai")
    fields["Account manager"].set_value("Priya Sharma")
    next(b for b in at.button if b.label == "Add client").click().run()
    assert not at.exception
    assert "Added Chai Point Cafe" in at.success[0].value


def test_reports_page_handles_a_client_without_data(scratch_db_url):
    from magnus_pulse.data.db import get_engine
    from magnus_pulse.data.manage import add_client

    try:
        add_client(get_engine(scratch_db_url), "Masala Box", "Cloud Kitchen", "Pune", "sales", 50000, "Karan")
    except ValueError:
        pass  # already added by an earlier run in this session
    at = AppTest.from_file(str(APP / "pages" / "3_Reports.py"), default_timeout=60)
    at.session_state["report_client"] = "Masala Box"
    at.run()
    assert not at.exception
    assert "No ad data for Masala Box" in at.info[0].value
