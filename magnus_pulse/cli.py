"""Try the NL-to-SQL engine from the terminal (no web UI needed).

    python -m magnus_pulse.cli "How many leads did we generate last week?"
    python -m magnus_pulse.cli                      # interactive chat, supports follow-ups
    python -m magnus_pulse.cli --provider groq      # use Groq instead of Gemini
    python -m magnus_pulse.cli --show-prompt        # print the prompt sent to the LLM (no API call)
"""

from __future__ import annotations

import argparse
import sys

import pandas as pd

from magnus_pulse.core.llm import LLMError, Message, get_llm
from magnus_pulse.core.nl_to_sql import QueryOutcome, build_system_prompt, run_question

FOLLOW_UP_TURNS = 3  # how many previous questions to remember


def print_outcome(outcome: QueryOutcome) -> None:
    print()
    if outcome.sql:
        print("SQL:")
        print("  " + outcome.sql)
        print()
    if outcome.status == "ok":
        df = outcome.data
        if df.empty:
            print("(no rows)")
        else:
            with pd.option_context("display.width", 160, "display.max_columns", 20):
                print(df.head(20).to_string(index=False))
            if len(df) > 20:
                print(f"... {len(df) - 20} more rows")
    else:
        label = {"cannot_answer": "Can't answer", "rejected": "Rejected", "error": "Error"}
        print(f"{label[outcome.status]}: {outcome.message}")
    print(f"\n[{outcome.status} | {outcome.attempts} LLM call(s) | {outcome.duration_ms} ms]")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask the marketing database a question.")
    parser.add_argument("question", nargs="?", help="Question in plain English (omit for chat mode)")
    parser.add_argument("--provider", choices=["gemini", "groq"], help="Override LLM_PROVIDER")
    parser.add_argument("--show-prompt", action="store_true", help="Print the system prompt and exit")
    args = parser.parse_args()

    if args.show_prompt:
        print(build_system_prompt())
        return 0

    try:
        llm = get_llm(args.provider)
    except LLMError as e:
        print(f"Error: {e}")
        return 1
    print(f"Using {llm.name} ({llm.model})")

    if args.question:
        outcome = run_question(args.question, llm, session_id="cli")
        print_outcome(outcome)
        return 0 if outcome.status in ("ok", "cannot_answer") else 1

    print("Ask about clients, campaigns, leads, spend, SEO or traffic. Empty line to quit.")
    history: list[Message] = []
    while True:
        try:
            question = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not question:
            break
        outcome = run_question(question, llm, history=history, session_id="cli")
        print_outcome(outcome)
        history = (history + outcome.as_history())[-2 * FOLLOW_UP_TURNS:]
    return 0


if __name__ == "__main__":
    sys.exit(main())
