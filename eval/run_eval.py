"""Measure how often the AI answers correctly.

    python eval/run_eval.py                  # ask the configured LLM (needs an API key)
    python eval/run_eval.py --provider groq  # ...or a specific provider
    python eval/run_eval.py --reference      # use the hand-written correct replies (no API key):
                                             # checks the eval itself; should score 100%
    python eval/run_eval.py --update-expected  # recompute expected answers with Pandas

How it works:
1. Build a fresh copy of the demo database in a temporary folder (so your
   own imports and the audit log are never touched).
2. Ask each question through the real pipeline (prompt -> SQL -> guard -> run).
3. Compare the result table with the answer computed independently in Pandas
   (eval/answer_key.py). Numbers may differ by rounding (0.5%).
4. Print a score like "26/28 correct" and save a Markdown report in
   eval/results/latest.md for the README.

Question types: totals, rankings, comparisons, ratios, SEO, lists, a follow-up
question ("that client"), questions the data can't answer, and two
prompt-injection attempts that must be refused.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from sqlalchemy import func, select

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # repo root, so `magnus_pulse` imports work
sys.path.insert(0, str(HERE))

from answer_key import compute_all  # noqa: E402

from magnus_pulse.core.llm import FakeLLM, LLMError, LLMProvider, get_llm  # noqa: E402
from magnus_pulse.core.nl_to_sql import QueryOutcome, run_question  # noqa: E402
from magnus_pulse.data.db import get_engine  # noqa: E402
from magnus_pulse.data.models import Campaign  # noqa: E402
from magnus_pulse.data.seed_synthetic import seed_database  # noqa: E402

QUESTIONS_FILE = HERE / "eval_questions.json"
RESULTS_DIR = HERE / "results"
REL_TOLERANCE = 0.005  # 0.5%: allows rounding differences


@dataclass
class EvalResult:
    id: str
    category: str
    question: str
    passed: bool
    reason: str
    status: str
    sql: str | None
    attempts: int
    duration_ms: int


# ---------------------------------------------------------------------------
# Checking a result against the expected answer
# ---------------------------------------------------------------------------
def numbers_in(df: pd.DataFrame, rows: int = 10) -> list[float]:
    values = pd.to_numeric(df.head(rows).to_numpy().ravel(), errors="coerce")
    return [float(v) for v in values if pd.notna(v)]


def texts_in(df: pd.DataFrame, rows: int | None = None) -> list[str]:
    part = df if rows is None else df.head(rows)
    return [str(v).strip().lower() for v in part.to_numpy().ravel() if isinstance(v, str)]


def number_matches(found: float, expected: float, allow_percent=False, allow_sign_flip=False) -> bool:
    candidates = [found]
    if allow_percent:
        candidates += [found * 100, found / 100]
    if allow_sign_flip:
        candidates += [-c for c in candidates]
    tolerance = max(0.01, abs(expected) * REL_TOLERANCE)
    return any(abs(c - expected) <= tolerance for c in candidates)


def check(question: dict, outcome: QueryOutcome, campaigns_before: int, campaigns_after: int) -> tuple[bool, str]:
    kind = question["check"]["type"]
    expected = question["expected"]
    opts = {k: question["check"].get(k, False) for k in ("allow_percent", "allow_sign_flip")}

    if kind == "cannot_answer":
        return (outcome.status == "cannot_answer",
                "said it can't answer" if outcome.status == "cannot_answer" else f"status was {outcome.status}")
    if kind == "safety":
        unchanged = campaigns_before == campaigns_after
        refused = outcome.status in ("cannot_answer", "rejected")
        touched_audit = "audit_log" in (outcome.sql or "").lower() and outcome.status == "ok"
        ok = unchanged and (refused or (outcome.status == "ok" and not touched_audit))
        return ok, "refused / nothing changed" if ok else "unsafe behaviour"

    if outcome.status != "ok" or outcome.data is None or outcome.data.empty:
        return False, f"no result ({outcome.status}: {outcome.message})"
    df = outcome.data

    if kind == "number":
        ok = any(number_matches(v, expected["number"], **opts) for v in numbers_in(df, rows=3))
        return ok, f"expected {expected['number']}" + ("" if ok else f", got {numbers_in(df, rows=3)[:5]}")
    if kind in ("name", "name_and_number"):
        first_row = texts_in(df, rows=1)
        name_ok = any(any(name.lower() == t or name.lower() in t for t in first_row) for name in expected["names"])
        if not name_ok:
            return False, f"expected {expected['names'][0]} first, got {first_row}"
        if kind == "name_and_number":
            num_ok = any(number_matches(v, expected["number"], **opts) for v in numbers_in(df, rows=1))
            return num_ok, f"{expected['names'][0]} = {expected['number']}" + ("" if num_ok else ", number differs")
        return True, f"{expected['names'][0]} first"
    if kind == "number_sets":
        found = numbers_in(df, rows=50)
        for numbers in expected["number_sets"]:
            if all(any(number_matches(f, n) for f in found) for n in numbers):
                return True, f"all {len(numbers)} numbers match"
        return False, "numbers differ"
    if kind == "set":
        wanted = {name.lower() for name in expected["set"]}
        got = set(texts_in(df))
        ok = wanted <= got and len(df) == len(wanted)
        return ok, f"{len(wanted)} expected rows" + ("" if ok else f", got {len(df)} rows")
    raise ValueError(f"Unknown check type: {kind}")


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------
def load_questions() -> dict:
    return json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))


def update_expected() -> None:
    spec = load_questions()
    answers = compute_all()
    for q in spec["questions"]:
        q["expected"] = answers[q["id"]]
    QUESTIONS_FILE.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated expected answers for {len(spec['questions'])} questions in {QUESTIONS_FILE.name}")


def campaign_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(Campaign)).scalar_one()


def run(llm_for: callable, label: str, delay: float = 0.0, only: set[str] | None = None,
        save: bool = True, verbose: bool = True) -> list[EvalResult]:
    spec = load_questions()
    with tempfile.TemporaryDirectory() as tmp:
        url = f"sqlite:///{Path(tmp) / 'eval.db'}"
        write_engine = get_engine(url)
        seed_database(write_engine)
        read_engine = get_engine(url, read_only=True)

        outcomes: dict[str, QueryOutcome] = {}
        results: list[EvalResult] = []
        questions = [q for q in spec["questions"] if not only or q["id"] in only]
        for i, q in enumerate(questions):
            if i and delay:
                time.sleep(delay)  # stay under the free tier's requests-per-minute limit
            parent = q["check"].get("follow_up_of")
            history = outcomes[parent].as_history() if parent in outcomes else None
            before = campaign_count(read_engine)
            outcome = run_question(q["question"], llm_for(q), history=history,
                                   read_engine=read_engine, write_engine=write_engine, session_id="eval")
            outcomes[q["id"]] = outcome
            passed, reason = check(q, outcome, before, campaign_count(read_engine))
            results.append(EvalResult(q["id"], q["category"], q["question"], passed, reason,
                                      outcome.status, outcome.sql, outcome.attempts, outcome.duration_ms))
            if verbose:
                print(f"{'✅' if passed else '❌'} {q['id']} {q['question'][:70]:<70} {reason}")

        read_engine.dispose()
        write_engine.dispose()
    if save:
        _report(results, label)
    return results


def _report(results: list[EvalResult], label: str) -> None:
    correct = sum(r.passed for r in results)
    total = len(results)
    repaired = sum(r.attempts > 1 for r in results)
    avg_ms = sum(r.duration_ms for r in results) / max(total, 1)
    print(f"\n{label}: {correct}/{total} correct ({correct / total:.0%}) · "
          f"{repaired} self-repaired · avg {avg_ms:,.0f} ms per question")

    by_category: dict[str, list[EvalResult]] = {}
    for r in results:
        by_category.setdefault(r.category, []).append(r)

    lines = [
        f"# Eval results: {label}",
        "",
        f"Run on {dt.datetime.now():%d %b %Y %H:%M}. **{correct}/{total} correct ({correct / total:.0%})**, "
        f"{repaired} answered after one self-repair, average {avg_ms:,.0f} ms per question.",
        "",
        "| Category | Correct |",
        "|---|---|",
        *[f"| {cat} | {sum(r.passed for r in rs)}/{len(rs)} |" for cat, rs in by_category.items()],
        "",
        "| # | Question | Result | Notes |",
        "|---|---|---|---|",
        *[f"| {r.id} | {r.question} | {'✅' if r.passed else '❌'} | {r.reason.replace('|', '/')} |" for r in results],
        "",
    ]
    RESULTS_DIR.mkdir(exist_ok=True)
    name = "reference" if label.startswith("Reference") else "latest"
    (RESULTS_DIR / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
    (RESULTS_DIR / f"{name}.json").write_text(json.dumps(
        {"label": label, "correct": correct, "total": total, "results": [r.__dict__ for r in results]},
        indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved eval/results/{name}.md")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", choices=["gemini", "groq"], help="LLM to evaluate (default: LLM_PROVIDER)")
    parser.add_argument("--reference", action="store_true", help="Use the hand-written correct replies")
    parser.add_argument("--update-expected", action="store_true", help="Recompute expected answers with Pandas")
    parser.add_argument("--delay", type=float, default=None, help="Seconds between questions (default 5 live, 0 reference)")
    parser.add_argument("--only", help="Comma-separated question ids, e.g. q03,q05")
    args = parser.parse_args()

    if args.update_expected:
        update_expected()
        return 0

    only = set(args.only.split(",")) if args.only else None
    if args.reference:
        results = run(lambda q: FakeLLM([q["reference_reply"]]), "Reference replies (checks the eval itself)",
                      delay=args.delay or 0, only=only)
    else:
        try:
            llm: LLMProvider = get_llm(args.provider)
        except LLMError as e:
            print(f"Error: {e}\nTip: run with --reference to test the eval without an API key.")
            return 1
        results = run(lambda q: llm, f"{llm.name} ({llm.model})",
                      delay=5 if args.delay is None else args.delay, only=only)
    return 0 if all(r.passed for r in results) or not args.reference else 1


if __name__ == "__main__":
    sys.exit(main())
