"""Tools the model may call. Each validates its arguments and does the real work in code.

The model never computes a price, never decides whether a slot is free and never changes a price:
there is deliberately no discount tool.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import db, followups, leads, pricing

IST = ZoneInfo("Asia/Kolkata")
SLOT_HOURS = (10, 12, 15)


def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or []}}}


TOOLS = [
    _fn("save_facts", "Save facts the customer stated. Returns missing facts and contradictions to clarify.", {
            "name": {"type": "string"},
            "phone": {"type": "string"},
            "monthly_bill_inr": {"type": "number"},
            "monthly_units": {"type": "number"},
            "pincode": {"type": "string"},
            "roof_owner": {"type": "boolean"},
            "roof_area_sqft": {"type": "number", "description": "shadow-free"},
            "house_type": {"type": "string", "enum": ["independent", "apartment", "row_house", "other"]},
            "existing_subsidy_claim": {"type": "boolean"},
            "timeline": {"type": "string"},
            "payment_preference": {"type": "string", "enum": ["cash", "loan", "undecided"]},
            "decision_makers": {"type": "string"},
            "competitor_quote_inr": {"type": "number"},
            "preferred_contact_time": {"type": "string"},
        }),
    _fn("get_estimate", "Price, subsidy, net cost, savings and payback from the database. Quote these verbatim. "
        "Call it for ANY price question, optionally with a size.", {"kw": {"type": "number"}}),
    _fn("search_kb", "Policy/FAQ search (subsidy process, monsoon, warranty, net metering, loans, service). Not prices.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("list_slots", "Free site-survey slots.", {}),
    _fn("book_survey", "Book a survey slot from list_slots. Needs name and phone saved.",
        {"slot_at": {"type": "string", "description": "exact slot_at from list_slots"}}, ["slot_at"]),
    _fn("schedule_followup", "Next contact when the customer is undecided or asks for later. "
        "kind=human_callback for a call from a person.", {
            "when": {"type": "string", "description": "ISO time in IST, 'tomorrow' or 'in 3 days'"},
            "kind": {"type": "string", "enum": ["requested", "human_callback"]},
            "reason": {"type": "string"}}, ["reason"]),
    _fn("handoff", "Escalate to a human: discounts, complaints, renters, anything the tools cannot answer.", {
            "reason": {"type": "string", "enum": ["discount_request", "complaint", "complex_case", "customer_asked",
                                                   "not_eligible", "other"]},
            "summary": {"type": "string"}}, ["reason", "summary"]),
    _fn("opt_out", "Customer wants no further contact.", {}),
]

TOOL_NAMES = {t["function"]["name"] for t in TOOLS}


class ToolContext:
    """Per-turn record of what tools did: feeds the money firewall and the trace view."""

    def __init__(self):
        self.calls: list[dict] = []
        self.results: list[dict] = []
        self.booking_succeeded = False
        self.handoff_created = False


# --------------------------------------------------------------------------- tools

def _coerce_facts(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        if v in (None, ""):
            continue
        if k in ("monthly_bill_inr", "monthly_units", "roof_area_sqft", "competitor_quote_inr"):
            try:
                v = float(str(v).replace(",", "").replace("₹", ""))
            except ValueError:
                continue
            if v < 0 or math.isnan(v):
                continue
        if k == "phone":
            digits = re.sub(r"\D", "", str(v))[-10:]
            if len(digits) != 10:
                continue
            v = digits
        if k == "pincode":
            v = re.sub(r"\D", "", str(v))
        out[k] = v
    return out


def save_facts(lead: dict, args: dict) -> dict:
    new = _coerce_facts(args)
    facts = dict(lead["facts"])
    changed = {k: {"old": facts.get(k), "new": v} for k, v in new.items() if facts.get(k) not in (None, v)}
    facts.update(new)
    conflicts = []
    c = pricing.check_bill_units(facts.get("monthly_bill_inr"), facts.get("monthly_units"))
    if c:
        conflicts.append(c)
    if facts.get("pincode") and not pricing.is_odisha_pincode(str(facts["pincode"])):
        conflicts.append(f"pincode {facts['pincode']} is not in Odisha; we only serve Odisha. Confirm the pincode.")
    if facts.get("roof_area_sqft") is not None and facts["roof_area_sqft"] < 100:
        conflicts.append("roof under 100 sq ft cannot fit even 1 kW; confirm the shadow-free area")
    if facts.get("house_type") == "apartment" and facts.get("roof_owner") is True:
        conflicts.append("apartment flats usually share the roof; confirm the customer has rights to the roof")
    leads.update_facts(lead["id"], facts)
    lead["facts"] = facts
    score = pricing.lead_score(facts)
    leads.set_score(lead["id"], score)
    missing = leads.missing_facts(facts)
    stage = leads.set_stage(lead["id"], "qualifying" if missing else "qualified")
    if conflicts:
        db.log_event(lead["id"], "conflict_detected", {"conflicts": conflicts})
    return {"saved": list(new), "updated": changed, "missing": missing, "conflicts": conflicts,
            "stage": stage, "score": score}


def _products() -> list[dict]:
    return db.query("SELECT * FROM products WHERE active = 1 ORDER BY kw")


def estimate_payload(facts: dict, args: dict) -> dict:
    """Read-only: compute an estimate from facts. No stage change, no logging."""
    f = facts
    missing = leads.missing_facts(f)
    if "monthly_units_or_bill" in missing:
        return {"error": "need monthly units or bill first", "missing": missing}
    if f.get("roof_owner") is False:
        return {"eligible": False, "reason": "subsidy and installation need the roof owner's consent and an "
                "electricity connection in the applicant's name; offer a handoff to discuss with the owner"}
    units = f.get("monthly_units") or pricing.units_from_bill(f["monthly_bill_inr"])
    products = _products()
    sizes = [p["kw"] for p in products]
    if args.get("kw"):
        kw = float(args["kw"])
        if kw not in sizes:
            return {"error": f"we sell {sizes} kW systems only", "available_kw": sizes}
        if f.get("roof_area_sqft") is not None and kw * pricing.SQFT_PER_KW > f["roof_area_sqft"]:
            return {"error": f"{kw} kW needs about {int(kw * pricing.SQFT_PER_KW)} sq ft; roof is {f['roof_area_sqft']}"}
    else:
        kw = pricing.recommend_kw(units, f.get("roof_area_sqft"), sizes)
        if kw is None:
            return {"error": "roof too small for our smallest system", "smallest_kw": min(sizes),
                    "needs_sqft": int(min(sizes) * pricing.SQFT_PER_KW)}
    product = next(p for p in products if p["kw"] == kw)
    subs = db.query("SELECT * FROM subsidies")
    est = pricing.estimate(product, subs, units).as_dict()
    as_of = max([product["as_of"]] + [s["as_of"] for s in subs])
    offers = db.query("SELECT code, description, amount, min_kw FROM offers WHERE valid_until >= %s AND min_kw <= %s",
                      (db.now_iso()[:10], kw))
    return {
        "estimate": est,
        "provisional": True,
        "missing_for_firm_quote": missing,
        "warranty": product["warranty"], "panel": product["panel"], "inverter": product["inverter"],
        "approved_offers": offers,
        "notes": ["prices are invented demo data", "subsidy is credited to the bank account after installation "
                  "and net-metering, so the customer pays the full price upfront",
                  "estimate is provisional until a site survey checks the roof",
                  f"subsidy figures as of {as_of}; confirm current terms with OREDA"],
        "assumptions": {"units_per_kw_month": pricing.UNITS_PER_KW_MONTH, "tariff_per_unit": pricing.DEMO_TARIFF_PER_UNIT},
    }


def get_estimate(lead: dict, args: dict) -> dict:
    result = estimate_payload(lead["facts"], args)
    if "estimate" in result:
        est = result["estimate"]
        leads.set_stage(lead["id"], "estimate_shared")
        db.log_event(lead["id"], "estimate_shared", {"kw": est["kw"], "net_cost": est["net_cost"]})
        f2 = dict(lead["facts"], last_estimate_kw=est["kw"])
        leads.update_facts(lead["id"], f2)
        lead["facts"] = f2
    return result


def search_kb(lead: dict, args: dict) -> dict:
    """BM25 over KB chunks (app/retrieval.py). No model call, so it costs no quota and works offline."""
    from app.retrieval import BM25
    q = str(args.get("query", ""))[:300]
    chunks = db.query("SELECT source, text FROM kb_chunks ORDER BY id")
    hits = BM25([c["text"] for c in chunks]).top(q, k=3)
    if not hits:
        return {"results": [], "note": "nothing in the knowledge base matches; offer a human advisor"}
    return {"results": [{"source": chunks[i]["source"], "text": chunks[i]["text"], "score": round(sc, 2)} for i, sc in hits]}


def free_slots(n: int = 6) -> list[str]:
    if db.get_setting("chaos_calendar") == "on":
        raise RuntimeError("calendar service unavailable")
    now = db.now()
    taken = {r["slot_at"] for r in db.query("SELECT slot_at FROM bookings WHERE status = 'confirmed'")}
    out = []
    day = now.astimezone(IST).date()
    for d in range(1, 10):
        date = day + timedelta(days=d)
        if date.weekday() == 6:  # no Sunday surveys
            continue
        for h in SLOT_HOURS:
            slot = datetime(date.year, date.month, date.day, h, tzinfo=IST)
            if slot - now < timedelta(hours=18):
                continue
            s = db.iso(slot)
            if s not in taken:
                out.append(s)
            if len(out) >= n:
                return out
    return out


def _fmt(slot_iso: str) -> str:
    return db.parse(slot_iso).astimezone(IST).strftime("%a %d %b, %I:%M %p IST")


def list_slots(lead: dict, args: dict) -> dict:
    try:
        slots = free_slots()
    except RuntimeError as e:
        return {"error": str(e), "instruction": "calendar is down: do NOT claim any booking; offer a callback"}
    return {"slots": [{"slot_at": s, "label": _fmt(s)} for s in slots]}


def book_survey(lead: dict, args: dict) -> dict:
    slot = str(args.get("slot_at", ""))
    f = lead["facts"]
    if not (f.get("phone") or lead.get("phone")):
        return {"booked": False, "error": "need the customer's phone number before booking"}
    if not (f.get("name") or lead.get("name")):
        return {"booked": False, "error": "need the customer's name before booking"}
    existing = db.one("SELECT slot_at FROM bookings WHERE lead_id = %s AND status = 'confirmed'", (lead["id"],))
    if existing:
        return {"booked": True, "already_booked": True, "slot_at": existing["slot_at"], "label": _fmt(existing["slot_at"])}
    try:
        valid = free_slots(n=50)
    except RuntimeError as e:
        followups.schedule(lead, db.now() + timedelta(minutes=30), "human_callback",
                           "calendar outage during booking; call to book survey", channel="human")
        return {"booked": False, "error": str(e),
                "instruction": "say the booking could NOT be completed; a human will call to fix a slot"}
    try:
        normalised = db.iso(db.parse(slot))
    except (ValueError, TypeError):
        return {"booked": False, "error": "invalid slot format; use slot_at from list_slots"}
    if normalised not in valid:
        return {"booked": False, "error": "slot not available; call list_slots again"}
    try:
        db.execute("INSERT INTO bookings (id, lead_id, slot_at, status, created_at) VALUES (%s,%s,%s,'confirmed',%s)",
                   (db.new_id(), lead["id"], normalised, db.now_iso()))
    except db.IntegrityError:
        return {"booked": False, "error": "slot was just taken; call list_slots again"}
    leads.set_stage(lead["id"], "survey_booked")
    db.log_event(lead["id"], "survey_booked", {"slot_at": normalised})
    followups.cancel_pending(lead["id"], kinds=("nurture", "requested"), reason="survey booked")
    followups.schedule_reminder(lead, db.parse(normalised))
    return {"booked": True, "slot_at": normalised, "label": _fmt(normalised),
            "next": "an engineer visits; a firm quote follows the survey"}


def schedule_followup(lead: dict, args: dict) -> dict:
    when = followups.parse_when(str(args.get("when") or "tomorrow"))
    kind = args.get("kind") if args.get("kind") in ("requested", "human_callback") else "requested"
    if kind != "human_callback" and not lead["consent"]:
        return {"scheduled": False, "error": "no consent for follow-up messages; ask if we may message them"}
    row = followups.schedule(lead, when, kind, str(args.get("reason", ""))[:300],
                             channel="human" if kind == "human_callback" else None)
    return {"scheduled": True, "due_at_ist": db.parse(row["due_at"]).astimezone(IST).strftime("%a %d %b %I:%M %p"),
            "channel": row["channel"], "kind": kind}


def handoff(lead: dict, args: dict) -> dict:
    hid = create_handoff(lead["id"], str(args.get("reason", "other")), str(args.get("summary", ""))[:600])
    return {"handoff_created": True, "id": hid,
            "say": "a human advisor will contact them (working hours 9am-8pm); do not promise any discount"}


def create_handoff(lead_id: str, reason: str, summary: str) -> str:
    existing = db.one("SELECT id FROM handoffs WHERE lead_id = %s AND reason = %s AND status = 'open'", (lead_id, reason))
    if existing:
        return existing["id"]
    hid = db.new_id()
    db.execute("INSERT INTO handoffs (id, lead_id, reason, summary, status, created_at) VALUES (%s,%s,%s,%s,'open',%s)",
               (hid, lead_id, reason, summary, db.now_iso()))
    db.log_event(lead_id, "handoff_created", {"reason": reason})
    try:
        from app import channels
        channels.notify_manager(f"Handoff [{reason}] lead {lead_id}: {summary}")
    except Exception:
        pass
    return hid


def opt_out(lead: dict, args: dict) -> dict:
    do_opt_out(lead["id"])
    return {"opted_out": True}


def do_opt_out(lead_id: str) -> int:
    db.execute("UPDATE leads SET opted_out_at = %s, consent = 0 WHERE id = %s", (db.now_iso(), lead_id))
    leads.set_stage(lead_id, "opted_out", force=True)
    n = followups.cancel_pending(lead_id, reason="opt-out")
    db.log_event(lead_id, "opted_out", {"cancelled_followups": n})
    return n


HANDLERS = {"save_facts": save_facts, "get_estimate": get_estimate, "search_kb": search_kb,
            "list_slots": list_slots, "book_survey": book_survey, "schedule_followup": schedule_followup,
            "handoff": handoff, "opt_out": opt_out}


def execute(call: dict, lead: dict, ctx: ToolContext) -> dict:
    """Run one tool call. Unknown tools and bad JSON become errors the model can read, never crashes."""
    name = call.get("function", {}).get("name", "")
    try:
        args = json.loads(call.get("function", {}).get("arguments") or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
        result = HANDLERS[name](lead, args) if name in HANDLERS else {"error": f"unknown tool {name}"}
    except Exception as e:  # noqa: BLE001
        args = {}
        result = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    if name == "book_survey" and result.get("booked"):
        ctx.booking_succeeded = True
    if name == "handoff" and result.get("handoff_created"):
        ctx.handoff_created = True
    ctx.calls.append({"tool": name, "args": args, "result": result})
    ctx.results.append(result)
    return {"role": "tool", "tool_call_id": call.get("id", name), "content": json.dumps(result, default=str)}
