"""The quota router decides which free model serves each call. These tests pin its decisions."""
import httpx
import pytest

from app import db, llm, router

POOL = """
providers:
  t:  {base_url: "http://fake", key_env: T_KEY}
  nokey: {base_url: "http://fake", key_env: MISSING_KEY}
models:
  - {id: t/a, provider: t, model: a, limits: {rpm: 30, rpd: 1000, tpm: 8000, tpd: 200000}, context: 131072, tools: true, paid_usd_per_m: [1, 2]}
  - {id: t/b, provider: t, model: b, limits: {rpm: 30, rpd: 3, tpm: 8000, tpd: 200000}, context: 131072, tools: true}
  - {id: t/notools, provider: t, model: c, limits: {}, context: 131072, tools: false}
  - {id: nokey/x, provider: nokey, model: x, limits: {}, context: 131072, tools: true}
roles:
  agent: [nokey/x, t/a, t/b]
  summary: [t/notools, t/a]
"""


def install_pool(monkeypatch, tmp_path=None, text=POOL):
    import tempfile, os
    d = tmp_path or tempfile.mkdtemp()
    path = os.path.join(str(d), "models.yaml")
    open(path, "w").write(text)
    monkeypatch.setenv("MODELS_FILE", path)
    monkeypatch.setenv("T_KEY", "k")
    monkeypatch.delenv("MISSING_KEY", raising=False)
    router.reload_pool()
    return router.pool()


@pytest.fixture(autouse=True)
def _reset_pool():
    yield
    router.reload_pool()


def msgs(chars=100):
    return [{"role": "user", "content": "x" * chars}]


def test_skips_models_without_keys(monkeypatch):
    p = install_pool(monkeypatch)
    spec, reasons = router.pick(p.role("agent"), 1000, need_tools=True)
    assert spec.id == "t/a" and any("nokey/x: no key" in r for r in reasons)


def test_tools_needed_skips_models_without_tool_calling(monkeypatch):
    p = install_pool(monkeypatch)
    assert router.pick(p.role("summary"), 500, need_tools=True)[0].id == "t/a"
    assert router.pick(p.role("summary"), 500, need_tools=False)[0].id == "t/notools"


def test_per_minute_token_budget_spreads_load(monkeypatch):
    p = install_pool(monkeypatch)
    router.record("t/a", 6000)                       # 6k of t/a's 8k this minute
    spec, reasons = router.pick(p.role("agent"), 3000, need_tools=True)
    assert spec.id == "t/b"                          # 6k + 3k would exceed 8k*0.92 -> next model
    assert any("minute tokens" in r for r in reasons)


def test_daily_request_cap(monkeypatch):
    p = install_pool(monkeypatch)
    for _ in range(3):
        router.record("t/b", 10)
    router.record("t/a", 7500)
    with pytest.raises(router.NoCapacity) as e:
        router.pick(p.role("agent"), 1000, need_tools=True)
    assert e.value.wait_s is not None                 # t/a frees next minute; t/b is done for the day
    assert any("daily requests used" in r for r in e.value.reasons)


def test_request_bigger_than_tpm_is_never_sent(monkeypatch):
    p = install_pool(monkeypatch)
    ok, why, wait = router.check(p.get("t/a"), 9000)
    assert not ok and "bigger than its per-minute budget" in why and wait is None


def test_429_puts_model_in_cooldown_and_moves_on(monkeypatch):
    install_pool(monkeypatch)
    calls = []

    def fake_once(spec, messages, tools, json_mode):
        calls.append(spec.id)
        if spec.id == "t/a":
            raise llm.RateLimited(120, "429: rate limit")
        return llm.Reply(text="ok", tool_calls=[], model=spec.id, provider=spec.provider, tokens_in=50, tokens_out=5)

    monkeypatch.setattr(llm, "_call_once", fake_once)
    assert llm.chat(msgs()).text == "ok" and calls == ["t/a", "t/b"]
    assert router.cooling_until("t/a") is not None
    calls.clear()
    llm.chat(msgs())
    assert calls == ["t/b"]                           # t/a not even tried while cooling
    assert router.usage("t/b")["day"]["tokens"] == 110


def test_waits_for_minute_quota_within_budget(monkeypatch):
    from app import config
    p = install_pool(monkeypatch)
    for _ in range(3):
        router.record("t/b", 10)
    router.record("t/a", 7500)
    waited = []
    monkeypatch.setattr(router, "wait_for", lambda s: (waited.append(s), db.execute("DELETE FROM quota_usage WHERE win LIKE %s", ("m%",))))
    monkeypatch.setattr(config, "ROUTER_MAX_WAIT_S", 70.0)
    monkeypatch.setattr(llm, "_call_once", lambda spec, *a: llm.Reply(text="after wait", tool_calls=[], model=spec.id, provider="t"))
    assert llm.chat(msgs()).text == "after wait" and waited


def test_no_capacity_raises_unavailable(monkeypatch):
    from app import config
    install_pool(monkeypatch)
    for m in ("t/a", "t/b"):
        router.cooldown(m, 3600, "test")
    monkeypatch.setattr(config, "ROUTER_MAX_WAIT_S", 5.0)
    with pytest.raises(llm.LLMUnavailable):
        llm.chat(msgs())


def test_transient_error_retried_once_then_next(monkeypatch):
    install_pool(monkeypatch)
    calls = []
    req = httpx.Request("POST", "http://fake")

    def fake_once(spec, *a):
        calls.append(spec.id)
        if spec.id == "t/a":
            raise httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))
        return llm.Reply(text="ok", tool_calls=[], model=spec.id, provider="t")

    monkeypatch.setattr(llm, "_call_once", fake_once)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    assert llm.chat(msgs()).text == "ok" and calls == ["t/a", "t/a", "t/b"]


def test_retry_after_parsing():
    assert router.retry_after_seconds({"retry-after": "7"}, "") == 7
    assert router.retry_after_seconds({}, "Please try again in 1m30.5s") == 90.5
    assert router.retry_after_seconds({}, "Rate limit reached on tokens per day (TPD)") > 60


def test_mistral_tool_ids_are_mapped_consistently():
    spec = router.ModelSpec(id="m", provider="mistral", model="m", base_url="x", key_env=None)
    out = llm.sanitize([{"role": "assistant", "content": None, "tool_calls": [{"id": "call_abc123xyz_long", "type": "function",
                         "function": {"name": "f", "arguments": "{}"}}]},
                        {"role": "tool", "tool_call_id": "call_abc123xyz_long", "content": "{}"}], spec)
    a, t = out[0]["tool_calls"][0]["id"], out[1]["tool_call_id"]
    assert a == t and len(a) == 9 and a.isalnum()


def test_think_tags_stripped(monkeypatch):
    install_pool(monkeypatch)

    class R:
        status_code = 200
        headers = {}
        text = ""
        def json(self):
            return {"choices": [{"message": {"content": "<think>secret plan</think>Hello!"}}], "usage": {}}

    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: R())
    assert llm.chat(msgs()).text == "Hello!"


def test_cache_replays_without_quota(monkeypatch, tmp_path):
    from app import config
    install_pool(monkeypatch)
    monkeypatch.setattr(config, "LLM_CACHE", str(tmp_path / "c.db"))
    n = []
    monkeypatch.setattr(llm, "_call_once", lambda spec, *a: (n.append(1), llm.Reply(text="fresh", tool_calls=[], model=spec.id,
                                                                                   provider="t", tokens_in=10))[1])
    assert llm.chat(msgs()).text == "fresh"
    r = llm.chat(msgs())
    assert r.text == "fresh" and r.cached and len(n) == 1
    assert router.usage("t/a")["day"]["requests"] == 1


def test_ten_agent_turns_under_strict_8k_tpm_with_zero_429s(monkeypatch):
    """A fake provider enforces Groq's free limit (8,000 tokens/min per model) and rejects anything over it.
    Ten full agent turns (tool round + answer each) in the same minute: the router must spread them across
    the pool so the provider never has to say 429."""
    import json
    from app import agent, leads
    from tests.conftest import call
    pool_text = POOL.replace("rpd: 3", "rpd: 1000") + "  # same limits for both\n"
    install_pool(monkeypatch, text=pool_text.replace("agent: [nokey/x, t/a, t/b]", "agent: [t/a, t/b, t/c]").replace(
        "  - {id: t/notools", "  - {id: t/c, provider: t, model: c2, limits: {rpm: 30, rpd: 1000, tpm: 8000, tpd: 200000}, context: 131072, tools: true}\n  - {id: t/notools"))
    provider_minute = {}
    rejected = []
    script = {}

    def fake_once(spec, messages, tools, json_mode):
        tokens = int(len(json.dumps(messages) + json.dumps(tools or [])) / 3.6) + 300
        used = provider_minute.get(spec.id, 0)
        if used + tokens > 8000:
            rejected.append(spec.id)
            raise llm.RateLimited(30, "429 tpm")
        provider_minute[spec.id] = used + tokens
        lead_turn = sum(1 for m in messages if m.get("role") == "tool")
        if lead_turn == 0:
            return llm.Reply(text="", tool_calls=[call("save_facts", monthly_units=300)], model=spec.id, provider="t",
                             tokens_in=tokens - 300, tokens_out=300)
        return llm.Reply(text="Thanks! What is your pincode?", tool_calls=[], model=spec.id, provider="t",
                         tokens_in=tokens - 300, tokens_out=300)

    monkeypatch.setattr(llm, "_call_once", fake_once)
    from app import config
    monkeypatch.setattr(config, "ROUTER_MAX_WAIT_S", 0.0)
    served = []
    for i in range(10):
        lead = leads.create("web", f"load-{i}", name="L", consent=False)
        r = agent.run_turn(lead["id"], "I use 300 units a month")
        served.append(r["reply"])
    used_models = {row["model"] for row in db.query("SELECT DISTINCT model FROM llm_calls WHERE error IS NULL AND model IS NOT NULL")}
    assert rejected == []                                  # zero 429s from the provider
    assert used_models == {"t/a", "t/b", "t/c"}            # load was spread
    ok = sum(1 for t in served if t.startswith("Thanks"))
    # Capacity is finite: ~4 turns/minute on three 8k-TPM models with no waiting (measured; docs/free_stack.md;
    # live replies may also wait up to 25 s for the next minute). Whatever did not
    # fit got the honest safe reply plus a queued human callback, never an error or a made-up answer.
    assert all(t.startswith("Thanks") or "technical problem" in t for t in served) and ok >= 4


def test_quota_counters_survive_database_swaps(monkeypatch, tmp_path):
    """Evals swap DATABASE_URL to a throwaway copy per case; quota state must live in one shared place."""
    from app import config
    install_pool(monkeypatch)
    shared = f"sqlite:///{tmp_path}/quota.db"
    db.init_db(shared)
    monkeypatch.setenv("QUOTA_DATABASE_URL", shared)
    router.record("t/a", 5000)
    router.cooldown("t/b", 300, "429")
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{tmp_path}/case2.db")   # next eval case
    db.init_db()
    assert router.usage("t/a")["minute"]["tokens"] == 5000
    assert router.cooling_until("t/b") is not None
