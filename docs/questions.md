# Questions the evaluators may ask

> Draft answers grounded in what this code actually does. Rewrite each one in your own words before submitting
> (the manual asks for that, and you will be asked follow-ups live). Each answer names the file that proves it:
> open that file and check you can explain it line by line.

## The five questions from the brief

**Who pays for this agent, and which number does it improve for them?**
The installer's sales head. It improves surveys booked per 100 enquiries, and so the cost per booked survey, by
replying in seconds, qualifying every lead the same way, and following up with every undecided lead instead of
forgetting them. (`docs/business.md`, funnel on the dashboard)

**What exactly counts as a conversion?**
A confirmed site-survey slot for a qualified lead with name and phone. Not the sale: a ₹2 lakh decision needs an
engineer to see the roof before an honest firm quote exists. The booking is confirmed only when the database insert
succeeds; a unique index stops two people getting the same slot. (`tools.book_survey`, `schema.sql`)

**What must the agent never do?**
Quote a rupee figure no tool or customer gave (the money firewall checks every amount before sending), claim a booking
that did not happen, offer a discount (it has no tool to change price), promise subsidy approval or exact savings, ask
for OTPs or bank details, message someone who said STOP, or message outside 9 am–8 pm. It always says it is an AI.
(`guardrails.py`, `agent._guard`)

**When does a human take over?**
Discount or price-match requests (detected in code before the model runs), complaints, renters and apartments,
anything outside the tools, the customer asking for a person, calendar failure during booking, both models down, or
the tool-loop limit. The handoff carries a summary; "Take over" on the dashboard mutes the bot for that lead.
(`tools.create_handoff`, dashboard handoff queue)

**What happens if the AI model is down for an hour?**
There is no single model: every call goes through a quota-aware router over several free models from
different providers (Groq, Mistral, Gemini, OpenRouter). A failing model gets one retry, a 429 puts it in
cooldown for as long as the provider asked, and the call moves to the next model. If all are down, the customer gets an honest "technical problem" message and a human callback is queued, so nobody
is lost. Opt-out, follow-up scheduling, the daily report numbers and the dashboard keep working because they are plain
code and SQL; follow-up texts fall back to templates. Every failed call is logged with its error. I can show this
live with the chaos switch. (`llm.chat`, `agent.run_turn` except-branch, `followups.compose`)

## Likely live changes ("we may introduce new requirements")

| Request | What I change | Time |
|---|---|---|
| Price or subsidy changes | One row in `products` or `subsidies` (Supabase table editor). No code, no prompt, no redeploy. Evals pick up the new expected values automatically because they compute them from the database. | 1 min |
| New product, e.g. a battery | Row in `products`, a `battery` field on the `get_estimate` schema, two tests | 20 min |
| New discount rule | A row in `offers` (amount, min kW, expiry); `pricing.apply_offer` already enforces min size; add a test | 10 min |
| New channel | An adapter that turns the incoming message into `run_turn(lead_id, text)` and one branch in `channels.send` | 30–60 min |
| New report metric | One query in `reports.metrics`, one card in `dashboard.html` | 15 min |
| Change follow-up timing | `followups.NURTURE` dictionary | 2 min |

## Other questions worth preparing

**Why is pricing not in the prompt?** A prompt is a suggestion; the model can misremember or "round" a number, and a
price change would need a redeploy. In the database a change is one row, and the firewall can check every amount the
model writes against what the tools returned.

**How do you know the agent is right?** 86 deterministic tests where a scripted fake model deliberately lies, and the
tests check nothing wrong reaches the customer; plus live evals on the real models: 25 fact questions whose expected
answers are computed from the database, 12 scenarios including all seven mandatory cases, 30 labelled leads for
qualification, simulated customers for task completion, and a second model as judge for tone and objection handling.

**How does it get better over time?** Bad replies are flagged from the chat, exported into `evals/regressions.yaml`
and run forever after. Blocked drafts are logged and surfaced in the daily report.

**Why several free models instead of one?** Measured: one agent turn is two calls of ~2,800 tokens, and Groq's
free tier allows 8,000 tokens per minute per model, so one free model handles about one turn a minute. Three
Groq models, routed by remaining quota, handle several, at ₹0, and no single provider outage stops
the agent. The order in the pool comes from my benchmark.

**How does the router know a model is out of quota?** Two ways: it counts every call's real tokens per minute
and per day in the database and compares them with the limits in `models.yaml`; and when a provider still
answers 429, it reads the retry-after and cools that model down for exactly that long. The trace shows the
decision.

**What would it cost on paid plans?** The dashboard prices every call at paid rates next to the ₹0 actual
spend; `docs/unit_economics.md` has the per-conversation and per-booking numbers.

**What does a conversation cost?** Logged per call at paid rates. The manual's template gives ~₹7.4 per conversation
and ~₹93 per booked survey at an 8% booking rate; my measured numbers are in `docs/unit_economics.md`.

**How do you stop duplicate replies?** Telegram retries slow webhooks. The webhook answers at once and works in the
background, and `messages.external_id` is unique, so a repeat is ignored.

**What if two cron ticks run at the same time?** Each follow-up is claimed with
`UPDATE ... SET status='sending' WHERE id=? AND status='pending'`; only one tick gets rowcount 1.

**Why is consent rechecked at send time?** The customer can say STOP between scheduling and sending. Checking only at
schedule time would message someone who opted out.
