"""Lead and message persistence. The lead row is the agent's long-term memory."""
from __future__ import annotations

import json

from app import db

STAGE_RANK = {"new": 0, "qualifying": 1, "qualified": 2, "estimate_shared": 3, "survey_booked": 4}
TERMINAL = {"lost", "opted_out"}
REQUIRED_FACTS = ("monthly_units_or_bill", "pincode", "roof_owner", "roof_area_sqft")


def get(lead_id: str) -> dict | None:
    row = db.one("SELECT * FROM leads WHERE id = %s", (lead_id,))
    if row:
        row["facts"] = json.loads(row["facts"] or "{}")
    return row


def by_channel(channel: str, channel_id: str) -> dict | None:
    row = db.one("SELECT id FROM leads WHERE channel = %s AND channel_id = %s", (channel, channel_id))
    return get(row["id"]) if row else None


def create(channel: str, channel_id: str, name: str | None = None, phone: str | None = None,
           email: str | None = None, consent: bool = False, synthetic: bool = False) -> dict:
    lead_id = db.new_id()
    ts = db.now_iso()
    facts = {k: v for k, v in {"name": name, "phone": phone}.items() if v}
    db.execute(
        "INSERT INTO leads (id, name, channel, channel_id, phone, email, facts, consent, consent_at, synthetic, "
        "created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (lead_id, name, channel, channel_id, phone, email, json.dumps(facts), int(consent),
         ts if consent else None, int(synthetic), ts, ts),
    )
    db.log_event(lead_id, "lead_created", {"channel": channel, "consent": consent, "synthetic": synthetic})
    db.log_event(lead_id, "stage_changed", {"from": None, "to": "new"})
    return get(lead_id)


def missing_facts(facts: dict) -> list[str]:
    missing = []
    if not (facts.get("monthly_units") or facts.get("monthly_bill_inr")):
        missing.append("monthly_units_or_bill")
    for k in ("pincode", "roof_owner", "roof_area_sqft"):
        if facts.get(k) in (None, ""):
            missing.append(k)
    return missing


def update_facts(lead_id: str, facts: dict) -> None:
    lead = get(lead_id)
    name = facts.get("name") or lead["name"]
    phone = facts.get("phone") or lead["phone"]
    db.execute("UPDATE leads SET facts = %s, name = %s, phone = %s, updated_at = %s WHERE id = %s",
               (json.dumps(facts), name, phone, db.now_iso(), lead_id))


def set_stage(lead_id: str, stage: str, force: bool = False) -> str:
    """Move forward through the funnel only (unless forced). Returns the resulting stage."""
    lead = get(lead_id)
    cur = lead["stage"]
    if cur == stage:
        return cur
    if cur == "opted_out" and not force:
        return cur
    if not force and cur not in TERMINAL and stage in STAGE_RANK and STAGE_RANK[stage] < STAGE_RANK.get(cur, 0):
        return cur
    db.execute("UPDATE leads SET stage = %s, updated_at = %s WHERE id = %s", (stage, db.now_iso(), lead_id))
    db.log_event(lead_id, "stage_changed", {"from": cur, "to": stage})
    return stage


def set_score(lead_id: str, score: int) -> None:
    db.execute("UPDATE leads SET score = %s WHERE id = %s", (score, lead_id))


def save_message(lead_id: str, role: str, text: str, trace_id: str | None = None,
                 external_id: str | None = None) -> None:
    ts = db.now_iso(precise=True)  # microseconds keep same-second messages in order
    db.execute(
        "INSERT INTO messages (id, lead_id, role, text, trace_id, external_id, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (db.new_id(), lead_id, role, text, trace_id, external_id, ts),
    )
    col = "last_inbound_at" if role == "user" else "last_outbound_at"
    if role in ("user", "assistant", "human"):
        db.execute(f"UPDATE leads SET {col} = %s, updated_at = %s WHERE id = %s", (ts, ts, lead_id))


def recent_messages(lead_id: str, limit: int = 8) -> list[dict]:
    rows = db.query(
        "SELECT role, text, created_at FROM messages WHERE lead_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
        (lead_id, limit),
    )
    return list(reversed(rows))


def all_messages(lead_id: str) -> list[dict]:
    return db.query("SELECT role, text, created_at FROM messages WHERE lead_id = %s ORDER BY created_at, id", (lead_id,))
