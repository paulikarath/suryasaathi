"""Reporting: lead dispositions, metrics (SQL/Python, never the model), insights and the daily report.

The model only (a) turns a transcript into a validated disposition and (b) writes the narrative for
numbers that code already computed. If the model is down, rule-based versions of both are used.
"""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from datetime import timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError

from app import channels, config, db, leads

IST = ZoneInfo("Asia/Kolkata")
FUNNEL = ["new", "qualifying", "qualified", "estimate_shared", "survey_booked"]
OBJECTIONS = ["price", "payback", "competitor", "monsoon", "subsidy_process", "trust_service", "roof_space",
              "financing", "decision_maker", "discount", "other"]


class Disposition(BaseModel):
    summary: str = Field(max_length=600)
    disposition: Literal["booked_survey", "interested_undecided", "comparing", "price_objection", "not_eligible",
                         "not_interested", "opted_out", "needs_human", "in_progress"]
    intent: Literal["high", "medium", "low"]
    objections: list[Literal[tuple(OBJECTIONS)]] = []  # type: ignore[valid-type]
    product_interest_kw: Optional[float] = None
    lost_reason: Optional[str] = None
    next_action: str = Field(max_length=300)


_OBJ_WORDS = {
    "price": r"expensive|costly|too much|price|mehenga|afford",
    "payback": r"payback|recover|return on|roi|how long",
    "competitor": r"local (?:vendor|installer)|cheaper quote|other company|competitor|quot\w* less",
    "monsoon": r"monsoon|cloud|rain",
    "subsidy_process": r"subsidy.{0,20}(?:hassle|process|paperwork|delay|when)|paperwork|portal",
    "trust_service": r"service|after.?sales|trust|warranty",
    "roof_space": r"roof.{0,15}(?:small|space|shade)|shadow",
    "financing": r"loan|emi|finance",
    "decision_maker": r"ask my|discuss with|wife|husband|son|daughter|family|father",
    "discount": r"discount|% off|price match",
}


def heuristic_disposition(lead: dict) -> Disposition:
    msgs = leads.all_messages(lead["id"])
    user_text = " ".join(m["text"] for m in msgs if m["role"] == "user").lower()
    objs = [k for k, pat in _OBJ_WORDS.items() if re.search(pat, user_text)]
    stage = lead["stage"]
    open_handoff = db.one("SELECT reason FROM handoffs WHERE lead_id = %s AND status = 'open'", (lead["id"],))
    disp, intent, lost, nxt = "in_progress", "medium", None, "continue qualification"
    if stage == "survey_booked":
        disp, intent, nxt = "booked_survey", "high", "send survey reminder; engineer visit"
    elif stage == "opted_out":
        disp, intent, lost, nxt = "opted_out", "low", "asked not to be contacted", "none (opted out)"
    elif stage == "lost":
        disp, intent, lost, nxt = "not_interested", "low", "no response to follow-ups", "none unless they return"
    elif open_handoff:
        disp, nxt = "needs_human", f"advisor to handle {open_handoff['reason']}"
    elif "competitor" in objs:
        disp, nxt = "comparing", "send side-by-side comparison; offer survey"
    elif "price" in objs or "discount" in objs:
        disp, nxt = "price_objection", "explain net cost after subsidy and loan option"
    elif stage == "estimate_shared":
        disp, nxt = "interested_undecided", "follow up on the undecided point; offer survey"
    if lead["facts"].get("roof_owner") is False:
        disp, intent, lost = "not_eligible", "low", "does not own roof"
    kw = lead["facts"].get("last_estimate_kw")
    summary = (f"{lead.get('name') or 'Lead'} via {lead['channel']}; stage {stage}; "
               f"facts: {', '.join(f'{k}={v}' for k, v in lead['facts'].items() if k not in ('phone',))[:400]}")
    return Disposition(summary=summary[:600], disposition=disp, intent=intent, objections=objs,
                       product_interest_kw=kw, lost_reason=lost, next_action=nxt)


def summarise_lead(lead_id: str) -> Disposition:
    from app import llm
    lead = leads.get(lead_id)
    transcript = "\n".join(f"{m['role']}: {m['text']}" for m in leads.all_messages(lead_id))[-6000:]
    prompt = [
        {"role": "system", "content": (
            "Return ONLY a JSON object for a solar sales lead with keys: summary (<=3 sentences), disposition (one of "
            "booked_survey, interested_undecided, comparing, price_objection, not_eligible, not_interested, opted_out, "
            f"needs_human, in_progress), intent (high|medium|low), objections (list from {OBJECTIONS}), "
            "product_interest_kw (number or null), lost_reason (string or null), next_action (one line). "
            "Base it only on the transcript and stage.")},
        {"role": "user", "content": f"STAGE: {lead['stage']}\nFACTS: {json.dumps(lead['facts'])}\nTRANSCRIPT:\n{transcript}"},
    ]
    how = "model"
    try:
        d = Disposition(**llm.chat_json(prompt, purpose="summary", lead_id=lead_id))
        # Code-known facts override the model where they disagree.
        if lead["stage"] == "survey_booked":
            d.disposition = "booked_survey"
        if lead["stage"] == "opted_out":
            d.disposition = "opted_out"
    except (llm.LLMUnavailable, ValidationError, ValueError, KeyError, TypeError):
        d, how = heuristic_disposition(lead), "heuristic"
    save_disposition(lead_id, d, how)
    return d


def save_disposition(lead_id: str, d: Disposition, how: str = "model") -> None:
    data = json.dumps(dict(d.model_dump(), method=how))
    ts = db.now_iso()
    db.execute("INSERT INTO dispositions (lead_id, data, created_at) VALUES (%s,%s,%s) "
               "ON CONFLICT (lead_id) DO UPDATE SET data = excluded.data, created_at = excluded.created_at",
               (lead_id, data, ts))
    db.execute("UPDATE leads SET summary = %s, summary_at = %s WHERE id = %s", (d.summary, ts, lead_id))


def summarise_quiet_leads(limit: int = 10) -> int:
    cutoff = db.iso(db.now() - timedelta(minutes=config.QUIET_MINUTES_BEFORE_SUMMARY))
    rows = db.query("SELECT id FROM leads WHERE last_inbound_at IS NOT NULL AND last_inbound_at < %s AND "
                    "(summary_at IS NULL OR summary_at < last_inbound_at) LIMIT %s", (cutoff, limit))
    for r in rows:
        summarise_lead(r["id"])
    return len(rows)


# ------------------------------------------------------------------ metrics

def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = max(0, min(len(sorted_vals) - 1, int(round(p * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def _first_agent_model() -> str:
    from app import router
    avail = [m for m in router.pool().role("agent") if m.available]
    return avail[0].id if avail else ""


def metrics(include_synthetic: bool = True, since: str | None = None) -> dict:
    syn = "" if include_synthetic else " AND l.synthetic = 0"
    since = since or "0000"
    lead_rows = db.query(f"SELECT l.id, l.stage, l.score, l.synthetic FROM leads l WHERE l.created_at >= %s{syn}", (since,))
    ids = {r["id"] for r in lead_rows}
    reached = Counter()
    for e in db.query("SELECT lead_id, data FROM events WHERE type = 'stage_changed'"):
        if e["lead_id"] in ids:
            reached[(e["lead_id"], json.loads(e["data"])["to"])] = 1
    funnel = {s: sum(1 for (lid, st) in reached if st == s) for s in FUNNEL}
    funnel["new"] = len(ids)
    stages = Counter(r["stage"] for r in lead_rows)
    disp_rows = [dict(json.loads(d["data"]), lead_id=d["lead_id"]) for d in db.query("SELECT lead_id, data FROM dispositions")
                 if d["lead_id"] in ids]
    objections = Counter(o for d in disp_rows for o in d.get("objections", []))
    dispositions = Counter(d["disposition"] for d in disp_rows)
    lost = Counter((d.get("lost_reason") or "unknown") for d in disp_rows
                   if d["disposition"] in ("not_interested", "opted_out", "not_eligible"))
    demand = Counter()
    for e in db.query("SELECT lead_id, data FROM events WHERE type = 'estimate_shared'"):
        if e["lead_id"] in ids:
            demand[f"{json.loads(e['data'])['kw']:g} kW"] += 1
    calls = db.query("SELECT model, purpose, tokens_in, tokens_out, latency_ms, cost_usd, cached, error FROM llm_calls WHERE created_at >= %s",
                     (since,))
    ok = [c for c in calls if not c["error"]]
    turn_ok = [c for c in ok if c["purpose"] in ("turn", "turn_retry")]
    traces = db.query("SELECT data FROM traces WHERE created_at >= %s", (since,))
    turn_lat = sorted(json.loads(t["data"]).get("latency_ms", 0) for t in traces if json.loads(t["data"]).get("reply"))
    by_model = Counter(c["model"] for c in ok)
    total_cost = sum(c["cost_usd"] or 0 for c in calls)
    talked = {r["lead_id"] for r in db.query("SELECT DISTINCT lead_id FROM messages WHERE role = 'user' AND created_at >= %s", (since,))}
    conversations = len(talked & ids)
    booked = funnel.get("survey_booked", 0)
    handoffs = db.query("SELECT h.id, h.lead_id, h.reason, h.summary, h.status, h.created_at, l.name, l.bot_muted "
                        "FROM handoffs h JOIN leads l ON l.id = h.lead_id WHERE h.status != 'closed' ORDER BY h.created_at DESC")
    fu = Counter(r["status"] for r in db.query("SELECT status FROM followups"))
    guard = Counter(e["type"] for e in db.query("SELECT type FROM events WHERE type IN "
                                                "('guard_violation','firewall_blocked','llm_outage_fallback','conflict_detected')"))
    return {
        "leads": len(ids), "synthetic_leads": sum(r["synthetic"] for r in lead_rows),
        "funnel": funnel, "stages": dict(stages), "dispositions": dict(dispositions),
        "conversion_rate": round(booked / len(ids), 3) if ids else 0.0,
        "objections": dict(objections.most_common()), "lost_reasons": dict(lost.most_common()),
        "demand_by_kw": dict(demand.most_common()),
        "llm": {"calls": len(calls), "errors": len(calls) - len(ok), "by_model": dict(by_model),
                "fallback_share": round(1 - sum(1 for c in turn_ok if c["model"] == _first_agent_model()) / len(turn_ok), 3) if turn_ok else 0,
                "cached_calls": sum(1 for c in calls if c.get("cached")),
                "tokens_in": sum(c["tokens_in"] or 0 for c in ok), "tokens_out": sum(c["tokens_out"] or 0 for c in ok),
                "cost_usd": round(total_cost, 4), "cost_inr": round(total_cost * config.USD_TO_INR, 2),
                "actual_spend_inr": 0,
                "cost_per_conversation_inr": round(total_cost * config.USD_TO_INR / conversations, 2) if conversations else 0,
                "cost_per_booking_inr": round(total_cost * config.USD_TO_INR / booked, 2) if booked else None,
                "turn_latency_p50_ms": _pct(turn_lat, 0.5), "turn_latency_p95_ms": _pct(turn_lat, 0.95),
                "turns": len(turn_lat), "conversations": conversations},
        "handoff_queue": handoffs, "followups": dict(fu), "guard_events": dict(guard),
    }


# ------------------------------------------------------------------ insights

def insights(m: dict) -> dict:
    """Rule-based pattern detection on computed numbers. Every finding cites lead ids where relevant."""
    problems, actions = [], []
    f = m["funnel"]
    if f.get("estimate_shared"):
        rate = f.get("survey_booked", 0) / f["estimate_shared"]
        if rate < 0.4:
            problems.append(f"Only {rate:.0%} of leads who saw an estimate booked a survey "
                            f"({f.get('survey_booked', 0)}/{f['estimate_shared']}).")
            top = next(iter(m["objections"]), None)
            if top:
                actions.append(f"Most common objection is '{top}' ({m['objections'][top]} leads): prepare a one-line "
                               f"answer and an approved offer for it.")
    if f.get("qualifying") and f.get("estimate_shared", 0) < 0.6 * f["qualifying"]:
        problems.append(f"{f['qualifying'] - f.get('estimate_shared', 0)} leads started qualification but never got "
                        f"an estimate: the agent may be asking too many questions before giving value.")
        actions.append("Give a rough estimate as soon as bill/units are known; collect roof details afterwards.")
    if m["llm"]["turn_latency_p95_ms"] > 10_000:
        problems.append(f"p95 reply latency is {m['llm']['turn_latency_p95_ms'] / 1000:.1f}s (target < 10s).")
        actions.append("Lower reasoning effort or shrink the context window.")
    if m["llm"]["fallback_share"] > 0.6:
        problems.append(f"{m['llm']['fallback_share']:.0%} of agent calls were served by a model other than the first "
                        "choice: free quota is under pressure (spreading load is normal, this much is not).")
        actions.append("Check the quota card; add a key for another provider in models.yaml or shorten the context.")
    open_h = [h for h in m["handoff_queue"] if h["status"] == "open"]
    if open_h:
        problems.append(f"{len(open_h)} handoffs waiting for a human: " + ", ".join(h["lead_id"] for h in open_h[:5]))
        actions.append("Clear the handoff queue before 11 am; discount requests go to the sales lead.")
    if m["guard_events"].get("firewall_blocked"):
        problems.append(f"Money firewall replaced {m['guard_events']['firewall_blocked']} replies with a safe template: "
                        "check the traces and add them as eval cases.")
    hot = db.query("SELECT l.id, l.name, l.score, l.stage FROM leads l WHERE l.stage IN ('qualified','estimate_shared') "
                   "AND l.opted_out_at IS NULL ORDER BY l.score DESC LIMIT 5")
    while len(actions) < 3:
        actions.append("Call the top leads below today; they are qualified but not yet booked."
                       if hot and not any("Call the top" in a for a in actions)
                       else "Review two random conversations from yesterday for tone and accuracy.")
    return {"problems": problems, "actions": actions[:3], "leads_to_call": hot}


def build_report(report_date: str) -> tuple[str, dict]:
    day_start = db.iso(db.now() - timedelta(days=1))
    m_all = metrics()
    m_day = metrics(since=day_start)
    ins = insights(m_all)
    prev = db.one("SELECT data FROM reports WHERE report_date < %s ORDER BY report_date DESC LIMIT 1", (report_date,))
    changed = []
    if prev:
        p = json.loads(prev["data"])["all"]
        for key in ("leads",):
            changed.append(f"Leads {p[key]} -> {m_all[key]}")
        changed.append(f"Surveys booked {p['funnel'].get('survey_booked', 0)} -> {m_all['funnel'].get('survey_booked', 0)}")
    lines = [
        f"# {config.BRAND} daily report: {report_date}",
        "",
        f"**Headline:** {m_day['leads']} new leads in the last 24 h; {m_day['funnel'].get('survey_booked', 0)} surveys "
        f"booked. All-time conversion {m_all['conversion_rate']:.0%} ({m_all['funnel'].get('survey_booked', 0)}/"
        f"{m_all['leads']} leads, {m_all['synthetic_leads']} synthetic).",
        "",
        "## What changed",
        *(f"- {c}" for c in (changed or ["First report: no previous day to compare."])),
        "",
        "## Funnel",
        *(f"- {s}: {m_all['funnel'].get(s, 0)}" for s in FUNNEL),
        "",
        "## Problems",
        *(f"- {p}" for p in (ins["problems"] or ["None detected."])),
        "",
        "## Three actions",
        *(f"{i}. {a}" for i, a in enumerate(ins["actions"], 1)),
        "",
        "## Leads to call",
        *(f"- {h['id']} {h['name'] or ''} (score {h['score']}, {h['stage']})" for h in ins["leads_to_call"]),
        "",
        "## Objections and lost reasons",
        f"- Objections: {m_all['objections'] or '-'}",
        f"- Lost: {m_all['lost_reasons'] or '-'}",
        f"- Demand by size: {m_all['demand_by_kw'] or '-'}",
        "",
        "## AI performance (24 h)",
        f"- Model calls {m_day['llm']['calls']} ({m_day['llm']['errors']} errors); "
        f"{m_day['llm']['fallback_share']:.0%} of agent calls served by a model other than the first choice",
        f"- Reply latency p50 {m_day['llm']['turn_latency_p50_ms'] / 1000:.1f}s, p95 "
        f"{m_day['llm']['turn_latency_p95_ms'] / 1000:.1f}s",
        f"- Spend Rs 0 (free tiers); Rs {m_day['llm']['cost_inr']} if the same calls were on paid plans",
    ]
    body = "\n".join(lines)
    try:  # optional: the model rewrites the headline paragraph; numbers above stay code-computed
        from app import llm
        note = llm.chat([{"role": "system", "content": "In 3 sentences, explain to a sales manager what matters most in "
                          "this report and why. Use only numbers and lead ids that appear in it."},
                         {"role": "user", "content": body}], purpose="report").text
        if note:
            body = body.replace("## What changed", f"**Analyst note (AI):** {note}\n\n## What changed", 1)
    except Exception:
        pass
    return body, {"all": {k: v for k, v in m_all.items() if k != "handoff_queue"}, "insights": ins}


def daily_report_if_due(force: bool = False) -> str | None:
    local = db.now().astimezone(IST)
    date = local.strftime("%Y-%m-%d")
    if not force and local.hour < config.DAILY_REPORT_HOUR:
        return None
    if db.one("SELECT 1 AS x FROM reports WHERE report_date = %s", (date,)):
        return None
    body, data = build_report(date)
    try:
        db.execute("INSERT INTO reports (report_date, body, data, delivered, created_at) VALUES (%s,%s,%s,0,%s)",
                   (date, body, json.dumps(data, default=str), db.now_iso()))
    except db.IntegrityError:
        return None  # another tick won the race: one report per date
    delivered = channels.notify_manager(body)
    db.execute("UPDATE reports SET delivered = %s WHERE report_date = %s", (int(delivered), date))
    return date
