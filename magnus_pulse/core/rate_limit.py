"""Rate limits, so visitors to the public demo can't drain the free LLM quota.

* `RateLimiter` (one per browser session): at most `per_minute` questions in
  any 60-second window, and at most `per_session` questions in total.
* `DailyLimiter` (one shared by everyone): at most `per_day` AI requests per
  day for the whole app. Refreshing the page gives a new session, so without
  this one person could reset their session limit forever.

Each question uses about 2 LLM calls (one to write the SQL, one to write the answer).

`clock` can be replaced in tests, so we can "fast-forward time" instead of
actually waiting a minute.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, per_minute: int = 6, per_session: int = 60,
                 clock: Callable[[], float] = time.monotonic):
        self.per_minute = per_minute
        self.per_session = per_session
        self._clock = clock
        self._recent: deque[float] = deque()
        self.total = 0

    def allow(self) -> str | None:
        """Record a question and return None if allowed, or a message saying why not."""
        now = self._clock()
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()

        if self.total >= self.per_session:
            return (f"You've reached the demo limit of {self.per_session} questions for this "
                    "session. Refresh the page to start a new one.")
        if len(self._recent) >= self.per_minute:
            wait = int(60 - (now - self._recent[0])) + 1
            return f"That's a lot of questions in a minute! Please wait {wait} seconds."

        self._recent.append(now)
        self.total += 1
        return None


class DailyLimiter:
    """A shared daily budget of AI requests. Thread-safe: Streamlit serves visitors in threads."""

    def __init__(self, per_day: int, today: Callable[[], dt.date] = dt.date.today):
        self.per_day = per_day
        self._today = today
        self._day = today()
        self.used = 0
        self._lock = threading.Lock()

    def allow(self) -> str | None:
        """Count one request and return None if allowed, or a message saying why not."""
        with self._lock:
            if self._today() != self._day:  # a new day: reset the budget
                self._day, self.used = self._today(), 0
            if self.used >= self.per_day:
                return ("The demo has used its AI budget for today. Please try again tomorrow, "
                        "or run the app yourself with your own free API key (see the README).")
            self.used += 1
            return None
