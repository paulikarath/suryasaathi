# Model selection (free stack)

Rule: **choose from measurements on our own test set**, and on the free stack, pick a *pool* rather than a
model. See `docs/free_stack.md` for why one free model cannot carry the agent.

## What each job needs, and what was chosen

| Job | Choice | Why | Alternatives considered | Trade-off accepted |
|---|---|---|---|---|
| Conversation + tool calling | **Pool** (`models.yaml` role `agent`): gpt-oss-120b → qwen3.8-27b on Groq → Mistral Small → Gemini 3.8 Flash → gpt-oss-20b → Gemma 4 on OpenRouter → local Ollama | Each Groq model has its own free quota, so three models triple capacity; different providers mean one outage cannot take the agent down | A single paid model (costs money); a single free model (≈1 turn/minute) | Quality varies slightly by model; the money firewall and code-side rules make that safe |
| Summaries / dispositions | Role `summary`: Mistral Small first | Keeps the Groq per-minute budget for live replies | Same model as the agent | One more provider key to manage |
| Judge (evals) | Role `judge`: local Ollama, then Mistral, then Qwen | Different family from the agent's first choice, which reduces self-grading bias; local means no quota | Judging with the agent's own model | A small local judge is noisier: check a sample of its scores by hand |
| Simulated customers | Role `simulator`: local Ollama first | Free and unlimited | Cloud models (spend quota) | Simulated customers are kinder than real ones |
| Retrieval | **BM25 in Python** + a small synonym map (Hinglish included) | 20 chunks in plain words; zero calls, zero cost, works offline | Gemini embeddings (quota), pgvector (unneeded at this size) | Misses paraphrases with no shared words: covered by synonyms and tested in `tests/test_retrieval.py` |
| Intent (opt-out, discount) | Regex in code | Must work with every model down | A classifier model | Unusual phrasings: the model also has an opt-out tool |
| Lead qualification | Transparent score in code + model intent label | Explainable; no outcome data exists to train on | Learned model | Revisit with real outcomes |
| Speech | Not used | Text channels | Groq Whisper (free) | Excludes voice-only customers today |

## Benchmark

> **PENDING YOUR RUN:** `python -m evals.run --plan --benchmark --runs 3` first, then
> `python -m evals.run --benchmark --runs 3 --label v1 --store` (each model alone, no fallback). If quota
> is short, run `--runs 1` on one day and add runs on the next: the cache keeps finished work.

| Model | Pass rate | Product accuracy | Scenarios | p50 (s) | p95 (s) | ₹/conversation at paid rates | Errors |
|---|---|---|---|---|---|---|---|
| groq/gpt-oss-120b | | | | | | | |
| groq/qwen3.8-27b | | | | | | | |
| mistral/small | | | | | | | |
| groq/gpt-oss-20b | | | | | | | |

Decision rule (written before running): order the `agent` role by pass rate; a model more than 10 points
below the best leaves the agent role (it can stay in `summary`). Write the final order and the numbers here.
