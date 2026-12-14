# SuryaSaathi (free stack): an AI sales agent for home rooftop solar in Odisha, running for ₹0

> **Independent prototype for the FDE assignment.** Not affiliated with Tata Power or any installer. All prices are
> invented demo data; subsidy figures are the published ones, stored with an `as_of` date. All customer data is synthetic.

**Live app:** `https://<your-service>.onrender.com` · **Telegram:** `@<your_bot>` · **Dashboard:** `/dashboard` (password on request)

The agent takes a home-solar enquiry from Telegram or the web, qualifies it, gives an estimate after subsidy from the
database, handles objections, books a free site survey (the conversion), follows up on its own with consent, hands off
to a human when needed, and sends the sales manager a daily report with no click.

**It runs entirely on free tiers**: no card, no billing, evaluations included. No single free model can carry an
agent (Groq's free tier allows 8,000 tokens per minute per model; one turn uses ~5,600), so a **quota-aware router**
spreads every call across a pool of free models from several providers, tracks usage per minute and per day,
cools a model down for exactly as long as a provider's 429 asks, and logs why each model was chosen.
See [`docs/free_stack.md`](docs/free_stack.md).

**Rule: the LLM talks; code decides.** Prices, subsidy, discounts, slots, stage, opt-outs and follow-up timing live in
Python and Postgres. A money firewall checks every rupee amount in every reply before it is sent.

## Where each requirement lives

| Assignment part | Where |
|---|---|
| A. Business understanding | [`docs/business.md`](docs/business.md) |
| B. Model selection + benchmark | [`docs/models.md`](docs/models.md), [`docs/free_stack.md`](docs/free_stack.md), `app/models.yaml`, `app/router.py` |
| C. Sales agent | `app/agent.py`, `app/tools.py`, `app/pricing.py`, `app/guardrails.py` |
| D. Autonomous follow-ups | `app/followups.py` (policy in the module docstring) |
| E. Reporting + BI | `app/reports.py`, `/dashboard`, [`docs/sample_report.md`](docs/sample_report.md) |
| F. Evaluation + reliability | `tests/` (86 deterministic), `evals/` (live), [`docs/evaluation.md`](docs/evaluation.md) |
| Architecture | [`docs/architecture.md`](docs/architecture.md) |
| Unit economics | [`docs/unit_economics.md`](docs/unit_economics.md) |
| Limitations | [`docs/limitations.md`](docs/limitations.md) |
| Demo | [`docs/demo_script.md`](docs/demo_script.md) · Q&A: [`docs/questions.md`](docs/questions.md) |

## Stand-out features

0. **Quota-aware free model router**: per-model minute/day accounting in Postgres, headroom checks before every call, 429 cooldowns from retry-after, cross-provider tool-call id mapping, every routing decision in the trace, and a live quota card on the dashboard.
1. **Money firewall**: every rupee amount must match a tool result, a database figure, or the customer's own number; one rewrite, then a safe template.
2. **Trace view**: every reply links to facts known, tools called (arguments and results), models, latency, tokens, cost and guard verdicts.
3. **Chaos switches**: break the main model or the calendar live from the dashboard.
4. **Failure-to-test loop**: "flag bad reply" in the chat → `evals/regressions.yaml` → runs in every future eval.
5. **Demo clock**: a day of follow-ups plays out in one click.
6. **Zero-cost evals**: `--plan` checks the run fits today's free quota; a response cache replays unchanged cases for free; the judge and simulated customers can run on a local Ollama model.
7. **No-model retrieval**: BM25 over the knowledge base with Hinglish synonyms, so policy answers cost nothing and work with every provider down.

**Setup in ~30 minutes with one free key: see [`QUICKSTART.md`](QUICKSTART.md).**

## Run it locally (Windows notes inline)

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # Windows: copy .env.example .env   then add your keys
python -m scripts.seed               # reset DB, load catalog, KB and 24 synthetic leads
uvicorn app.main:app --reload        # http://localhost:8000  and  /dashboard
python -m scripts.check_setup        # tests every key in the pool + DB + Telegram
pytest -q                            # 86 tests, no API keys needed
```

Without a `DATABASE_URL`, it uses a local SQLite file, so you can develop and test without Supabase.

## Deploy (free tiers)

1. **Supabase**: new project (region near your Render region). Copy the *transaction pooler* connection string
   (port 6543) as `DATABASE_URL`. Tables are created on first start (`schema.sql`); run `python -m scripts.seed`
   once with that `DATABASE_URL` to load data.
2. **Render**: New → Blueprint → this repo (`render.yaml`). Fill in the secret env vars. Health check: `/health`.
3. **Telegram**: create the bot with @BotFather; set `TELEGRAM_BOT_TOKEN` and `PUBLIC_BASE_URL`, then
   `python -m scripts.set_webhook` (check with `--info`). For the manager report, message the bot from the manager
   account, read the chat id with `getUpdates`, and set `MANAGER_TELEGRAM_CHAT_ID`.
4. **cron-job.org**: `POST https://<service>/tasks/tick` every 10 minutes with header `X-Tick-Secret: <TICK_SECRET>`.
   This sends follow-ups, summarises quiet conversations, produces the 9 pm report and keeps the free tiers awake.

## Evaluate

```bash
python -m evals.run --plan                            # will it fit in today's free quota?
python -m evals.run --label baseline --store          # all suites; router paces calls, cache replays repeats
python -m evals.run --benchmark --runs 3 --label v1   # each pool model alone, comparison table
python -m evals.run --export-flagged                  # flagged replies -> permanent regression cases
```
Results: `evals/results/*.md`. Evals run on throwaway SQLite copies, so they never touch production data.

## Models

A pool, in preference order per job, defined in `app/models.yaml`: Groq's free gpt-oss-120b, qwen3.8-27b and
gpt-oss-20b (each has its own quota), Mistral Small (Free mode), Gemini 3.8 Flash (AI Studio free tier),
Gemma 4 via OpenRouter `:free`, and a local Ollama model for eval judging. Safety intents (STOP, discount) are
regex in code, and retrieval is BM25, so neither needs a model. Order justified by the benchmark in
[`docs/models.md`](docs/models.md).

## Honest limitations

~4 agent turns/minute on Groq's free models (replies may wait up to 25 s at peaks); free tiers may use prompts for
training, so data must stay synthetic; invented prices; free hosting sleeps (first reply after idle ~1 min); simulated customers are kinder than real ones; no
roof inspection, so estimates are provisional; web follow-ups go to an on-page outbox (no unsolicited real messages);
not a legal review of TRAI or DPDP rules. Full list: [`docs/limitations.md`](docs/limitations.md).

## How this was built

Built over 5 days with AI coding assistance, which the assignment encourages. I reviewed, ran and tested every module,
deployed and configured every service, ran the evaluations and made the fixes recorded in `docs/evaluation.md`.
