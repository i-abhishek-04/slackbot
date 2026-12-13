"""Short-term conversation memory, so follow-up questions work.

"Which client had the worst CPL?" ... "Show its campaigns."

To understand "its", the LLM needs the previous turn. We keep the last few
questions together with the SQL that answered them (not the full result
tables, so we send the LLM as little data as possible) and pass them in as
chat history.
"""

from __future__ import annotations

from collections import deque

from magnus_pulse.core.llm import Message
from magnus_pulse.core.nl_to_sql import QueryOutcome


class ConversationMemory:
    def __init__(self, max_turns: int = 3):
        self._turns: deque[QueryOutcome] = deque(maxlen=max_turns)  # old turns drop off

    def add(self, outcome: QueryOutcome) -> None:
        # Failed turns are not remembered: they would only confuse the next question.
        if outcome.status in ("ok", "cannot_answer"):
            self._turns.append(outcome)

    def history(self) -> list[Message]:
        messages: list[Message] = []
        for outcome in self._turns:
            messages.extend(outcome.as_history())
        return messages

    def clear(self) -> None:
        self._turns.clear()

    def __len__(self) -> int:
        return len(self._turns)
