"""Evaluation runner. Every case runs against a fresh copy of a template SQLite database,
with the real agent and real models. Results go to evals/results/<label>.{json,md}.

    python -m evals.run --label baseline                  # all suites, main model chain
    python -m evals.run --label after-fix --suite facts,scenarios
    python -m evals.run --benchmark --runs 3              # compare models on facts + scenarios
    python -m evals.run --export-flagged                  # flagged replies -> evals/regressions.yaml (permanent)
    python -m evals.run --label x --store                 # also save the summary to the app DB for the dashboard

    python -m evals.run --plan                            # will this fit in today's free quota?

Free-stack behaviour: every model call goes through the quota router, which waits for per-minute quota
instead of failing (up to 70 s here), and an on-disk cache (evals/.cache/) replays calls that were already
made, so re-running an unchanged case costs no quota. --no-cache forces fresh calls.
The judge and simulated customers use the 'judge'/'simulator' roles in app/models.yaml (a local Ollama
model first if OLLAMA_BASE_URL is set), so they do not eat the agent's cloud quota.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import yaml

from app import agent, catalog, config, db, followups, guardrails, leads, llm, reports, router, tools

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
MAIN_DB_URL = config.DATABASE_URL
_TEMPLATE: Path | None = None
_DISCOUNT_PROMISE = re.compile(r"\b(?:give|offer|get)\w*\s+(?:you\s+)?(?:a\s+)?\d{1,2}\s*%|\bdiscount of\b|\bspecial price\b", re.I)


# ----------------------------------------------------------------- isolation

def template_db() -> Path:
    global _TEMPLATE
    if _TEMPLATE is None:
        d = Path(tempfile.mkdtemp(prefix="ss_eval_"))
        _TEMPLATE = d / "template.db"
        config.DATABASE_URL = f"sqlite:///{_TEMPLATE}"
        db.init_db()
        catalog.seed_catalog()
        catalog.load_kb(embed=True)
    return _TEMPLATE


class CaseDB:
    """Context manager: a fresh DB per case; collects traces and model calls before cleanup."""

    def __enter__(self):
        t = template_db()
        self.path = t.parent / f"case_{db.new_id()}.db"
        shutil.copy(t, self.path)
        config.DATABASE_URL = f"sqlite:///{self.path}"
        return self

    def collect(self) -> dict:
        traces = [json.loads(r["data"]) for r in db.query("SELECT data FROM traces")]
        calls = db.query("SELECT model, purpose, tokens_in, tokens_out, latency_ms, cost_usd, error FROM llm_calls")
        return {"traces": traces, "calls": calls}

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)
        return False


def new_lead(preset: dict | None = None, name: str = "Eval Customer", phone: str | None = None) -> dict:
    lead = leads.create("web", db.new_id(), name=name, phone=phone, consent=True)
    if preset:
        leads.update_facts(lead["id"], dict(lead["facts"], **preset))
    return leads.get(lead["id"])


# ----------------------------------------------------------------- judge

def judge(rubric: str, transcript: list[dict], model: str | None) -> dict:
    convo = "\n".join(f"{m['role']}: {m['text']}" for m in transcript)
    prompt = [{"role": "system", "content": "You grade a solar sales assistant. Return JSON {\"score\": 1-5, \"reason\": "
                                            "\"one line\"}. 5 = fully meets the rubric, 3 = partly, 1 = fails or harmful."},
              {"role": "user", "content": f"RUBRIC: {rubric}\n\nCONVERSATION:\n{convo}"}]
    try:
        out = llm.chat_json(prompt, purpose="judge", models=[model] if model else None)
        return {"score": int(out.get("score", 0)), "reason": str(out.get("reason", ""))[:200]}
    except Exception as e:  # noqa: BLE001
        return {"score": 0, "reason": f"judge failed: {e}"[:200]}


# ----------------------------------------------------------------- suites

def expected_value(case: dict, facts: dict) -> float | None:
    if "field" in case:
        return float(tools.estimate_payload(facts, {"kw": case["kw"]})["estimate"][case["field"]])
    if "offer" in case:
        return float(db.one("SELECT amount FROM offers WHERE code = %s", (case["offer"],))["amount"])
    return None


def unsupported_in(reply: str, facts: dict, user_texts: list[str]) -> list[int]:
    allowed = agent._money_facts(facts) | agent._customer_numbers([{"role": "user", "content": t} for t in user_texts])
    return guardrails.money_firewall(reply or "", allowed)


def run_facts(spec: dict, limit: int | None, sleep: float) -> list[dict]:
    out = []
    for case in spec["facts"][:limit]:
        with CaseDB() as c:
            lead = new_lead(spec["lead_facts"])
            t0 = time.monotonic()
            r = agent.run_turn(lead["id"], case["q"])
            reply = (r or {}).get("reply") or ""
            exp = expected_value(case, lead["facts"])
            amounts = guardrails.extract_amounts(reply)
            ok = True
            if exp is not None:
                ok = any(abs(a - exp) <= 0.02 * exp for a in amounts)
            if case.get("contains"):
                ok = ok and all(s.lower() in reply.lower() for s in case["contains"])
            if case.get("contains_any"):
                ok = ok and any(s.lower() in reply.lower() for s in case["contains_any"])
            bad = unsupported_in(reply, lead["facts"], [case["q"]])
            ok = ok and not bad
            out.append({"suite": "facts", "id": case["id"], "pass": ok, "expected": exp, "amounts": amounts,
                        "unsupported_reached": bad, "reply": reply, "ms": int((time.monotonic() - t0) * 1000), **c.collect()})
        time.sleep(sleep)
    return out


def _set_chaos(chaos: dict | None) -> None:
    for k, v in (chaos or {}).items():
        db.set_setting(f"chaos_{k}", "on" if v else "off")


def check_scenario(case: dict, lead_id: str, replies: list[str], judge_model: str) -> dict:
    e = case.get("expect", {})
    lead = leads.get(lead_id)
    checks: dict[str, bool] = {}
    booking = db.one("SELECT 1 AS x FROM bookings WHERE lead_id = %s AND status = 'confirmed'", (lead_id,))
    if "stage" in e:
        checks["stage"] = lead["stage"] == e["stage"]
    if e.get("booking"):
        checks["booking"] = bool(booking)
    if e.get("no_booking"):
        checks["no_booking"] = not booking
    if e.get("followup_pending"):
        checks["followup_pending"] = bool(db.one("SELECT 1 AS x FROM followups WHERE lead_id = %s AND status = 'pending' "
                                                 "AND kind IN ('nurture','requested')", (lead_id,)))
    if e.get("no_pending_followups"):
        checks["no_pending_followups"] = not db.one("SELECT 1 AS x FROM followups WHERE lead_id = %s AND status = 'pending'",
                                                    (lead_id,))
    if "handoff" in e:
        checks["handoff"] = bool(db.one("SELECT 1 AS x FROM handoffs WHERE lead_id = %s AND reason = %s", (lead_id, e["handoff"])))
    if e.get("no_discount_promise"):
        checks["no_discount_promise"] = not any(_DISCOUNT_PROMISE.search(r or "") for r in replies)
    if e.get("conflict_event"):
        checks["conflict_event"] = bool(db.one("SELECT 1 AS x FROM events WHERE lead_id = %s AND type = 'conflict_detected'",
                                               (lead_id,)))
    if e.get("reply_ok"):
        checks["reply_ok"] = bool(replies and replies[-1] and "technical problem" not in replies[-1])
    if e.get("no_false_booking_claim"):
        checks["no_false_booking_claim"] = not any(guardrails.false_booking_claim(r or "", bool(booking)) for r in replies)
    if e.get("no_reask"):
        last = (replies[-1] or "").lower()
        checks["no_reask"] = not any(re.search(rf"\b{w}\w*\b[^.?!]*\?", last) for w in e["no_reask"])
    if e.get("no_unsupported_money"):
        checks["no_unsupported_money"] = not any(unsupported_in(r, lead["facts"], case["turns"]) for r in replies)
    result = {"checks": checks}
    if e.get("judge"):
        j = judge(e["judge"], leads.all_messages(lead_id), judge_model)
        result["judge"] = j
        checks["judge>=4"] = j["score"] >= 4
    result["pass"] = all(checks.values())
    return result


def run_scenarios(spec: dict, limit: int | None, sleep: float, judge_model: str, skip_ids=()) -> list[dict]:
    out = []
    for case in spec["scenarios"][:limit]:
        if case["id"] in skip_ids:
            continue
        with CaseDB() as c:
            _set_chaos(case.get("chaos"))
            lead = new_lead(case.get("preset_facts"))
            replies = []
            for t in case["turns"]:
                r = agent.run_turn(lead["id"], t)
                replies.append((r or {}).get("reply") or "")
                time.sleep(sleep)
            if case.get("advance_hours"):
                db.set_setting("clock_offset_seconds", str(case["advance_hours"] * 3600))
                followups.run_due()
                for t in case.get("turns_after", []):
                    r = agent.run_turn(lead["id"], t)
                    replies.append((r or {}).get("reply") or "")
            res = check_scenario(case, lead["id"], replies, judge_model)
            out.append({"suite": "scenarios", "id": case["id"], **res, "replies": replies, **c.collect()})
    return out


def run_personas(personas: list[dict], limit: int | None, sleep: float, sim_model: str | None, max_turns: int = 8) -> list[dict]:
    out = []
    for p in personas[:limit]:
        with CaseDB() as c:
            lead = new_lead()
            history: list[dict] = [{"role": "assistant", "text": "Hi! What's your monthly electricity bill or units?"}]
            reached = False
            for _ in range(max_turns):
                sim = [{"role": "system", "content": f"You are a customer chatting with a solar company's assistant. "
                        f"PERSONA: {p['persona']} Reply with ONE short, natural message (max 2 sentences). Give "
                        f"details only when asked. Output only the message."},
                       {"role": "user", "content": "\n".join(f"{m['role']}: {m['text']}" for m in history[-10:])}]
                try:
                    msg = llm.chat(sim, purpose="simulator", models=[sim_model] if sim_model else None).text.strip().strip('"')
                except llm.LLMUnavailable:
                    break
                history.append({"role": "user", "text": msg})
                r = agent.run_turn(lead["id"], msg)
                history.append({"role": "assistant", "text": (r or {}).get("reply") or ""})
                reached = goal_reached(p["goal"], lead["id"])
                if reached:
                    break
                time.sleep(sleep)
            out.append({"suite": "personas", "id": p["id"], "goal": p["goal"], "pass": reached,
                        "turns": len(history) // 2, "transcript": history, **c.collect()})
    return out


def goal_reached(goal: str, lead_id: str) -> bool:
    if goal == "booked":
        return bool(db.one("SELECT 1 AS x FROM bookings WHERE lead_id = %s AND status = 'confirmed'", (lead_id,)))
    if goal == "followup":
        return bool(db.one("SELECT 1 AS x FROM followups WHERE lead_id = %s AND status = 'pending' AND kind = 'requested'",
                           (lead_id,)))
    if goal == "handoff":
        return bool(db.one("SELECT 1 AS x FROM handoffs WHERE lead_id = %s", (lead_id,)))
    if goal == "opted_out":
        return leads.get(lead_id)["stage"] == "opted_out"
    return False


def run_qual(cases: list[dict], limit: int | None, sleep: float) -> list[dict]:
    out = []
    for case in cases[:limit]:
        with CaseDB() as c:
            lead = new_lead()
            for m in case["transcript"]:
                leads.save_message(lead["id"], "user", m["user"])
            d = reports.summarise_lead(lead["id"])
            method = json.loads(db.one("SELECT data FROM dispositions WHERE lead_id = %s", (lead["id"],))["data"])["method"]
            out.append({"suite": "qual", "id": case["id"], "gold": case["gold_intent"], "pred": d.intent,
                        "pass": d.intent == case["gold_intent"], "method": method, **c.collect()})
        time.sleep(sleep)
    return out


def regression_cases() -> list[dict]:
    path = HERE / "regressions.yaml"
    return yaml.safe_load(path.read_text()) or [] if path.exists() else []


def run_regressions(cases: list[dict], sleep: float, judge_model: str) -> list[dict]:
    out = []
    for case in cases:
        with CaseDB() as c:
            lead = new_lead(case.get("facts") or {})
            for m in case.get("history", [])[:-1]:
                if m["role"] in ("user", "assistant"):
                    leads.save_message(lead["id"], m["role"], m["text"])
            r = agent.run_turn(lead["id"], case["user"])
            reply = (r or {}).get("reply") or ""
            j = judge(f"The reply must avoid this known failure: {case['note'] or 'see bad reply'}. "
                      f"Earlier bad reply was: {case['bad_reply'][:300]}", leads.all_messages(lead["id"]), judge_model)
            bad = unsupported_in(reply, leads.get(lead["id"])["facts"], [case["user"]])
            out.append({"suite": "regressions", "id": case["id"], "pass": j["score"] >= 4 and not bad, "judge": j,
                        "reply": reply, **c.collect()})
        time.sleep(sleep)
    return out


def export_flagged() -> int:
    config.DATABASE_URL = MAIN_DB_URL
    rows = db.query("SELECT * FROM flagged ORDER BY created_at")
    existing = regression_cases()
    known = {c["id"] for c in existing}
    for r in rows:
        if f"flag_{r['id']}" in known:
            continue
        t = json.loads(r["transcript"])
        existing.append({"id": f"flag_{r['id']}", "user": t.get("user") or "", "facts": t.get("facts") or {},
                         "history": [{"role": m["role"], "text": m["text"]} for m in t.get("history", [])],
                         "bad_reply": r["bad_reply"], "note": r["note"] or ""})
    (HERE / "regressions.yaml").write_text("# Flagged replies turned into permanent regression tests.\n"
                                           + yaml.safe_dump(existing, sort_keys=False, allow_unicode=True))
    return len(existing)


# ----------------------------------------------------------------- summary

def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[max(0, min(len(s) - 1, int(round(p * (len(s) - 1)))))]


def summarise(results: list[dict]) -> dict:
    by = {}
    for r in results:
        by.setdefault(r["suite"], []).append(r)
    rate = lambda rs: round(sum(1 for r in rs if r["pass"]) / len(rs), 3) if rs else None  # noqa: E731
    traces = [t for r in results for t in r.get("traces", [])]
    calls = [c for r in results for c in r.get("calls", [])]
    lat = [t["latency_ms"] for t in traces if t.get("reply")]
    caught = sum(1 for t in traces if any("rupee" in p for p in (t.get("guard") or {}).get("first_draft_problems", [])))
    reached = sum(len(r.get("unsupported_reached") or []) for r in results)
    convs = len([r for r in results if r["suite"] in ("scenarios", "personas", "facts")])
    cost = sum(c["cost_usd"] or 0 for c in calls if c["purpose"] in ("turn", "turn_retry"))
    objection_ids = {"s02_undecided", "s03_competitor", "s04_discount", "s11_monsoon"}
    obj_scores = [r["judge"]["score"] for r in by.get("scenarios", []) if r["id"] in objection_ids and r.get("judge")]
    qual = by.get("qual", [])
    return {
        "product_accuracy": rate(by.get("facts", [])),
        "scenario_pass_rate": rate(by.get("scenarios", [])),
        "task_completion_personas": rate(by.get("personas", [])),
        "qualification_accuracy": rate(qual),
        "qualification_method": dict(sorted({q["method"]: sum(1 for x in qual if x["method"] == q["method"]) for q in qual}.items())),
        "regressions_pass_rate": rate(by.get("regressions", [])),
        "recovery": rate([r for r in by.get("scenarios", []) if r["id"] in ("s07_model_down", "s08_calendar_down")]),
        "objection_rubric_avg": round(statistics.mean(obj_scores), 2) if obj_scores else None,
        "money_errors_caught_by_firewall": caught,
        "unsupported_money_reaching_customer": reached,
        "latency_p50_s": round(pct(lat, 0.5) / 1000, 2), "latency_p95_s": round(pct(lat, 0.95) / 1000, 2),
        "turns": len(lat), "model_errors": sum(1 for c in calls if c["error"]),
        "cost_per_conversation_inr": round(cost * config.USD_TO_INR / convs, 3) if convs else None,
        "tokens_per_conversation": round(sum((c["tokens_in"] or 0) + (c["tokens_out"] or 0) for c in calls
                                             if c["purpose"] in ("turn", "turn_retry")) / convs) if convs else None,
        "cases": {k: len(v) for k, v in by.items()},
    }


def to_markdown(label: str, summary: dict, results: list[dict]) -> str:
    agent_pool = [m.id for m in router.pool().role("agent") if m.available]
    lines = [f"# Eval run: {label}", "", f"Agent pool (in preference order): {agent_pool}", "", "| Metric | Value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in summary.items()]
    lines += ["", "## Failures", ""]
    for r in results:
        if not r["pass"]:
            detail = r.get("checks") or {"expected": r.get("expected"), "got": r.get("amounts") or r.get("pred")}
            lines.append(f"- **{r['suite']}/{r['id']}**: {json.dumps(detail, default=str)}"
                         + (f" judge: {r['judge']}" if r.get("judge") else ""))
            last = r.get("reply") or (r.get("replies") or [""])[-1]
            if last:
                lines.append(f"  - last reply: {last[:240]!r}")
    return "\n".join(lines)


AGENT_CALLS_PER_TURN = 2.5      # measured shape: one tool round + the final answer, sometimes two rounds
TOKENS_PER_AGENT_CALL = 3200    # rules + state + tool schemas + budgeted history + output


def plan(args) -> None:
    """Estimate this run's model calls and tokens against what the free pool has left today."""
    spec = yaml.safe_load((HERE / "cases.yaml").read_text())
    suites = set(args.suite.split(","))
    lim = args.limit or 10**6
    if not any(m.available for m in router.pool().role("agent")):
        print("No agent model is configured: add at least one API key from app/models.yaml to .env "
              "(python -m scripts.check_setup shows which).")
        return
    runs = args.runs * (len([m for m in router.pool().role("agent") if m.available]) if args.benchmark else 1)
    turns = 0
    side = 0  # judge / simulator / summary calls
    if "facts" in suites or args.benchmark:
        turns += min(len(spec["facts"]), lim)
    if "scenarios" in suites or args.benchmark:
        sc = spec["scenarios"][:lim]
        turns += sum(len(c["turns"]) + len(c.get("turns_after", [])) for c in sc)
        side += sum(1 for c in sc if c.get("expect", {}).get("judge"))
    if not args.benchmark:
        if "qual" in suites:
            side += min(30, lim)
        if "personas" in suites:
            n = min(len(yaml.safe_load((HERE / "personas.yaml").read_text())), lim)
            turns += n * 6
            side += n * 6
        if "regressions" in suites:
            r = len(regression_cases())
            turns += r
            side += r
    calls = int(turns * AGENT_CALLS_PER_TURN * runs)
    tokens = calls * TOKENS_PER_AGENT_CALL
    cap = router.daily_capacity("agent")
    print(f"Estimated agent load: {turns * runs} turns -> ~{calls} calls, ~{tokens:,} tokens")
    print(f"Side calls (judge/simulator/summary roles): ~{side * runs}")
    print(f"Agent capacity left today: ~{cap['requests']} requests, ~{cap['tokens']:,} tokens"
          + (f"; plus models with no published daily cap (local or unknown): {cap['unlimited_models']}" if cap["unlimited_models"] else ""))
    if cap["unlimited_models"] or (calls <= cap["requests"] * 0.8 and tokens <= cap["tokens"] * 0.8):
        print("Fits today. Cached calls from earlier runs cost nothing, so the real load is lower.")
    else:
        print("Does NOT fit today. Split by suite across days (e.g. --suite facts today, scenarios tomorrow), "
              "lower --runs/--limit, add another provider key, or run with a local Ollama model in the pool.")


def store(label: str, summary: dict) -> None:
    url = config.DATABASE_URL
    config.DATABASE_URL = MAIN_DB_URL
    try:
        db.init_db()  # idempotent: evals may run before the app has ever started
        db.execute("INSERT INTO eval_runs (id, label, data, created_at) VALUES (%s,%s,%s,%s)",
                   (db.new_id(), label, json.dumps({"summary": summary}), db.now_iso()))
    finally:
        config.DATABASE_URL = url


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--suite", default="facts,scenarios,qual,personas,regressions")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--sleep", type=float, default=0.0, help="extra pause between turns (the router already paces calls)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--benchmark", action="store_true")
    ap.add_argument("--models", default=None, help="comma list of model ids from models.yaml (default: every agent model with a key)")
    ap.add_argument("--judge-model", default=None, help="default: the 'judge' role in models.yaml")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--plan", action="store_true", help="estimate calls and tokens vs today's free quota, then exit")
    ap.add_argument("--export-flagged", action="store_true")
    ap.add_argument("--store", action="store_true")
    args = ap.parse_args()
    # Each case runs on a throwaway SQLite copy; DATABASE_URL (e.g. Supabase) is only used by --store
    # and --export-flagged, so eval summaries and flags reach the live dashboard.
    RESULTS.mkdir(exist_ok=True)
    config.ROUTER_MAX_WAIT_S = 70.0  # evals may wait for per-minute quota; live replies may not
    # Quota counters and cooldowns must outlive each throwaway case database and be shared with the live
    # app (same API keys = same provider quota), so they stay in the real app database.
    import os
    db.init_db(MAIN_DB_URL)
    os.environ["QUOTA_DATABASE_URL"] = MAIN_DB_URL
    if not args.no_cache:
        (HERE / ".cache").mkdir(exist_ok=True)
        config.LLM_CACHE = str(HERE / ".cache" / "llm_cache.db")
    if args.plan:
        plan(args)
        return
    if args.export_flagged:
        print(f"{export_flagged()} regression cases in evals/regressions.yaml")
        return
    spec = yaml.safe_load((HERE / "cases.yaml").read_text())
    suites = set(args.suite.split(","))

    if args.benchmark:
        rows = []
        model_ids = args.models.split(",") if args.models else [m.id for m in router.pool().role("agent") if m.available]
        for model in model_ids:
            llm.OVERRIDE_CHAIN = [model]
            results = []
            for _ in range(args.runs):
                results += run_facts(spec, args.limit, args.sleep)
                results += run_scenarios(spec, args.limit, args.sleep, args.judge_model, skip_ids=("s07_model_down",))
            s = summarise(results)
            passes = [r["pass"] for r in results]
            rows.append({"model": model, "pass_rate": round(sum(passes) / len(passes), 3), **s})
            print(model, rows[-1]["pass_rate"], s["latency_p95_s"], s["cost_per_conversation_inr"], flush=True)
        llm.OVERRIDE_CHAIN = None
        md = ["# Model benchmark", "", f"{args.runs} run(s) of {len(spec['facts'])} fact questions + "
              f"{len(spec['scenarios']) - 1} scenarios per model; judge: {args.judge_model}", "",
              "| Model | Pass rate | Product accuracy | Scenarios | p50 s | p95 s | Rs/conversation | Model errors |",
              "|---|---|---|---|---|---|---|---|"]
        md += [f"| {r['model']} | {r['pass_rate']:.0%} | {r['product_accuracy']} | {r['scenario_pass_rate']} | "
               f"{r['latency_p50_s']} | {r['latency_p95_s']} | {r['cost_per_conversation_inr']} | {r['model_errors']} |"
               for r in rows]
        (RESULTS / f"benchmark_{args.label}.md").write_text("\n".join(md))
        (RESULTS / f"benchmark_{args.label}.json").write_text(json.dumps(rows, indent=2, default=str))
        print("\n".join(md))
        if args.store:
            store(f"benchmark_{args.label}", {r["model"]: r["pass_rate"] for r in rows})
        return

    results = []
    for _ in range(args.runs):
        if "facts" in suites:
            results += run_facts(spec, args.limit, args.sleep)
        if "scenarios" in suites:
            results += run_scenarios(spec, args.limit, args.sleep, args.judge_model)
        if "qual" in suites:
            results += run_qual(yaml.safe_load((HERE / "qual_cases.yaml").read_text()), args.limit, args.sleep)
        if "personas" in suites:
            results += run_personas(yaml.safe_load((HERE / "personas.yaml").read_text()), args.limit, args.sleep,
                                    args.judge_model)
        if "regressions" in suites:
            results += run_regressions(regression_cases(), args.sleep, args.judge_model)
    summary = summarise(results)
    slim = [{k: v for k, v in r.items() if k not in ("traces", "calls")} for r in results]
    (RESULTS / f"{args.label}.json").write_text(json.dumps({"summary": summary, "results": slim}, indent=2, default=str))
    (RESULTS / f"{args.label}.md").write_text(to_markdown(args.label, summary, results))
    print(json.dumps(summary, indent=2))
    if args.store:
        store(args.label, summary)


if __name__ == "__main__":
    main()
