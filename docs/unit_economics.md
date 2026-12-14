# Unit economics

**On the free stack the actual spend is ₹0.** This page answers the question an evaluator will ask
next: *what would it cost in production, on paid plans?* The dashboard shows both numbers: ₹0 spent, and
the same calls priced at paid rates (`paid_usd_per_m` in `app/models.yaml`, assumptions to confirm).

Every input below is an **assumption until replaced by logs**. The dashboard shows measured tokens and paid-rate cost
per conversation and per booking; copy those numbers here after the live eval.

## If the main model were Gemini 3.8 Flash on a paid plan (template from the build manual)

| Input | Value | Source |
|---|---|---|
| Gemini 3.8 Flash input price | $1.50 / M tokens | Paid rate from 1 Jan 2027 |
| Gemini 3.8 Flash output price | $7.50 / M tokens | Paid rate from 1 Jan 2027 |
| Tokens per conversation | 40,000 in, 3,000 out | **Assumption** → replace with `tokens_per_conversation` from the eval |
| USD → INR | ₹90 | Assumption |

Cost per conversation = 40,000 × 1.50/1M + 3,000 × 7.50/1M = $0.06 + $0.0225 = **$0.0825 ≈ ₹7.4**

With an assumed 8% of conversations booking a survey: model cost per booked survey ≈ ₹7.4 ÷ 0.08 ≈ **₹93**.

Why input tokens dominate: each tool round resends the context. The design keeps context small (rules + DB state +
last 8 messages, not the whole history), and estimates come from one tool call rather than long reasoning.

## Full cost per booked survey (fill in)

| Item | Per month | Notes |
|---|---|---|
| Model calls | ₹0 today (free tiers); paid-rate figure from logs | `llm_calls.cost_usd` = shadow cost at paid rates |
| Hosting | free now; paid tier in production | Render free sleeps after 15 min idle: unacceptable for real customers |
| Database | free now; paid tier past 500 MB or for no-pause | Supabase free pauses after a week idle |
| Messaging | Telegram free; WhatsApp in production costs per conversation | Most Indian customers expect WhatsApp |
| Human time | advisor minutes per handoff × handoffs | The largest real cost; the agent's job is to spend it only on qualified leads |

## What it is worth

The comparison that matters to the sales head: **cost per booked survey with the agent vs without**. Without it, the
cost is salesperson time on first replies, qualification calls and forgotten follow-ups. Even at 10× the assumed model
cost (~₹930 per booking), it is small next to one wasted engineer visit or one lost ₹1.4–3.2 lakh sale. The honest
claim is not "AI is cheaper" but "AI makes every rupee of human time land on a qualified lead".
