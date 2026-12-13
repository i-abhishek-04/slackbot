"""The one function every front end calls: `ask()`.

    result = ask("How many leads last week?", llm, memory)
    result.answer.text   -> "We generated **1,055** leads last week."
    result.outcome.sql   -> the SQL that ran
    result.outcome.data  -> the result table (DataFrame)

The Streamlit Ask page calls this today. A WhatsApp or Slack bot could call
exactly the same function tomorrow, which is why it lives in the core engine
and not in the UI.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine

from magnus_pulse.core.answer import Answer, write_answer
from magnus_pulse.core.llm import LLMProvider
from magnus_pulse.core.memory import ConversationMemory
from magnus_pulse.core.nl_to_sql import QueryOutcome, run_question


@dataclass
class AskResult:
    outcome: QueryOutcome  # question, status, SQL, result table
    answer: Answer  # the human answer + labels

    @property
    def question(self) -> str:
        return self.outcome.question


def ask(
    question: str,
    llm: LLMProvider,
    memory: ConversationMemory | None = None,
    session_id: str | None = None,
    read_engine: Engine | None = None,
    write_engine: Engine | None = None,
) -> AskResult:
    """Question in, answer + SQL + data out. Remembers the turn for follow-ups."""
    outcome = run_question(
        question,
        llm,
        history=memory.history() if memory else None,
        read_engine=read_engine,
        write_engine=write_engine,
        session_id=session_id,
    )
    answer = write_answer(outcome, llm)
    if memory is not None:
        memory.add(outcome)
    return AskResult(outcome=outcome, answer=answer)
