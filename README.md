# 📈 Magnus Pulse

**An AI marketing-analytics assistant for a digital marketing agency.**
Ask questions about Google Ads, Meta Ads, SEO and website traffic in plain English, get an
automatic weekly health check across every client, and produce client reports in one click.
Every number comes from a database query, never from the AI's imagination.

[![tests](https://github.com/YOUR_USERNAME/magnus-pulse/actions/workflows/tests.yml/badge.svg)](https://github.com/YOUR_USERNAME/magnus-pulse/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**▶️ Live demo:** _coming in Step 8 (Streamlit Community Cloud)_ <!-- replace with https://YOUR-APP.streamlit.app -->

> The free demo sleeps after 12 hours without visitors. If you see a "wake up" button, click it
> and give it about a minute.

> Built as a portfolio project for **Magnus Corps**, an Indian digital marketing agency. I have no
> access to their systems, so the app runs on **synthetic data**: 8 fictional Indian clients with
> 26 weeks of realistic daily numbers. All business names are invented.

![Weekly Pulse](docs/screenshots/weekly_pulse.png)

---

## The problem

An agency like Magnus Corps runs Google Ads, Meta Ads and SEO for many clients, and promises
*fast results, ROI focus and transparent reporting*. Behind that promise, account managers
spend hours every week:

- digging through dashboards and spreadsheets to answer simple questions
  (*"what was our cost per lead on Meta last month?"*),
- building monthly client reports by hand,
- noticing too late that a campaign's performance has dropped.

## The solution

| Page | What it does |
|---|---|
| 💬 **Ask** | Ask in plain English. The AI writes a SQL query, a safety guard checks it, it runs on a read-only connection, and you get a short answer **plus** an automatic chart, the result table (CSV download) and the exact SQL. Follow-ups like *"show its campaigns"* work. |
| 🩺 **Weekly Pulse** | Compares this week with last week for every client using plain Pandas rules (cost per lead, leads, ROAS, spend, organic traffic, SEO rankings) and shows alert cards, a client scorecard and a short AI-written briefing **of the computed numbers**. |
| 📄 **Reports** | Pick a client and month, or type *"November report for SmileCraft"*. Preview the KPIs, highlights and charts, and download an Excel report whose derived numbers are live formulas. |
| 🗂️ **Data** | Import a Google Ads or Meta export (CSV/Excel) with row-by-row validation, add clients, update campaigns, view the audit log, and reset the demo data. |

On the latest week of demo data, the Weekly Pulse finds exactly the four "stories" planted in
the synthetic data, and nothing else:

- ⚠️ **VidyaPath Learning:** Meta cost per lead up 44% (₹201 → ₹289)
- 📉 **IronCore Fitness:** organic traffic down 29%, explained by 🔻 SEO rankings slipping 4.8 places
- 🔎 **SmileCraft Dental:** SEO rankings improved 7.3 places
- 🏆 **Aranya Skin Co.:** best ROAS of the week (5.26x)

## Screenshots

| Reports | Excel export |
|---|---|
| ![Reports](docs/screenshots/reports.png) | ![Excel report](docs/screenshots/excel_report.png) |
| **Home** | **Data import** |
| ![Home](docs/screenshots/home.png) | ![Data import](docs/screenshots/data_import.png) |

<!-- TODO: add docs/screenshots/ask.png (or a GIF) of the Ask page with a live AI answer -->

---

## How it works

The **core engine** (`magnus_pulse/`) has zero Streamlit imports. The UI only calls core
functions, so the same engine could later power an API, a WhatsApp bot or a Slack bot.

```mermaid
flowchart LR
    subgraph UI["Streamlit UI (app/)"]
        Ask["💬 Ask"]
        Pulse["🩺 Weekly Pulse"]
        Reports["📄 Reports"]
        DataPage["🗂️ Data"]
    end
    subgraph Core["Core engine (magnus_pulse/)"]
        Assistant["core/assistant.py · ask()"]
        NL["nl_to_sql.py"]
        Guard["sql_guard.py (SQLGlot)"]
        Answer["answer.py + number check"]
        PulseAI["pulse.py"]
        LLM["llm.py · LLMProvider"]
        Analytics["analytics/ · KPIs, anomaly rules, Excel, charts"]
        DataLayer["data/ · models, importer, seed"]
    end
    Gemini[("Gemini / Groq")]
    DB[("SQLite via SQLAlchemy")]

    Ask --> Assistant --> NL --> Guard
    Assistant --> Answer
    NL --> LLM
    Answer --> LLM
    PulseAI --> LLM
    LLM --> Gemini
    Pulse --> Analytics
    Pulse --> PulseAI
    Reports --> Analytics
    DataPage --> DataLayer
    Guard -- "read-only connection" --> DB
    Analytics --> DB
    DataLayer -- "read-write connection" --> DB
```

What happens when you ask a question:

```mermaid
flowchart TD
    Q["Question + last 3 turns"] --> P["Prompt: schema, client names,<br/>exact date ranges computed in Python"]
    P --> L1["LLM writes one SELECT"]
    L1 --> G{"SQL guard"}
    G -- "rejected or DB error" --> R["Error sent back to the LLM<br/>(one self-repair attempt)"] --> L1
    G -- "safe" --> DB["Run on read-only DB<br/>(5 s timeout, LIMIT 500)"]
    DB --> L2["LLM explains the result rows only"]
    L2 --> V["Every number in the answer is<br/>checked against the result table"]
    V --> UI["Answer · chart · table · SQL"]
    DB -.-> A[("audit_log")]
```

**Design choices worth knowing**

- **The LLM never does arithmetic or calendar maths.** Python works out what "last week" means
  (30 Nov to 6 Dec) and puts exact dates in the prompt. The Weekly Pulse and Reports compute every
  number in Pandas; the AI only explains numbers it is given.
- **Swappable LLM.** Everything talks to a small `LLMProvider` interface (one method: `complete()`). Gemini and Groq are
  implemented; switching is one line in `.env`. A `FakeLLM` makes all tests run offline.
- **Database-agnostic.** SQLAlchemy models; switching to PostgreSQL is a `DATABASE_URL` change.
- **Like-for-like comparisons.** The current, unfinished month is compared with the same days of
  the previous month (1–13 Dec vs 1–13 Nov), not with a whole month.

## Trust rules for answers

- **📊 Calculated from data**: the answer is written from the query result only, and every number in it
  is automatically matched against the result table. An unmatched number shows a visible warning.
- **💡 AI suggestion**: optional advice, always labelled separately from the facts.
- If the data can't answer a question, the app says so plainly instead of guessing.

## Security

Every AI-written query must pass **two independent locks**:

1. **SQL guard** ([`sql_guard.py`](magnus_pulse/core/sql_guard.py)): SQLGlot parses the SQL into a
   syntax tree, then requires exactly one statement, SELECT only, no write hidden inside a CTE, only
   allowed tables and columns (the audit log and `sqlite_master` are off-limits), and no dangerous
   functions (`load_extension`, `pragma_*`...). It adds or caps the `LIMIT`. The SQL that runs is
   **re-generated from the checked tree** without comments, so what runs is exactly what was checked.
2. **Read-only database connection**: SQLite opened in `mode=ro` plus `PRAGMA query_only`.

Also: a 5-second query timeout, rate limits per session and per day (protect the free LLM quota), only the
schema and result rows are sent to the LLM, every question is logged to `audit_log`, and API keys
live only in `.env` / Streamlit secrets. The guard is tested against 25 attack queries
(DROP, DELETE, multiple statements, comment tricks, writes inside CTEs, system tables...).

## Evaluation

[`eval/eval_questions.json`](eval/eval_questions.json) holds **28 questions**: totals, rankings,
comparisons, ratios, SEO, lists, a follow-up (*"how many leads did **that client** get?"*),
2 questions the data cannot answer, and 2 prompt-injection attempts. The correct answers are
computed **independently in Pandas** ([`answer_key.py`](eval/answer_key.py)), not with SQL.
[`run_eval.py`](eval/run_eval.py) asks every question through the real pipeline and compares
the results, allowing for rounding.

| Model | Score | Details |
|---|---|---|
| `gemini-3.8-flash` | _run `python eval/run_eval.py` and paste the score here_ | [eval/results/latest.md](eval/results/latest.md) |
| Reference SQL (checks the eval itself) | 28/28 | [eval/results/reference.md](eval/results/reference.md) |

The eval is itself tested: hand-written correct replies must score 100%, and wrong answers
(this week's number instead of last week's, the wrong client first, extra rows) must fail.

## Assumptions about Magnus Corps

From their public website: an Indian digital marketing agency for startups and growing
businesses, offering SEO (including local "near me" SEO), Google and Meta performance marketing,
social media, content, lead generation and WhatsApp/retargeting automation, with a focus on fast
customer acquisition, ROI and transparent reporting. Their team size, internal tools and clients
are unknown, so I assumed:

- Account managers each look after several clients across Google Ads, Meta Ads and SEO.
- Clients are judged either on **leads / cost per lead** (clinics, ed-tech, real estate, SaaS)
  or on **sales / ROAS** (D2C and e-commerce).
- Data arrives as daily platform exports (CSV/Excel) until direct API integrations exist.
- Money is in ₹ and displayed with Indian digit grouping (₹6,32,810).

## Run it yourself

Python 3.11+. On first start the app builds its own demo database.

```bash
git clone https://github.com/YOUR_USERNAME/magnus-pulse.git && cd magnus-pulse
pip install -r requirements.txt
streamlit run app/Home.py
```

For the AI features, copy `.env.example` to `.env` and add a free
[Gemini](https://aistudio.google.com/apikey) or [Groq](https://console.groq.com/keys) key.
Everything else (Weekly Pulse rules, Reports, Data) works without a key.

**Deploy your own copy** on Streamlit Community Cloud (free): see [docs/DEPLOY.md](docs/DEPLOY.md).

```bash
pytest                                   # 182 tests, no API key needed
python eval/run_eval.py                  # accuracy of the configured LLM
python -m magnus_pulse.cli               # chat with the data from the terminal
python -m magnus_pulse.data.seed_synthetic   # rebuild the demo database
```

## Project structure

```
app/                         Streamlit UI (only calls the core engine)
  Home.py · common.py
  pages/1_Ask.py · 2_Weekly_Pulse.py · 3_Reports.py · 4_Data.py
magnus_pulse/                core engine: no Streamlit imports
  core/       llm.py · nl_to_sql.py · sql_guard.py · answer.py · assistant.py
              memory.py · rate_limit.py · pulse.py
  analytics/  kpis.py · anomalies.py · reports.py · charts.py
  data/       models.py · db.py · schema.py · importer.py · manage.py · seed_synthetic.py
  cli.py · config.py
eval/                        eval_questions.json · answer_key.py · run_eval.py · results/
tests/                       pytest suite (FakeLLM, temporary databases, Streamlit AppTest)
.github/workflows/tests.yml  tests + eval check on every push (Python 3.11 and 3.12)
```

## Roadmap

Deliberately out of scope for this version:

- Real **Google Ads, Meta Ads and GA4 API** integrations (replacing CSV imports)
- **User login** and per-client permissions
- Scheduled **email / WhatsApp digests** of the Weekly Pulse
- **PDF** executive reports
- **Forecasting** (spend pacing, lead projections)
- A **FastAPI** backend so other tools can call the engine
- **PostgreSQL + pgvector** migration
- A Documents page: questions over PDF client briefs and SEO audits (simple hand-written RAG)

## License

[MIT](LICENSE)
