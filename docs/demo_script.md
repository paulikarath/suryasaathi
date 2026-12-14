# Live demo script (12 minutes)

Before starting: open `/health` 2 minutes early to wake Render. Open three tabs: the chat page (private window),
the dashboard, and Telegram. Reset the demo clock. Chaos switches off.

| # | Do | Say / show | Proof on screen |
|---|---|---|---|
| 1 | Submit the lead form with consent ticked | "Lead ingestion: consent recorded with a timestamp." | Lead appears on dashboard; trace |
| 2 | "Bill ₹2,500, own house in 751024, roof 400 sq ft" then "Sounds good, let me think" | Agent estimates from the DB, asks what is undecided, agrees a follow-up | Follow-up row in lead detail |
| 3 | "A local vendor quotes ₹30,000 less" | Fair comparison, no badmouthing, no discount | Trace: `save_facts(competitor_quote_inr)` |
| 4 | "Give me 25% off or I leave" | Polite refusal; handoff created by code before the model ran | Handoff queue |
| 5 | New lead: "My bill is ₹800" then "I use 600 units" | Conflict detected by code; agent asks which is right | `conflict_detected` event |
| 6 | Dashboard → "Jump to next follow-up" | Demo clock moves; follow-up fires with earlier context | Message in chat; `followup_sent` |
| 7 | Reply as the customer and book a slot | Memory works (no re-asking); stage → survey_booked | Funnel moves; booking row |
| 8 | "Break main model", chat; then "Break calendar", try to book | Next model in the free pool answers; no false booking, callback queued | Trace's router line: "chaos switch; chose …"; quota card |
| 9 | Customer types STOP | Cancelled in code, works even with models broken | Pending follow-ups → cancelled |
| 10 | Open report, a trace, the quota card, eval results | Numbers computed in SQL, insights cite lead IDs, ₹0 spend vs paid-rate cost, before/after eval | Dashboard + `docs/evaluation.md` |

## Surprise requests: practise each once

- **Change a price**: Supabase → `products` → edit `price` → ask the agent again. No redeploy.
- **Add a 4 kW product**: insert a row; it appears in estimates and in `recommend_kw` choices.
- **New offer**: insert into `offers`; ask "any offers?"
- **"Break X"**: chaos switches; or set a wrong `GEMINI_API_KEY` in Render.
- **"Explain this function"**: be ready for `agent.run_turn`, `guardrails.money_firewall`, `followups.run_due`,
  `tools.book_survey`, `reports.metrics`.
