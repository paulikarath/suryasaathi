# Build plan: what to commit, when, and what you must be able to explain

> **Short on time?** Don't fake a long history. Make a few honest commits of real work: the project as
> received ("initial: SuryaSaathi free-stack prototype, built with AI assistance"), then each change you
> actually make yourself (your Groq limits in models.yaml, deploy config, the baseline eval result, any fix).
> The full sequence below is for when you have days, not an hour.

This repo arrives complete. The way to make the commit history *true* is to build it up in this order and only
commit a step once you have run it yourself and can answer its "explain" question without notes. Each step is a
real, working state of the app, the way the manual asks ("commit small, working steps").

Rules for yourself:
- Real timestamps. No backdating, no squashing, no invented "fix" commits for bugs that never happened.
- The genuinely-yours commits (deploy, env, benchmark results, baseline eval, the fix, after-fix eval, docs numbers,
  your own answers) are the most valuable part of the history. Do not skip them.
- Delete this file before submitting, or keep it: either way, say in the README that you used AI assistance.

---

## Day 1: business and a live skeleton

**1. `docs: business brief`**: `docs/business.md`. Read it fully; change anything you disagree with.
Explain: why a survey slot is the conversion and not the sale.

**2. `chore: project skeleton with /health`**: `requirements.txt`, `.gitignore`, `.env.example`, `app/__init__.py`,
`app/config.py`, and a `main.py` that only has `/health`. Check `.env` is ignored *before* this commit.
Run `uvicorn app.main:app --reload`, open `/health`.

**3. `chore: deploy skeleton to Render`**: `render.yaml`. Create the Render service, set env vars, see `/health` live.
(This is your own work: the commit is the config you got working.)

**4. `feat: database schema and db layer`**: `schema.sql`, `app/db.py`. Create the Supabase project; first start
creates the tables. Explain: why `%s` → `?` for SQLite; why ISO text timestamps.

**5. `feat: pricing functions with tests`**: `app/pricing.py`, `app/catalog.py`, `tests/conftest.py`,
`tests/test_pricing.py`. Run `pytest -q tests/test_pricing.py`.
Explain: `recommend_kw` for 450 units on a 250 sq ft roof; why pricing is not in the prompt.

## Day 2: the agent

**6a. `feat: free model pool config`**: `app/models.yaml`. Get Groq (and Mistral) keys; fix the limits to what
your consoles show. Explain: why one free model cannot carry the agent (do the 8,000 tokens/minute arithmetic).

**6b. `feat: quota-aware router with cooldowns`**: `app/router.py`, `app/llm.py`, `app/cache.py`,
`tests/test_router.py`. Run `python -m scripts.check_setup`. Explain: what `pick()` does when only per-minute
limits block every model vs when daily limits do; why Mistral tool-call ids are remapped.

**7. `feat: lead store and tools (facts, estimate, kb, slots, booking)`**: `app/leads.py`, `app/tools.py`,
`app/retrieval.py`, `kb/`, `tests/test_retrieval.py`. Explain: why BM25 is enough for 20 chunks.
Explain: what stops two customers booking the same slot.

**8. `feat: guardrails: opt-out, discount detection, money firewall`**: `app/guardrails.py`,
`tests/test_guardrails.py`. Explain: what `extract_amounts("Rs 1.45 lakh")` returns and why tolerance is 2%.

**9. `feat: conversation turn loop with output guard and traces`**: `app/agent.py`. Chat locally through a quick
script. Explain the order of steps in `run_turn`.

**10. `feat: web chat page and lead form with consent`**: `app/static/chat.html`, routes in `main.py`.

**11. `feat: telegram webhook with secret header and dedupe`**: `app/channels.py`, telegram route,
`scripts/set_webhook.py`. Set the webhook on your live URL and chat from your phone (your own work).

## Day 3: follow-ups, safety, failure

**12. `feat: follow-up policy, scheduler tick and demo clock`**: `app/followups.py`, `/tasks/tick`, clock routes.
Set up cron-job.org (your own work). Explain: why consent is rechecked at send time.

**13. `feat: handoff queue, takeover and chaos switches`**: admin routes.

**14. `test: end-to-end tests for the seven mandatory cases`**: `tests/test_agent.py`, `tests/test_api.py`.
Run all of `pytest -q`. Explain any one test line by line.

## Day 4: reporting and evaluation

**15. `feat: dispositions, metrics, insights and daily report`**: `app/reports.py`.

**16. `feat: dashboard`**: `app/static/dashboard.html`, dashboard API routes.

**17. `feat: seed script with labelled synthetic leads`**: `scripts/seed.py`.

**18. `eval: cases, personas, qualification set and runner`**: `evals/`.

**19. `eval: baseline results`**: run `python -m evals.run --label baseline --store`. Commit the `.md` result.

**20. `fix: <the worst failure you found>`**: your fix. The message names what was wrong.

**21. `eval: after-fix results`**: rerun, commit the result, fill the table in `docs/evaluation.md`.

**22. `eval: model benchmark`**: `python -m evals.run --benchmark --runs 3 --label v1`; fill `docs/models.md`,
write the decision in your words.

## Day 5: harden and document

**23. `docs: architecture, unit economics with measured tokens, limitations`**: replace assumptions with your numbers.

**24. `docs: sample report from the live app`**: replace `docs/sample_report.md` with a real 9 pm report.

**25. `docs: README with live URL and my answers`**: rewrite `docs/questions.md` in your words.

**26. `eval: add flagged-reply regressions`**: flag 2–3 real bad replies while testing, then
`python -m evals.run --export-flagged`, commit `evals/regressions.yaml`.

Freeze code 4 hours before submitting. Rehearse `docs/demo_script.md` twice with a timer.
