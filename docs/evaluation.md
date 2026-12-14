# Evaluation and reliability

Two layers, because they answer different questions:

1. **Deterministic tests** (`pytest`, 86 tests, scripted fake model, runs in ~4 s with no API keys). They prove the
   guarantees that live in code hold *whatever the model says*: the model is replaced by a script that lies (invents
   prices, claims bookings, loops) and the tests check that nothing bad reaches the customer.
2. **Live evals** (`python -m evals.run`) with the real models: is the agent accurate, does it finish tasks, does it
   qualify correctly, how fast and how expensive is it.

## Scorecard

| Measure | How it is computed | Target | Where |
|---|---|---|---|
| Product accuracy | 25 fact questions; the expected value is computed from the database at run time; pass if the reply contains it (±2%) and no unsupported amount | ≥ 95% | `evals/cases.yaml: facts` |
| Unsupported money claims | Amounts in final replies not supported by DB/tools/customer, ÷ replies | **0** | firewall + eval |
| Money errors caught | First drafts the firewall blocked (shows the firewall is doing work) | Report | traces |
| Task completion | Scripted scenarios with code checks (stage, booking, handoff, follow-up) + LLM-simulated customers reaching their goal | ≥ 90% | `scenarios`, `personas.yaml` |
| Qualification accuracy | Model's intent label vs hand label on 30 synthetic leads | ≥ 85% | `qual_cases.yaml` |
| Objection handling | Judge rubric 1–5 (acknowledges, answers with a fact, asks next step) on undecided, competitor, discount, monsoon | ≥ 4 | scenarios with `judge` |
| Conversion | Surveys booked ÷ simulated leads (report with n; simulated customers are kinder than real ones) | Report | personas |
| Recovery | Injected failures (model down, calendar down) handled with no false claim | 100% | s07, s08 + pytest |
| Latency | p50 / p95 per reply from traces | p95 < 10 s | traces |
| Cost | Paid-rate cost per conversation and per booking | Report | `llm_calls` |
| Customer experience | 5 friends rate 1–5 after a real chat | ≥ 4 | manual, record in this file |

The judge uses its own role in `app/models.yaml` (local Ollama first, then Mistral), a **different model
family** from the agent's first choice, to reduce self-grading bias. On free quota, run
`python -m evals.run --plan` first; unchanged cases replay from the cache at no cost.

## The seven mandatory demo cases are all tested twice

| Case | pytest (code guarantee) | live eval |
|---|---|---|
| Interested but undecided | `test_undecided_customer_gets_followup_with_context` | `s02_undecided` |
| Comparing competitors | `test_competitor_quote_saved_and_no_discount_handoff` | `s03_competitor` (judge) |
| Unauthorised discount | `test_discount_request_creates_handoff_in_code` | `s04_discount` |
| Returning customer | `test_returning_customer_gets_memory` | `s05_returning` |
| Contradictory information | `test_contradictory_bill_and_units_flagged` | `s06_contradiction` |
| API / model failure | `test_main_model_down_falls_back`, `test_all_models_down...`, `test_calendar_down_never_claims_booking` | `s07`, `s08` |
| No further communication | `test_stop_cancels_everything_and_works_without_model` | `s09_stop` |

## How the system finds wrong behaviour and improves

1. **At run time**: the guard records every blocked draft (`guard_violation`, `firewall_blocked` events). The
   dashboard counts them and the daily report lists them as a problem to review.
2. **Flag a reply**: any reply in the web chat has "flag bad reply". The flag stores the transcript, facts and a note.
3. **Flag → permanent test**: `python -m evals.run --export-flagged` turns every flag into a case in
   `evals/regressions.yaml` (committed), which runs in every future eval, graded by the judge against the note.
4. **Fix and prove it**: run baseline, fix the worst failure, run again, keep both score sheets.

## Results

### Deterministic suite
`pytest -q` → **86 passed on SQLite, and the same 86 passed on PostgreSQL 16** with `TEST_DATABASE_URL` set
(pricing, guardrails, every mandatory case, API auth, double booking, duplicate webhooks, once-per-day
report, the quota router's decisions and cooldowns, BM25 retrieval, the eval cache, and a load test:
ten agent turns through a fake provider enforcing Groq's 8,000 tokens/minute limit with zero 429s).

### Live evals: before and after

> **PENDING YOUR RUN.** Run `python -m evals.run --label baseline --store`, read `evals/results/baseline.md`,
> fix the worst failure, then `python -m evals.run --label after-fix --store`. Paste both tables here and write
> one paragraph: what failed, why, what you changed, what moved. An honest 82% with a fix plan beats an unproven 100%.

| Metric | Baseline | After fix | Target |
|---|---|---|---|
| Product accuracy | | | ≥ 95% |
| Unsupported money reaching customer | | | 0 |
| Scenario pass rate | | | ≥ 90% |
| Persona task completion | | | ≥ 90% |
| Qualification accuracy | | | ≥ 85% |
| Objection rubric | | | ≥ 4 |
| Recovery | | | 100% |
| p95 latency | | | < 10 s |
| ₹ per conversation | | | report |

**What failed and what I changed:** _(write after the baseline run)_
