# Known limitations and next steps

## Limitations (stated plainly)

- **Invented prices; not affiliated with any company.** Subsidy amounts are the published ones with an `as_of` date, but
  rules change: confirm with OREDA.
- **Free model capacity.** About 4 agent turns per minute on Groq's three free models without waiting (measured
  in `tests/test_router.py`); live replies may wait up to 25 s for the next minute instead of failing. Fine for a demo and evals, not for many simultaneous customers.
  Turns that do not fit get the honest safe reply and a human callback.
- **Free tiers may use or log prompts** (Gemini free tier, Mistral free mode, some OpenRouter providers).
  Acceptable only because all data is synthetic.
- **Free limits change without notice** (one report says Groq drops to 100 requests/day per model from
  14 Dec 2026). They live in one file (`app/models.yaml`) and the router's 429 cooldown absorbs surprises.
- **Response quality varies slightly by model** in the pool; the firewall and code-side rules make it safe, not identical.
- **Free hosting.** Render sleeps after 15 idle minutes (first reply after sleep takes ~1 minute); Gemini and Groq free
  limits are low; Supabase pauses after a week idle (the 10-minute tick prevents this).
- **Simulated customers are kinder and more predictable than real ones.** Conversion and task-completion numbers from
  personas are an upper bound.
- **No roof inspection.** Every estimate is provisional until the site survey.
- **Web leads have no real second channel.** Follow-ups to web leads go to an on-page outbox; email is simulated so the
  prototype never messages real people unsolicited.
- **Opt-out detection is regex first.** Unusual phrasings may slip past the regex (the model also has an opt-out tool,
  and the eval covers common phrasings). Odia is not covered.
- **Hinglish mirroring is lightly tested; Odia is not supported.** Not claimed beyond that.
- **Not a legal review** of TRAI commercial-communication rules or the DPDP Act. Consent is recorded with a timestamp,
  send hours are limited and STOP is honoured, but a real launch needs a compliance review.
- **Background tasks run in the web process.** A restart can drop an in-flight Telegram reply; scheduled work is safe
  because it lives in the database and the next tick picks it up.
- **Lead score is hand-written rules**, not learned from outcomes (there are no real outcomes yet).

## Next steps, in order of business value

1. WhatsApp Business channel (where Indian customers actually are), reusing `run_turn` through a new adapter.
2. Electricity-bill photo reading (Gemini image input) to fill units, tariff and consumer number automatically.
3. Learn the lead score from real survey → sale outcomes once a few hundred exist.
4. Odia replies, after building an Odia eval set.
5. Battery / hybrid products: a products row, one tool-schema field, two tests.
6. Add embeddings + pgvector once the knowledge base grows past a few thousand chunks.
7. For production: paid tiers (a limits change in `models.yaml`) or a self-hosted model.
