# Project Brief: "Magnus Pulse" – AI Marketing Analytics Assistant for Magnus Corps

## Context
I'm a student building a real, working project to earn an AI internship at
Magnus Corps. I have no inside access to the company, so the project is built
on reasonable assumptions and synthetic (fake but realistic) data.
It should be a clean, working, well-structured app in a public GitHub repo,
deployed with a live link. Not over-engineered, but not a toy either.

I'm using AI to help build it. Work in small steps, explain every file you
create in simple terms, and stop after each step so I can test and commit.
I must be able to explain every part in an interview.

## About Magnus Corps (from their public website, magnuscorps.com)
- Indian digital marketing agency serving startups and growing businesses.
- Selling points: fast customer acquisition, ROI focus, transparent reporting.
- Services: SEO (including local "near me" SEO), performance marketing
  (Google Ads + Meta Ads), social media marketing, content writing, website
  design, lead generation, conversion optimization, WhatsApp & retargeting
  automation.
- Team size, internal tools and clients are unknown.

## The problem (assumed)
An agency like this manages many clients across Google Ads, Meta Ads and SEO.
Account managers likely spend hours every week:
- digging through spreadsheets/dashboards to answer simple questions,
- building monthly client reports by hand,
- noticing too late when a campaign's performance drops.
Magnus Corps promises "transparent reporting" and "ROI focus". This tool
makes delivering on that promise fast.

## What to build
A Streamlit web app backed by a separate Python "core engine" and a
marketing database. Pages:

### Page 1: Ask (the core feature)
A chat interface where the user asks questions in plain English:
- "How many leads did we generate last week?"
- "Which client had the worst cost per lead on Meta last month?"
- "Compare Google Ads vs Meta Ads spend for Client A over the last 3 months"
- "Which clients saw a drop in website traffic this month?"
Flow: question → LLM writes a SQL SELECT using the schema → safety check
→ run query → LLM writes a short human answer → show answer + auto chart
(when the result is comparative/time-series) + a collapsible "Show SQL"
section + result table with CSV download.
Support follow-ups ("which client was that?", "show its campaigns") by passing
the last few turns as context.

### Page 2: Weekly Pulse (the "wow" feature)
Automatic health check across all clients: this week vs last week.
Flags anomalies with plain Pandas rules (thresholds on % change), e.g.
"⚠️ Client B: Meta cost per lead up 38% week-over-week"
"✅ Client D: best ROAS this week"
"📉 Client F: organic traffic down 22%"
Shown as alert cards + a short AI-written summary of the computed numbers.
The LLM never computes numbers; it only explains them.

### Page 3: Reports
Pick client + month (or type "November report for Client A") → generate a
downloadable Excel file (summary sheet, per-campaign sheet, embedded chart)
and show a preview with KPIs (spend, leads, CPL, conversions, ROAS) and
charts on the page.

### Page 4: Data
- Upload a CSV/Excel campaign export → validate columns, preview, import,
  confirm ("Imported 214 rows for Client C, Oct 2026"). Clear errors for
  bad files.
- Simple form to add a client or log a campaign update.
- Button to reset the demo database to the original synthetic data.

### Stretch (only after Pages 1–4 work well): Page 5: Documents
Upload a PDF client brief or SEO audit → ask questions → answers cite the
source file and page. Hand-written simple RAG (chunk → local embeddings →
cosine similarity search). No LangChain.

## Trust rules for answers
- Label answers: "📊 Calculated from data" vs "💡 AI suggestion".
- Numbers must come from query results, never invented.
- If the data can't answer the question, say so plainly.

## Tech stack (100% free)
- Python 3.11+
- Streamlit (UI), deployed on Streamlit Community Cloud
- LLM: Google Gemini free tier or Groq free tier, behind my own small
  `LLMProvider` interface so the provider is swappable via config
  (e.g. to OpenAI later)
- SQLite via SQLAlchemy (designed so switching to PostgreSQL is a config change)
- SQLGlot for SQL validation
- Pandas (analysis), Plotly (interactive charts), OpenPyXL (Excel)
- pytest + GitHub Actions for tests on every push
- Stretch only: sentence-transformers (local embeddings), PyMuPDF (PDF text)

## Architecture rules
- Core engine has ZERO Streamlit imports. UI only calls core functions.
  This keeps it reusable later from an API, WhatsApp bot, or Slack bot.
- Suggested structure:
  magnus_pulse/
    core/llm.py, nl_to_sql.py, sql_guard.py, answer.py, memory.py
    analytics/kpis.py, anomalies.py, reports.py, charts.py
    data/models.py, db.py, importer.py, seed_synthetic.py
  app/Home.py, pages/1_Ask.py, 2_Weekly_Pulse.py, 3_Reports.py, 4_Data.py
  tests/test_sql_guard.py, test_anomalies.py, test_importer.py
  eval/eval_questions.json, run_eval.py
  .github/workflows/tests.yml
  .env.example, requirements.txt, README.md, LICENSE

## Security (simple but real)
- Questions run on a read-only database connection.
- SQL guard (SQLGlot): exactly one statement, SELECT only, allowed
  tables/columns only, auto-add LIMIT, reject anything else with a clear
  message.
- Query timeout.
- Send the LLM only the schema and the result rows it needs.
- Log every question, generated SQL, and outcome to an audit_log table.
- API keys only in .env / Streamlit secrets, never committed.
- Basic rate limit per session so the free LLM quota isn't drained.

## Synthetic data (make it feel like Magnus Corps' world)
- ~8 clients: Indian startups and local businesses (e.g. D2C skincare brand,
  dental clinic chain, ed-tech startup, cloud kitchen, real-estate developer,
  fitness studio, SaaS startup, furniture e-commerce).
- 6 months of daily data, currency in ₹, reproducible with a fixed seed.
- Tables: clients, campaigns (platform google_ads/meta_ads, objective,
  status), ad_metrics_daily (impressions, clicks, spend, conversions, leads,
  revenue), seo_keywords (incl. "near me" terms, position over time),
  website_traffic_daily (sessions by source, conversions), audit_log.
- Plant realistic stories: one client whose Meta CPL spikes in the latest
  week, one with steadily improving SEO rankings, one with falling organic
  traffic, one clear top performer.

## Quality
- eval/eval_questions.json: ~25 questions with expected answers computed
  directly in Pandas. run_eval.py reports accuracy (e.g. "23/25 correct").
  Put the result in the README.
- Unit tests for the SQL guard with malicious inputs (DROP, DELETE, UPDATE,
  multiple statements, unknown tables, comments tricks).
- GitHub Actions runs tests on every push (tests must not need an API key).

## README (this is what Magnus Corps will see first)
Problem → solution, live demo link, screenshots/GIF, features, architecture
diagram (Mermaid), assumptions about Magnus Corps, security approach,
eval results, setup in 3 commands, roadmap.

## Out of scope (list as "Roadmap" in README)
Real Google Ads / Meta / GA4 API integrations, user login and per-client
permissions, scheduled email/WhatsApp digests, PDF executive reports,
forecasting, FastAPI backend, PostgreSQL + pgvector migration.

## Build order (commit after each step)
1. Repo setup + synthetic data generator + database
2. LLM provider + NL-to-SQL + SQL guard (+ tests), tested from the terminal
3. Ask page with answers, charts, "Show SQL", follow-ups
4. Weekly Pulse page (anomaly rules + AI summary)
5. Reports page + Excel export
6. Data page (CSV import, forms, reset)
7. Eval script + GitHub Actions + README
8. Deploy to Streamlit Community Cloud
9. (Stretch) Documents page with RAG
Start with Step 1 only.