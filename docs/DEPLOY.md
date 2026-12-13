# Deploying Magnus Pulse to Streamlit Community Cloud

Free hosting with a public link like `https://magnus-pulse.streamlit.app`. About 15 minutes.

## Before you start

- [ ] Tests pass locally: `pytest`
- [ ] The repo is **public** on GitHub and pushed (`git push`)
- [ ] Your API key is **not** in the repo. Check with `git ls-files | grep -i -E "\.env$|secrets.toml$"`:
      it must print nothing. (`.env` and `.streamlit/secrets.toml` are git-ignored.)
- [ ] The GitHub Actions badge in the README is green
- [ ] You have a free Gemini key (https://aistudio.google.com/apikey) or Groq key (https://console.groq.com/keys)

## 1. Create the app

1. Go to **https://share.streamlit.io** and sign in with GitHub.
2. Click **Create app**, then choose to deploy a public app from GitHub.
3. Fill in:
   | Field | Value |
   |---|---|
   | Repository | `YOUR_USERNAME/magnus-pulse` |
   | Branch | `main` |
   | Main file path | `app/Home.py` |
   | App URL | e.g. `magnus-pulse` (gives `magnus-pulse.streamlit.app`) |

## 2. Advanced settings (do this before clicking Deploy)

1. **Python version: 3.12.** The tests run on 3.11–3.13. Community Cloud ignores
   `runtime.txt`, and changing the version later means deleting and redeploying the app.
2. **Secrets:** paste this, with your real key (see `.streamlit/secrets.toml.example`):
   ```toml
   LLM_PROVIDER = "gemini"
   GEMINI_API_KEY = "your-real-key"
   DAILY_QUESTION_LIMIT = "300"
   ```
   Top-level secrets become environment variables, which is exactly what the app reads.

## 3. Deploy

Click **Deploy**. The first build installs the libraries and takes a few minutes. On the first page
load the app builds its demo database automatically (a couple of seconds).

## 4. Smoke test the live app (5 minutes)

- [ ] **Home**: 8 clients, ad spend and leads tiles show numbers; sidebar shows `🤖 AI: gemini · …`
- [ ] **Ask**: click an example question → answer, chart, data table, "Show SQL"; then ask a follow-up:
      *"show its campaigns"*
- [ ] **Weekly Pulse**: 3 alerts need attention (VidyaPath, IronCore ×2); an AI summary appears
- [ ] **Reports**: type *"November report for SmileCraft"* → download the Excel file and open it
- [ ] **Data**: download the sample Meta export, import it for SmileCraft Dental (Meta Ads), then
      **Reset demo data** to undo it
- [ ] Open the app in a private/incognito window: it works without being logged in

## 5. Finish the README

1. Replace `_coming in Step 8_` with your live link.
2. Replace `YOUR_USERNAME` in the badge and clone command.
3. Take a screenshot (or a short GIF) of the **Ask** page with a real answer, save it as
   `docs/screenshots/ask.png`, and add it to the README (there is a TODO comment marking the spot).
4. Run the eval with your key and paste the score into the Evaluation table:
   `python eval/run_eval.py` (saves `eval/results/latest.md`; commit that file too).
5. `git add . && git commit -m "Add live demo link, Ask screenshot and eval results" && git push`.
   Community Cloud redeploys automatically on every push.

## Good to know

- **Sleeping:** apps with no traffic for 12 hours go to sleep. The first visitor sees a
  "wake up" button and waits about a minute. **Open your app yourself shortly before you share
  the link or before an interview.**
- **Shared demo data:** every visitor uses the same SQLite database. If someone imports odd data,
  use **Data → Reset & audit log → Reset demo data**. The database file isn't guaranteed to survive
  a reboot or redeploy; when it's missing, the app simply rebuilds the original demo data.
- **Protecting your free AI quota:** each visitor gets 6 questions a minute and 60 per session,
  and the whole app gets `DAILY_QUESTION_LIMIT` AI requests per day (default 300). After that,
  the pages that don't need AI (Weekly Pulse alerts, Reports, Data) keep working.
- **Logs:** open your app, click **Manage app** (bottom right) to see the logs and reboot.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: No module named 'common'` | Main file path must be exactly `app/Home.py` |
| Sidebar says "AI: not configured" | Secrets missing or misspelled. Check *App settings → Secrets*, then reboot |
| "The LLM model was not found" | Model names change. Add e.g. `GEMINI_MODEL = "gemini-3.1-flash-lite"` to Secrets |
| "The free LLM quota is used up for the moment" | Gemini's free per-minute limit; wait a minute, or switch to `LLM_PROVIDER = "groq"` |
| Install fails with a Python 3.14 error | The app was deployed with the wrong Python: delete it and redeploy with **3.12** |
| "This app has gone over its resource limits" | Reboot from *Manage app*. (The app is small, so this should be rare.) |
