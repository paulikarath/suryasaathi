# The free stack: running SuryaSaathi for ₹0

> **Simple setup in use:** the active pool is Groq's three free models only (one key, no card). Mistral,
> Gemini, OpenRouter and Ollama are defined in `app/models.yaml` but not in any role; add one by putting its
> key in `.env` and its id in the role lists.

Every service in this build has a free tier with no card and no billing. The hard part is not hosting:
it is that **no single free model can carry an agent**. This document is the engineering answer.

## The constraint, measured

| Provider (free tier, Dec 2026) | Per-minute | Per-day | Catch |
|---|---|---|---|
| Groq: gpt-oss-120b, qwen3.8-27b, gpt-oss-20b (each separately) | 30 requests, **8,000 tokens** | 1,000 requests, 200,000 tokens | Limits per model per organisation |
| Mistral: mistral-small-latest | ~1 request/second (not published) | Not published | Free mode may use your data for training |
| Google AI Studio: gemini-3.8-flash / flash-lite | Check AI Studio (third-party reports: 5) | Check AI Studio (reports: 20) | Free-tier content may be used to improve Google products |
| OpenRouter `:free` models (e.g. Gemma 4 31B) | 20 requests | 50 requests | Free providers may log prompts |
| Ollama on your laptop (qwen3:8b) | Your hardware | Unlimited | Slower; not reachable from Render |
| Cerebras | No longer a free tier (trial credit needs a card) | | Excluded |

Numbers change without notice; `app/models.yaml` holds them in one place. Check each console's Limits
page on day 1. One report says Groq's free daily requests drop to 100 per model from 14 Dec 2026: if your
console shows that, edit the file. The router also corrects itself at run time (below).

One agent turn = rules (~680 tokens) + current state from the database + tool schemas (~820 tokens) +
budgeted history, sent once per tool round: **two calls of ~2,800 tokens each**. On
one 8,000 tokens/minute model, that is about one turn a minute. A single-model free build stalls the
moment two people chat at once.

## The answer: a quota-aware router (`app/router.py`)

Every model call goes through `router.pick()`:

1. **Candidates** = the role's preference list in `models.yaml` (`agent`, `summary`, `judge`, `simulator`),
   minus models with no key, models that cannot call tools when tools are needed, and models in cooldown.
2. **Estimate** this request's tokens (characters ÷ 3.6 + 400 for the answer).
3. **Check** each candidate's usage this minute and today (table `quota_usage`, shared across processes
   and restarts) against its limits with 8% headroom. Take the first that fits.
4. If only **per-minute** limits block everyone and a minute frees up within the wait budget (25 s live,
   70 s in evals), wait. If **daily** limits block everyone, raise `LLMUnavailable`: the agent's safe path
   replies honestly and queues a human callback.
5. After the call, `record()` adds the **real** token count from the response.
6. On a **429**, the model goes into **cooldown** for exactly as long as the provider asked
   (`retry-after`, "try again in 1m30s", or until UTC midnight for daily caps), and the call moves to the
   next model at once. Account or config errors (401/402/403/404: bad key, billing, unknown model) pause the
   model for 6 hours, since they will not fix themselves. A wrong number in `models.yaml` therefore costs one failed call, not an outage.
7. Every decision is written to `llm_calls.router`, e.g.
   `groq/gpt-oss-120b: minute tokens 5400+2900>8000; chose groq/qwen3.8-27b (est 2900 tok)`. Click any
   reply's trace to see why that model answered.

Cross-provider details that make mid-turn switching safe:

- **Mistral** only accepts 9-character alphanumeric tool-call ids; Groq's are longer. `llm.sanitize()`
  maps ids deterministically, so a turn can start on Groq and finish on Mistral.
- **Gemini's** thought signatures are kept for Gemini and stripped for everyone else.
- **Qwen-style `<think>` blocks** are stripped from replies before a customer sees them.

Tested in `tests/test_router.py`. The key test pushes ten agent turns through a fake provider that
enforces Groq's real 8,000 tokens/minute limit: **zero 429s**, load spread across all three models, and
every turn that did not fit got the safe reply (never an error or an invented answer).

## Fewer tokens per turn

| Technique | Where | Effect |
|---|---|---|
| Compact tool descriptions | `tools.TOOLS` | ~1,065 → 824 tokens for the full set |
| History under a character budget (newest first, ~1,100 tokens); older context lives in the DB summary and facts | `agent.build_context` | Context stops growing with conversation length |
| BM25 retrieval in pure Python instead of embeddings | `app/retrieval.py` | KB search costs zero calls and works with every model down |
| Opt-out, discount detection, pricing, booking, follow-up timing, report numbers are all code | everywhere | Most of the system needs no model at all |

## Evaluations on free quota

- `python -m evals.run --plan` estimates the run's calls and tokens and compares them with what the pool
  has left today, before spending anything.
- **Response cache** (`app/cache.py`, `evals/.cache/`): an unchanged case replays from disk at no cost. Change
  a prompt and its cases miss the cache, so a fix is always tested against fresh output.
- **Judge and simulated customers** use their own roles, with a local Ollama model first when
  `OLLAMA_BASE_URL` is set, so they do not spend the agent's cloud quota and the judge is a different
  model family from the agent.
- Evals wait up to 70 s for per-minute quota instead of failing.

## Throughput, honestly

| Pool | Sustained agent turns per minute (approx.) |
|---|---|
| Groq's three free models only, no waiting | ~4 (measured in the load test) |
| Same, live replies allowed to wait up to 25 s for the next minute | more, at the cost of slower replies at peaks |
| Daily ceiling, Groq only at 100 requests/day per model | ~300 calls ≈ 100+ customer turns |

That is plenty for a prototype, a demo and evaluations. It is not enough for a real business with many
customers at once. Moving to paid is a config change in `models.yaml` (raise the limits), not a code change.

## Data and terms

Free tiers often use or log your prompts (Gemini free tier, Mistral free mode, some OpenRouter providers).
That is acceptable here only because **all customer data is synthetic**. A real deployment must move to
paid tiers or self-hosted models before real customer data flows through it.
