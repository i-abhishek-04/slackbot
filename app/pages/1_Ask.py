"""Ask page: chat with the marketing database.

All the real work happens in `magnus_pulse.core.assistant.ask()`. This file
only handles the screen: the chat history, buttons, chart and table.
"""

import uuid

import common  # first: sets up imports, database and LLM
import streamlit as st

from magnus_pulse.analytics.charts import make_chart
from magnus_pulse.core.answer import SUGGESTION_LABEL
from magnus_pulse.core.assistant import AskResult, ask
from magnus_pulse.core.memory import ConversationMemory
from magnus_pulse.core.sql_guard import format_sql

EXAMPLES = [
    "How many leads did we generate last week?",
    "Which client had the worst cost per lead on Meta last month?",
    "Compare Google Ads vs Meta Ads spend for Aranya Skin Co. over the last 3 months",
    "Which clients saw a drop in organic website traffic this week compared to last week?",
]

common.page_setup("Ask", "💬")
read_engine, write_engine = common.get_engines()
llm, llm_error = common.get_llm()

# Per-visitor state. Streamlit keeps st.session_state between clicks.
state = st.session_state
state.setdefault("session_id", uuid.uuid4().hex[:12])
state.setdefault("turns", [])  # list[AskResult]
state.setdefault("memory", ConversationMemory(max_turns=3))


def new_conversation() -> None:
    state.turns = []
    state.memory.clear()


def queue_question(question: str) -> None:
    state.pending = question


def render_turn(i: int, result: AskResult) -> None:
    outcome, answer = result.outcome, result.answer
    with st.chat_message("user"):
        st.markdown(result.question)

    with st.chat_message("assistant"):
        st.caption(answer.label)
        st.markdown(answer.text)
        if answer.unverified_numbers:
            st.warning(
                "Check before sharing: these numbers in the answer don't appear in the data: "
                + ", ".join(answer.unverified_numbers),
                icon="⚠️",
            )
        if answer.suggestion:
            st.info(f"**{SUGGESTION_LABEL}:** {answer.suggestion}")

        df = outcome.data
        if outcome.status == "ok" and df is not None and not df.empty:
            fig = make_chart(df)
            if fig is not None:
                st.plotly_chart(fig, key=f"chart_{i}")
            with st.expander(f"📋 Data ({len(df):,} rows)"):
                st.dataframe(df, hide_index=True)
                st.download_button(
                    "Download CSV",
                    df.to_csv(index=False).encode("utf-8"),
                    file_name=f"magnus_pulse_answer_{i + 1}.csv",
                    mime="text/csv",
                    key=f"csv_{i}",
                    on_click="ignore",
                )
        if outcome.sql:
            with st.expander("🔍 Show SQL"):
                st.code(format_sql(outcome.sql), language="sql")
        st.caption(f"{outcome.attempts} AI call(s) to write the SQL · {outcome.duration_ms:,} ms")


# --- Page -------------------------------------------------------------------------
st.title("💬 Ask your marketing data")
st.caption("Ask in plain English. Follow-up questions work too, e.g. *“show its campaigns”*.")

with st.sidebar:
    st.button("🧹 New conversation", on_click=new_conversation, width="stretch")

if llm is None:
    st.error(f"The AI isn't set up yet. {llm_error} Then restart the app.", icon="🔑")
    st.stop()

for i, turn in enumerate(state.turns):
    render_turn(i, turn)

if not state.turns:
    st.markdown("**Try one of these:**")
    for col, example in zip(st.columns(2) * 2, EXAMPLES):
        col.button(example, on_click=queue_question, args=(example,), width="stretch")

question = st.chat_input("Ask about leads, spend, CPL, ROAS, SEO rankings or traffic...")
question = question or state.pop("pending", None)

if question:
    blocked = common.check_ai_quota()
    if blocked:
        st.warning(blocked, icon="⏳")
    else:
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"), st.spinner("Writing the query and checking the numbers..."):
            result = ask(question, llm, memory=state.memory, session_id=state.session_id,
                         read_engine=read_engine, write_engine=write_engine)
        state.turns.append(result)
        st.rerun()  # redraw the whole chat, including the new answer
