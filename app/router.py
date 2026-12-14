"""Quota-aware router over free model tiers.

The problem it solves: no single free model can carry this agent. Groq gives each model 1,000 requests
and 200,000 tokens a day but only 8,000 tokens a MINUTE; one agent turn (rules + state + history +
tool schemas, two or three model calls) can use most of that. Other free tiers cap requests per day.

So every call goes through pick():
  1. candidates = the role's preference list (models.yaml), minus models with no key, models that
     cannot do tools when tools are needed, and models in cooldown;
  2. for each, compare its usage this minute and today (table quota_usage) plus this request's
     estimated tokens against its limits;
  3. take the first that fits. If only per-minute limits block everyone and a minute frees up soon,
     wait for it; if daily limits block everyone, give up (the agent's safe path takes over).
After the call, record() adds the real token count; a 429 calls cooldown() for as long as the provider
asked. Usage lives in the database, so restarts and parallel workers share one picture.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import yaml

from app import db

HEADROOM = 0.92          # stay under 92% of a limit: our token estimate is approximate
CHARS_PER_TOKEN = 3.6    # conservative estimate for English + JSON


@dataclass
class ModelSpec:
    id: str
    provider: str
    model: str
    base_url: str | None
    key_env: str | None
    rpm: int | None = None
    rpd: int | None = None
    tpm: int | None = None
    tpd: int | None = None
    context: int = 32000
    tools: bool = True
    json_mode: bool = False
    params: dict = field(default_factory=dict)
    paid_in: float = 0.0
    paid_out: float = 0.0

    @property
    def api_key(self) -> str:
        if self.provider == "ollama":
            return "ollama"
        return os.getenv(self.key_env or "", "").strip()

    @property
    def available(self) -> bool:
        return bool(self.base_url) and bool(self.api_key)


class Pool:
    def __init__(self, path: Path):
        raw = yaml.safe_load(path.read_text())
        self.models: dict[str, ModelSpec] = {}
        for m in raw["models"]:
            prov = raw["providers"][m["provider"]]
            base = prov.get("base_url") or os.getenv(prov.get("base_url_env", ""), "").strip() or None
            lim = m.get("limits") or {}
            paid = m.get("paid_usd_per_m") or [0, 0]
            self.models[m["id"]] = ModelSpec(
                id=m["id"], provider=m["provider"], model=m["model"], base_url=base, key_env=prov.get("key_env"),
                rpm=lim.get("rpm"), rpd=lim.get("rpd"), tpm=lim.get("tpm"), tpd=lim.get("tpd"),
                context=m.get("context", 32000), tools=m.get("tools", True), json_mode=m.get("json_mode", False),
                params=m.get("params") or {}, paid_in=paid[0], paid_out=paid[1])
        self.roles: dict[str, list[str]] = raw["roles"]

    def role(self, name: str) -> list[ModelSpec]:
        return [self.models[i] for i in self.roles.get(name, self.roles["agent"]) if i in self.models]

    def get(self, model_id: str) -> ModelSpec:
        if model_id in self.models:
            return self.models[model_id]
        # allow the bare provider model name too (e.g. "openai/gpt-oss-120b")
        for m in self.models.values():
            if m.model == model_id:
                return m
        raise KeyError(f"unknown model {model_id}; add it to app/models.yaml")


@lru_cache(maxsize=1)
def pool() -> Pool:
    path = Path(os.getenv("MODELS_FILE", "")) if os.getenv("MODELS_FILE") else Path(__file__).with_name("models.yaml")
    return Pool(path)


def reload_pool() -> None:
    pool.cache_clear()


# ------------------------------------------------------------------ accounting

def _qurl() -> str | None:
    """Where quota counters and cooldowns live: normally the app database. Evals set QUOTA_DATABASE_URL to the
    real app database so counters survive the throwaway per-case databases and are shared with the live app."""
    return os.getenv("QUOTA_DATABASE_URL") or None

def _utc() -> datetime:
    # Real time, not the demo clock: provider quotas follow the wall clock.
    return datetime.now(timezone.utc)


def _windows(now: datetime) -> tuple[str, str]:
    return "m" + now.strftime("%Y%m%d%H%M"), "d" + now.strftime("%Y%m%d")


def estimate_tokens(messages: list[dict], tools: list[dict] | None, max_out: int = 400) -> int:
    import json
    chars = len(json.dumps(messages, default=str)) + (len(json.dumps(tools)) if tools else 0)
    return int(chars / CHARS_PER_TOKEN) + max_out


def usage(model_id: str, now: datetime | None = None) -> dict:
    m, d = _windows(now or _utc())
    rows = {r["win"]: r for r in db.query("SELECT win, requests, tokens FROM quota_usage WHERE model_id = %s AND win IN (%s, %s)",
                                         (model_id, m, d), _qurl())}
    zero = {"requests": 0, "tokens": 0}
    return {"minute": rows.get(m, zero), "day": rows.get(d, zero)}


def record(model_id: str, tokens: int) -> None:
    for win in _windows(_utc()):
        db.execute("INSERT INTO quota_usage (model_id, win, requests, tokens) VALUES (%s, %s, 1, %s) "
                   "ON CONFLICT (model_id, win) DO UPDATE SET requests = quota_usage.requests + 1, "
                   "tokens = quota_usage.tokens + excluded.tokens", (model_id, win, int(tokens)), _qurl())


def cooldown(model_id: str, seconds: float, reason: str) -> None:
    until = _utc() + timedelta(seconds=max(1.0, seconds))
    db.set_setting(f"cooldown:{model_id}", until.isoformat(), _qurl())
    db.log_event(None, "model_cooldown", {"model": model_id, "seconds": round(seconds), "reason": reason[:200]})


def cooling_until(model_id: str) -> datetime | None:
    v = db.get_setting(f"cooldown:{model_id}", "", _qurl())
    if not v:
        return None
    until = datetime.fromisoformat(v)
    return until if until > _utc() else None


def retry_after_seconds(headers, body: str) -> float:
    """How long the provider wants us to wait. Daily-quota errors mean 'until tomorrow'."""
    ra = headers.get("retry-after") if headers else None
    if ra:
        try:
            return float(ra)
        except ValueError:
            pass
    text = body.lower()
    if "per day" in text or "tpd" in text or "rpd" in text or "daily" in text:
        now = _utc()
        return (datetime(now.year, now.month, now.day, tzinfo=timezone.utc) + timedelta(days=1) - now).total_seconds()
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", text)
    if m:
        return int(m.group(1) or 0) * 60 + float(m.group(2))
    return 30.0


# ------------------------------------------------------------------ selection

class NoCapacity(Exception):
    def __init__(self, reasons: list[str], wait_s: float | None):
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.wait_s = wait_s


def check(spec: ModelSpec, est: int, now: datetime | None = None) -> tuple[bool, str, float | None]:
    """(fits, reason, seconds until it would fit if only a per-minute limit blocks it)."""
    now = now or _utc()
    if not spec.available:
        return False, f"{spec.id}: no key/base url", None
    cu = cooling_until(spec.id)
    if cu:
        return False, f"{spec.id}: cooldown {int((cu - now).total_seconds())}s", (cu - now).total_seconds()
    if est > spec.context * 0.8:
        return False, f"{spec.id}: context too small", None
    if spec.tpm and est > spec.tpm * HEADROOM:
        return False, f"{spec.id}: request ({est} tok) bigger than its per-minute budget", None
    u = usage(spec.id, now)
    if spec.rpd and u["day"]["requests"] + 1 > spec.rpd:
        return False, f"{spec.id}: daily requests used ({u['day']['requests']}/{spec.rpd})", None
    if spec.tpd and u["day"]["tokens"] + est > spec.tpd * HEADROOM:
        return False, f"{spec.id}: daily tokens used ({u['day']['tokens']}/{spec.tpd})", None
    wait = 60 - now.second + 1
    if spec.rpm and u["minute"]["requests"] + 1 > spec.rpm * HEADROOM:
        return False, f"{spec.id}: minute requests full", wait
    if spec.tpm and u["minute"]["tokens"] + est > spec.tpm * HEADROOM:
        return False, f"{spec.id}: minute tokens {u['minute']['tokens']}+{est}>{spec.tpm}", wait
    return True, f"{spec.id}: ok", None


def pick(candidates: list[ModelSpec], est: int, need_tools: bool, skip_id: str | None = None) -> tuple[ModelSpec, list[str]]:
    reasons: list[str] = []
    waits: list[float] = []
    for spec in candidates:
        if spec.id == skip_id:
            reasons.append(f"{spec.id}: chaos switch")
            continue
        if need_tools and not spec.tools:
            reasons.append(f"{spec.id}: no tool calling")
            continue
        ok, why, wait = check(spec, est)
        if ok:
            return spec, reasons
        reasons.append(why)
        if wait is not None:
            waits.append(wait)
    raise NoCapacity(reasons, min(waits) if waits else None)


def snapshot() -> list[dict]:
    """Per-model usage for the dashboard."""
    out = []
    for spec in pool().models.values():
        u = usage(spec.id)
        cu = cooling_until(spec.id)
        out.append({"id": spec.id, "available": spec.available, "rpd": spec.rpd, "tpd": spec.tpd,
                    "requests_today": u["day"]["requests"], "tokens_today": u["day"]["tokens"],
                    "requests_minute": u["minute"]["requests"], "tokens_minute": u["minute"]["tokens"],
                    "cooldown_until": cu.isoformat() if cu else None})
    return out


def daily_capacity(role: str = "agent") -> dict:
    """Remaining requests/tokens today across a role's available models (for the eval planner)."""
    req = tok = 0
    unlimited = []
    for spec in pool().role(role):
        if not spec.available:
            continue
        u = usage(spec.id)["day"]
        if spec.rpd is None and spec.tpd is None:
            unlimited.append(spec.id)
            continue
        if spec.rpd:
            req += max(spec.rpd - u["requests"], 0)
        if spec.tpd:
            tok += max(spec.tpd - u["tokens"], 0)
    return {"requests": req, "tokens": tok, "unlimited_models": unlimited}


def wait_for(seconds: float) -> None:
    time.sleep(max(0.0, seconds))
