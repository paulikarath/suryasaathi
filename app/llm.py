"""One chat() for every free provider (all speak the OpenAI chat-completions format), routed by quota.

Per call: pick a model with headroom (router.pick) -> call it with a 15 s timeout -> on 429, cool that
model down for as long as the provider asks and move on at once -> on 5xx/network errors, one retry,
then move on -> record real tokens -> log the call with the router's reasoning.
If every model is out of capacity, LLMUnavailable is raised and the agent's safe path takes over.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field

import httpx

from app import cache, config, db, router

ROLE_FOR_PURPOSE = {"turn": "agent", "turn_retry": "agent", "followup": "agent", "setup_check": "agent",
                    "summary": "summary", "report": "summary", "judge": "judge", "simulator": "simulator"}


class LLMUnavailable(Exception):
    """No model in the pool could serve the call."""


@dataclass
class Reply:
    text: str
    tool_calls: list[dict]
    model: str
    provider: str
    raw_message: dict = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    cached: bool = False

    def as_message(self) -> dict:
        msg = {"role": "assistant", "content": self.text or None}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        return msg


OVERRIDE_CHAIN: list[str] | None = None  # benchmark: force one model (no fallback)


def cost_usd(spec: router.ModelSpec, tokens_in: int, tokens_out: int) -> float:
    """Shadow cost at paid rates. Actual spend on the free stack is zero."""
    return (tokens_in * spec.paid_in + tokens_out * spec.paid_out) / 1_000_000


def _log(trace_id, lead_id, purpose, spec, tin, tout, ms, error=None, cached=False, why=None):
    try:
        db.execute(
            "INSERT INTO llm_calls (id, trace_id, lead_id, purpose, provider, model, tokens_in, tokens_out, latency_ms, "
            "cost_usd, cached, router, error, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (db.new_id(), trace_id, lead_id, purpose, spec.provider if spec else None, spec.id if spec else None,
             tin, tout, ms, cost_usd(spec, tin, tout) if spec else 0, int(cached), (why or "")[:500], error,
             db.now_iso()))
    except Exception:
        pass  # logging must never break a customer reply


def _mistral_id(call_id: str) -> str:
    """Mistral requires 9-char alphanumeric tool-call ids; other providers use longer ones. Map stably so a
    turn can switch provider mid-loop."""
    return hashlib.sha1(call_id.encode()).hexdigest()[:9]


def sanitize(messages: list[dict], spec: router.ModelSpec) -> list[dict]:
    out = []
    for m in messages:
        m = dict(m)
        if m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                tc = dict(tc) if spec.provider == "gemini" else {k: v for k, v in tc.items() if k in ("id", "type", "function")}
                if spec.provider == "mistral":
                    tc["id"] = _mistral_id(tc.get("id", ""))
                calls.append(tc)
            m["tool_calls"] = calls
        if m.get("role") == "tool" and spec.provider == "mistral":
            m["tool_call_id"] = _mistral_id(m.get("tool_call_id", ""))
        out.append(m)
    return out


_THINK = re.compile(r"<think>.*?</think>", re.S)


class RateLimited(Exception):
    def __init__(self, seconds: float, msg: str):
        super().__init__(msg)
        self.seconds = seconds


def _call_once(spec: router.ModelSpec, messages, tools, json_mode: bool) -> Reply:
    body: dict = {"model": spec.model, "messages": sanitize(messages, spec), **spec.params}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if json_mode and spec.json_mode:
        body["response_format"] = {"type": "json_object"}
    t0 = time.monotonic()
    r = httpx.post(f"{spec.base_url.rstrip('/')}/chat/completions", json=body,
                   headers={"Authorization": f"Bearer {spec.api_key}"}, timeout=config.LLM_TIMEOUT_S)
    ms = int((time.monotonic() - t0) * 1000)
    if r.status_code == 429:
        raise RateLimited(router.retry_after_seconds(r.headers, r.text), f"429: {r.text[:200]}")
    if r.status_code >= 400:
        raise httpx.HTTPStatusError(f"{r.status_code}: {r.text[:300]}", request=r.request, response=r)
    data = r.json()
    msg = data["choices"][0]["message"]
    usage = data.get("usage") or {}
    text = _THINK.sub("", msg.get("content") or "").strip()
    return Reply(text=text, tool_calls=msg.get("tool_calls") or [], model=spec.id, provider=spec.provider,
                 raw_message=msg, tokens_in=usage.get("prompt_tokens", 0), tokens_out=usage.get("completion_tokens", 0),
                 latency_ms=ms)


def _transient(e: Exception) -> bool:
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code in (500, 502, 503, 504)
    return isinstance(e, httpx.TransportError) and not isinstance(e, httpx.TimeoutException)


def chat(messages: list[dict], tools: list[dict] | None = None, *, purpose: str = "turn",
         trace_id: str | None = None, lead_id: str | None = None, models: list[str] | None = None,
         json_mode: bool = False) -> Reply:
    p = router.pool()
    if models or OVERRIDE_CHAIN:
        candidates = [p.get(m) for m in (models or OVERRIDE_CHAIN)]
    else:
        candidates = p.role(ROLE_FOR_PURPOSE.get(purpose, "agent"))
    est = router.estimate_tokens(messages, tools)

    key = cache.key(candidates[0].id if (models or OVERRIDE_CHAIN) else ROLE_FOR_PURPOSE.get(purpose, "agent"),
                    messages, tools, json_mode)
    hit = cache.get(key)
    if hit:
        spec = p.get(hit["model"])
        reply = Reply(**{k: v for k, v in hit.items() if k != "cached"}, cached=True)
        _log(trace_id, lead_id, purpose, spec, reply.tokens_in, reply.tokens_out, reply.latency_ms, cached=True,
             why="cache hit")
        return reply

    # Chaos switch: the "main model" is the first model in the list that is actually usable (has a key).
    chaos_id = None
    if db.get_setting("chaos_main_model") == "on" and not (models or OVERRIDE_CHAIN):
        chaos_id = next((c.id for c in candidates if c.available), None)
    tried: set[str] = set()
    notes: list[str] = []
    waited = 0.0
    while True:
        remaining = [c for c in candidates if c.id not in tried]
        try:
            spec, skipped = router.pick(remaining, est, need_tools=bool(tools), skip_id=chaos_id)
        except router.NoCapacity as nc:
            # Only per-minute limits block us and a minute frees soon: wait, within the budget.
            if nc.wait_s is not None and waited + nc.wait_s <= config.ROUTER_MAX_WAIT_S:
                router.wait_for(nc.wait_s)
                waited += nc.wait_s
                notes.append(f"waited {nc.wait_s:.0f}s for per-minute quota")
                continue
            _log(trace_id, lead_id, purpose, None, 0, 0, 0, error="no capacity", why="; ".join(notes + nc.reasons))
            raise LLMUnavailable("no free model has capacity: " + "; ".join(notes + nc.reasons)) from None
        why = "; ".join(notes + skipped + [f"chose {spec.id} (est {est} tok)"])
        for attempt in range(2):
            t0 = time.monotonic()
            try:
                reply = _call_once(spec, messages, tools, json_mode)
                router.record(spec.id, (reply.tokens_in + reply.tokens_out) or est)
                _log(trace_id, lead_id, purpose, spec, reply.tokens_in, reply.tokens_out, reply.latency_ms, why=why)
                cache.put(key, reply)
                return reply
            except RateLimited as e:
                router.record(spec.id, 0)
                router.cooldown(spec.id, e.seconds, str(e))
                _log(trace_id, lead_id, purpose, spec, 0, 0, int((time.monotonic() - t0) * 1000), error=str(e)[:300], why=why)
                notes.append(f"{spec.id}: 429, cooling {e.seconds:.0f}s")
                break
            except Exception as e:  # noqa: BLE001
                _log(trace_id, lead_id, purpose, spec, 0, 0, int((time.monotonic() - t0) * 1000), error=str(e)[:300], why=why)
                notes.append(f"{spec.id}: {type(e).__name__} {str(e)[:120]}")
                # Bad key (401/403), billing (402) or unknown model (404) will not fix itself in a minute.
                if isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (401, 402, 403, 404):
                    router.cooldown(spec.id, 6 * 3600, f"account/config error: {str(e)[:150]}")
                if not (_transient(e) and attempt == 0):
                    break
                time.sleep(0.7)
        tried.add(spec.id)


def chat_json(messages: list[dict], *, purpose: str, lead_id: str | None = None, trace_id: str | None = None,
              models: list[str] | None = None) -> dict:
    reply = chat(messages, purpose=purpose, lead_id=lead_id, trace_id=trace_id, models=models, json_mode=True)
    text = reply.text.strip()
    m = re.search(r"\{.*\}", text, re.S)  # tolerate ```json fences or a sentence around the object
    return json.loads(m.group(0) if m else text)
