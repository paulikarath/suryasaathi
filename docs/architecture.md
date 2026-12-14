# Architecture

One FastAPI service and one Postgres database. Fewer moving parts means every part can be debugged in an evaluation.

```mermaid
flowchart LR
  subgraph Channels
    TG[Telegram bot<br/>webhook + secret header]
    WEB[Web chat page<br/>lead form + consent]
  end
  subgraph FastAPI["FastAPI service (Render)"]
    MAIN[main.py routes]
    AG[agent.run_turn<br/>max 5 tool rounds]
    GR[guardrails.py<br/>opt-out, discount,<br/>money firewall]
    TL[tools.py<br/>save_facts, get_estimate,<br/>search_kb, slots, booking,<br/>follow-up, handoff, opt-out]
    PR[pricing.py<br/>pure functions]
    LLM[llm.py + router.py<br/>quota-aware pool, cooldowns,<br/>retries, cache, call log]
    FU[followups.py<br/>who / when / channel / stop]
    RP[reports.py<br/>dispositions, metrics,<br/>insights, daily report]
    DASH[Dashboard<br/>Chart.js, password]
  end
  subgraph External
    GROQ[Groq free: gpt-oss-120b,<br/>qwen3.8-27b, gpt-oss-20b]
    GEM[Mistral / Gemini /<br/>OpenRouter free tiers]
    CRON[cron-job.org<br/>every 10 min]
    MGR[Manager Telegram chat]
  end
  DB[(Supabase Postgres<br/>leads, messages, products,<br/>subsidies, bookings, followups,<br/>handoffs, llm_calls, traces,<br/>events, reports)]

  TG --> MAIN
  WEB --> MAIN
  MAIN --> AG
  AG --> GR
  AG --> LLM
  AG --> TL
  TL --> PR
  TL --> DB
  LLM -->|first choice with headroom| GROQ
  LLM -. per-minute or daily quota full, 429 .-> GEM
  CRON -->|POST /tasks/tick| MAIN
  MAIN --> FU --> DB
  MAIN --> RP --> DB
  RP --> MGR
  FU --> TG
  DASH --> DB
```

## One turn, step by step

1. **Dedupe**: Telegram retries slow webhooks; `messages.external_id` is unique, so a repeated update is ignored.
   The webhook answers immediately and does the work in a background task.
2. **Opt-out in code**: `STOP`, "don't message me" and similar are matched by regex before any model call.
   Opt-out cancels every pending follow-up. It works with every model down.
3. **Human takeover**: if a human has taken the lead, the bot stays silent and forwards the message to the manager.
4. **Returning customer**: if the last message was more than 6 h ago, the model gets the gap plus the stored summary
   and facts, so it continues instead of starting over.
5. **Discount request in code**: a regex creates the handoff before the model runs; the model is told it already exists.
6. **Context** = rules + current state from the database (facts, missing facts, stage, booking, summary) + last 8
   messages. Long conversations stay cheap; memory lives in the database, not in the prompt.
7. **Tool loop** (max 5 rounds): the model calls tools; every tool validates its arguments and does the real work.
8. **Output guard**: every rupee amount in the draft must match a tool result, a database figure for this lead, or a
   number the customer said (2% tolerance for "₹1.4 lakh"). A booking claim needs a confirmed `book_survey`. On a miss:
   one rewrite with the reason; on a second miss, a safe template. Every verdict is stored in the trace.
9. **Trace**: facts known, tools called with arguments and results, models used, latency, tokens, cost, guard verdicts.
10. **Plan follow-up**: code decides the next touch from the stage and policy.

## Model routing on free tiers

See `docs/free_stack.md`. In short: every call picks the first model in its role's preference list with
headroom this minute and today; a 429 puts that model in cooldown for exactly as long as the provider asked;
usage lives in `quota_usage` so restarts share it; every decision is logged in `llm_calls.router` and shown
in the trace.

## Failure handling

| Failure | What happens | What the customer sees |
|---|---|---|
| Model returns 429 | Cooldown for the provider's retry-after; next model in the pool at once | Normal reply |
| Model 5xx / network error | One retry after 0.7 s, then next model | Normal reply, slightly slower |
| Model timeout (15 s) | No retry on the same model; next model | Normal reply |
| Per-minute quota full everywhere | Wait up to 8 s for the next minute, then safe path | Slightly slower, or the safe reply |
| Every model out of quota or down | Fixed message + human callback queued in 15 min + event | "Technical problem, an advisor will get back to you" |
| Calendar down | `book_survey` returns booked=false and queues a human callback; guard blocks any "booked" claim | Honest "could not book, someone will call" |
| Tool raises | Error becomes a tool result the model can read | Model explains or hands off |
| Model loops | Hard cap of 5 rounds, then handoff | "An advisor will help" |
| Duplicate webhook | Unique `external_id` | Nothing doubled |
| Two ticks overlap | Follow-up claimed with `UPDATE ... WHERE status='pending'` (rowcount 1 wins) | Exactly one message |
| Two customers pick the same slot | Partial unique index on confirmed `bookings.slot_at` | Second one is asked to pick again |

Chaos switches on the dashboard break the main model or the calendar live, to show these paths.

## Scheduler

cron-job.org calls `POST /tasks/tick` every 10 minutes with `X-Tick-Secret`. One tick: send due follow-ups
(rechecking consent, opt-out and takeover at send time, only 9:00–20:00 IST), summarise conversations quiet for 30
minutes, and generate the daily report once after 21:00 IST (one per date, enforced by the primary key). It also keeps
Render awake and Supabase active. A demo clock offset lets one day pass in one click.

## Design decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Prices in SQL, not the prompt | A price change is one row; the model cannot misremember | Model must call a tool before quoting |
| No discount tool | The model cannot give what it has no tool for | Every discount request needs a human |
| OpenAI-format HTTP for every provider | One client; adding a provider is a few lines of YAML | Lose provider-specific SDK extras |
| Pool of free models instead of one paid model | ₹0; no single provider outage stops the agent | ~5 turns/minute on Groq alone; slight quality variation |
| ISO-8601 text timestamps, TEXT JSON | Same SQL on Postgres and SQLite; tests run without Supabase | No native timestamp functions (none needed) |
| BM25 retrieval in Python | 20 chunks: zero calls, zero cost, works with every model down | Would add embeddings + pgvector past a few thousand chunks |
| One process, no queue | Free tier, simple to debug | Background tasks die on restart; cron retries due work |
| Web leads get a simulated outbox | No unsolicited messages to real people from a prototype | Not a real second channel |
