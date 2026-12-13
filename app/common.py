"""Shared helpers for every Streamlit page.

Each page starts with `import common`. That one line:
1. makes the `magnus_pulse` package importable (adds the repo root to sys.path),
2. gives pages cached database engines (seeding the demo data on first run),
3. gives pages the configured LLM, or a friendly error if no API key is set.

Streamlit re-runs a page's whole script on every click. `st.cache_resource`
makes sure expensive things (database engines, the LLM client) are created
once and reused, instead of on every click.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402  (must come after the sys.path line)
from sqlalchemy import Engine  # noqa: E402

from magnus_pulse import config  # noqa: E402
from magnus_pulse.core.llm import LLMError, LLMProvider, get_llm as build_llm  # noqa: E402
from magnus_pulse.core.rate_limit import DailyLimiter, RateLimiter  # noqa: E402
from magnus_pulse.data.db import get_engine  # noqa: E402
from magnus_pulse.data.seed_synthetic import ensure_seeded  # noqa: E402


def page_setup(title: str, icon: str) -> None:
    """Call first on every page."""
    st.set_page_config(page_title=f"{title} · Magnus Pulse", page_icon=icon, layout="wide")
    _sidebar()


@st.cache_resource(show_spinner="Preparing the demo database...")
def _engines(url: str) -> tuple[Engine, Engine]:
    write_engine = get_engine(url)
    ensure_seeded(write_engine)  # first run on a fresh server: build the demo data
    return get_engine(url, read_only=True), write_engine


def get_engines() -> tuple[Engine, Engine]:
    """(read_only_engine, write_engine) for the configured database."""
    return _engines(config.get_database_url())


@st.cache_resource(show_spinner=False)
def _llm(provider: str) -> tuple[LLMProvider | None, str | None]:
    try:
        return build_llm(provider), None
    except LLMError as e:
        return None, str(e)


def get_llm() -> tuple[LLMProvider | None, str | None]:
    """(llm, None) when ready, or (None, error message). Tests can inject `llm_override`."""
    if "llm_override" in st.session_state:
        return st.session_state["llm_override"], None
    return _llm(config.get_llm_provider_name())


@st.cache_resource(show_spinner=False)
def _daily_limiter() -> DailyLimiter:
    """One limiter shared by every visitor (cache_resource = one object per server)."""
    return DailyLimiter(per_day=config.get_daily_question_limit())


def check_ai_quota() -> str | None:
    """Call before each AI request. Returns None if allowed, else a message to show."""
    session = st.session_state.setdefault("limiter", RateLimiter(per_minute=6, per_session=60))
    return session.allow() or _daily_limiter().allow()


def _sidebar() -> None:
    with st.sidebar:
        st.markdown("### 📈 Magnus Pulse")
        st.caption("AI marketing analytics assistant")
        llm, error = get_llm()
        if llm:
            st.caption(f"🤖 AI: {llm.name} · `{llm.model}`")
        else:
            st.caption("🤖 AI: not configured")
        st.caption("🧪 All clients and numbers are synthetic demo data.")
