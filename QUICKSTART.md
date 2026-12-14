# Quickstart (about 30 minutes)

Only one key is required: a free Groq key. Everything else is optional or generated.

## 1. Local (5 min)
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env        # paste GROQ_API_KEY; set DASHBOARD_PASSWORD
python -m scripts.check_setup # three groq lines should say "OK ... calls tools"
python -m scripts.seed        # loads the catalogue + 24 synthetic leads
uvicorn app.main:app --reload # http://localhost:8000 and /dashboard (user: admin)
```

## 2. Database (5 min, recommended)
Supabase > New project > **Connect** > **Transaction pooler** (port 6543). Put that URL (with your password)
in `.env` as `DATABASE_URL`, then `python -m scripts.seed` once. Without it, Render uses a local file that
resets on every redeploy.

## 3. Deploy (10 min)
Push to a private GitHub repo (check `.env` is NOT in `git status`). Render > New > Blueprint > your repo.
Fill in GROQ_API_KEY, DASHBOARD_PASSWORD, DATABASE_URL, and after the first deploy PUBLIC_BASE_URL. Open `/health`.

## 4. Scheduler (3 min)
cron-job.org > Create cronjob: URL `https://<your-app>.onrender.com/tasks/tick`, every 10 minutes,
Advanced > method POST, header `X-Tick-Secret` = the TICK_SECRET value from Render's Environment tab.
This sends follow-ups, writes summaries, produces the 9 pm report, and keeps the free service awake.

## 5. Evaluate (10 min, small run on free quota)
```powershell
python -m evals.run --plan --suite facts,scenarios --limit 8
python -m evals.run --label baseline --suite facts,scenarios --limit 8 --store
```
Results: `evals/results/baseline.md`. Report the sample size honestly.

## Optional
Telegram: `TELEGRAM_BOT_TOKEN` + `PUBLIC_BASE_URL`, then `python -m scripts.set_webhook`. Daily report to a
Telegram group: `MANAGER_TELEGRAM_CHAT_ID`. Without them the report is still generated and shown on the dashboard.
