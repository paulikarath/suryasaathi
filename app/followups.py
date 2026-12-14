"""Autonomous follow-ups: who, when, which channel, what to say, and when to stop.

Policy (also in docs/business.md):
  asked for a time            -> that time, once
  saw estimate, undecided     -> next day, then day 3 and day 7; stop after 3 unanswered
  stopped mid-qualification   -> after 4 hours, then 2 days later; stop after 2
  survey booked               -> reminder the evening before
  STOP / said no              -> never again, pending tasks cancelled immediately
Messages go out only 09:00-20:00 IST. Consent and opt-out are rechecked at send time, not just at
schedule time, because they can change in between.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import config, db, guardrails, leads

IST = ZoneInfo("Asia/Kolkata")

NURTURE = {
    "estimate_shared": [timedelta(days=1), timedelta(days=2), timedelta(days=4)],  # day 1, 3, 7
    "qualifying": [timedelta(hours=4), timedelta(days=2)],
    "qualified": [timedelta(hours=4), timedelta(days=2)],
    "new": [timedelta(hours=4), timedelta(days=2)],
}


def in_window(dt: datetime) -> bool:
    h = dt.astimezone(IST).hour
    return config.SEND_WINDOW_START_HOUR <= h < config.SEND_WINDOW_END_HOUR


def clamp_to_window(dt: datetime) -> datetime:
    local = dt.astimezone(IST)
    if local.hour < config.SEND_WINDOW_START_HOUR:
        local = local.replace(hour=config.SEND_WINDOW_START_HOUR, minute=30, second=0, microsecond=0)
    elif local.hour >= config.SEND_WINDOW_END_HOUR:
        local = (local + timedelta(days=1)).replace(hour=config.SEND_WINDOW_START_HOUR, minute=30, second=0, microsecond=0)
    return local


def parse_when(text: str) -> datetime:
    """'2026-12-16T18:00', 'tomorrow', 'in 3 days', 'in 2 hours', 'next week'. Default: tomorrow 11:00 IST."""
    now = db.now().astimezone(IST)
    t = text.strip().lower()
    try:
        dt = datetime.fromisoformat(text.strip())
        return dt if dt.tzinfo else dt.replace(tzinfo=IST)
    except ValueError:
        pass
    m = re.search(r"in (\d+)\s*(hour|hr|day|week)", t)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        delta = timedelta(hours=n) if unit in ("hour", "hr") else timedelta(days=n * (7 if unit == "week" else 1))
        return now + delta
    if "next week" in t:
        return (now + timedelta(days=7)).replace(hour=11, minute=0, second=0, microsecond=0)
    hour = 18 if "evening" in t else 11
    days = 0 if "today" in t or "tonight" in t else 1
    return (now + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def channel_for(lead: dict) -> str:
    if lead["channel"] == "telegram":
        return "telegram"      # the customer started the bot, so the bot may message them
    return "email" if lead.get("email") else "outbox"  # web leads: email (simulated) or on-site outbox


def schedule(lead: dict, due: datetime, kind: str, reason: str, context: str | None = None,
             channel: str | None = None, attempt: int = 1) -> dict:
    channel = channel or channel_for(lead)
    if kind != "human_callback":
        due = clamp_to_window(due)
        if kind in ("nurture", "requested"):
            cancel_pending(lead["id"], kinds=("nurture", "requested"), reason="replaced")
    row = {"id": db.new_id(), "lead_id": lead["id"], "due_at": db.iso(due), "kind": kind, "channel": channel,
           "reason": reason, "context": context, "attempt": attempt}
    db.execute(
        "INSERT INTO followups (id, lead_id, due_at, kind, channel, reason, context, attempt, status, created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s)",
        (row["id"], row["lead_id"], row["due_at"], kind, channel, reason, context, attempt, db.now_iso()),
    )
    db.log_event(lead["id"], "followup_scheduled", {"kind": kind, "due_at": row["due_at"], "attempt": attempt})
    return row


def schedule_reminder(lead: dict, slot: datetime) -> None:
    local = slot.astimezone(IST)
    due = (local - timedelta(days=1)).replace(hour=18, minute=0)
    if due <= db.now():
        due = db.now() + timedelta(minutes=5)
    schedule(lead, due, "reminder", f"survey reminder for {local.strftime('%a %d %b %I:%M %p')}")


def cancel_pending(lead_id: str, kinds: tuple[str, ...] | None = None, reason: str = "") -> int:
    if kinds:
        marks = ",".join(["%s"] * len(kinds))
        n = db.execute(f"UPDATE followups SET status = 'cancelled' WHERE lead_id = %s AND status = 'pending' "
                       f"AND kind IN ({marks})", (lead_id, *kinds))
    else:
        n = db.execute("UPDATE followups SET status = 'cancelled' WHERE lead_id = %s AND status = 'pending'", (lead_id,))
    if n:
        db.log_event(lead_id, "followups_cancelled", {"count": n, "reason": reason})
    return n


def plan_after_turn(lead_id: str) -> dict | None:
    """Decide the next automatic touch after a conversation turn."""
    lead = leads.get(lead_id)
    if not lead or lead["opted_out_at"] or lead["bot_muted"] or not lead["consent"]:
        return None
    if lead["stage"] in ("survey_booked", "lost", "opted_out"):
        return None
    pending = db.one("SELECT id FROM followups WHERE lead_id = %s AND status = 'pending' AND kind IN "
                     "('requested','nurture')", (lead_id,))
    if pending:
        return None
    steps = NURTURE.get(lead["stage"])
    if not steps:
        return None
    reason = ("saw estimate, undecided" if lead["stage"] == "estimate_shared" else "stopped mid-qualification")
    return schedule(lead, db.now() + steps[0], "nurture", reason, attempt=1)


# ----------------------------------------------------------------------- sending

def _allowed_numbers(lead: dict) -> set[float]:
    from app import tools  # local import: tools imports this module
    allowed = guardrails.numbers_in(lead["facts"])
    if lead["facts"].get("last_estimate_kw"):
        res = tools.estimate_payload(lead["facts"], {"kw": lead["facts"]["last_estimate_kw"]})
        allowed |= guardrails.numbers_in(res)
    return allowed


def compose(lead: dict, fu: dict) -> tuple[str, str]:
    """Write the follow-up text with the model; fall back to a template. Returns (text, how)."""
    name = (lead.get("name") or "").split(" ")[0] or "there"
    if fu["kind"] == "reminder":
        return (f"Hi {name}, a reminder from {config.BRAND}: {fu['reason']}. Our engineer will check the roof "
                f"and shading. Reply here to reschedule, or STOP to opt out.", "template")
    history = "\n".join(f"{m['role']}: {m['text']}" for m in leads.recent_messages(lead["id"], 6))
    prompt = [
        {"role": "system", "content": (
            f"You write one short follow-up message for {config.BRAND}, an AI solar assistant (independent demo, "
            "invented prices). Max 3 sentences. Refer to what the customer said before. Ask exactly one question "
            "that moves toward booking a free site survey. Only use rupee amounts that appear in FACTS. "
            "End with: Reply STOP to opt out.")},
        {"role": "user", "content": f"FACTS: {json.dumps(lead['facts'])}\nSUMMARY: {lead.get('summary') or '-'}\n"
                                    f"REASON: {fu['reason']} (attempt {fu['attempt']})\nRECENT:\n{history}"},
    ]
    try:
        from app import llm
        text = llm.chat(prompt, purpose="followup", lead_id=lead["id"]).text
        if text and not guardrails.money_firewall(text, _allowed_numbers(lead)) and not guardrails.overpromise(text):
            if "stop" not in text.lower():
                text += " Reply STOP to opt out."
            return text, "model"
    except Exception:
        pass
    topic = "the estimate we discussed" if lead["stage"] == "estimate_shared" else "your rooftop solar enquiry"
    return (f"Hi {name}, following up on {topic}. Is anything still undecided that I can help with, or shall I "
            f"find you a free site-survey slot? Reply STOP to opt out.", "template")


def _finish_sequence(lead: dict, fu: dict) -> None:
    if fu["kind"] != "nurture":
        return
    steps = NURTURE.get(lead["stage"], [])
    if fu["attempt"] < len(steps):
        schedule(lead, db.now() + steps[fu["attempt"]], "nurture", fu["reason"], attempt=fu["attempt"] + 1)
    else:
        leads.set_stage(lead["id"], "lost", force=True)
        db.log_event(lead["id"], "lost", {"reason": f"no response after {fu['attempt']} follow-ups"})


def run_due() -> dict:
    from app import channels, tools
    stats = {"sent": 0, "skipped": 0, "deferred": 0, "callbacks": 0}
    now = db.now()
    due = db.query("SELECT * FROM followups WHERE status = 'pending' AND due_at <= %s ORDER BY due_at LIMIT 50",
                   (db.iso(now),))
    for fu in due:
        # Atomic claim: if two ticks overlap, only one gets rowcount 1.
        if db.execute("UPDATE followups SET status = 'sending' WHERE id = %s AND status = 'pending'", (fu["id"],)) != 1:
            continue
        lead = leads.get(fu["lead_id"])
        if fu["kind"] == "human_callback":
            tools.create_handoff(lead["id"], "callback", f"Customer asked for a call: {fu['reason']}")
            db.execute("UPDATE followups SET status = 'sent', sent_at = %s WHERE id = %s", (db.now_iso(), fu["id"]))
            stats["callbacks"] += 1
            continue
        if lead["opted_out_at"] or not lead["consent"] or lead["bot_muted"]:
            db.execute("UPDATE followups SET status = 'skipped' WHERE id = %s", (fu["id"],))
            stats["skipped"] += 1
            continue
        if not in_window(now):
            db.execute("UPDATE followups SET status = 'pending', due_at = %s WHERE id = %s",
                       (db.iso(clamp_to_window(now)), fu["id"]))
            stats["deferred"] += 1
            continue
        text, how = compose(lead, fu)
        channels.send(lead, text, channel=fu["channel"])
        leads.save_message(lead["id"], "assistant", text)
        db.execute("UPDATE followups SET status = 'sent', sent_at = %s WHERE id = %s", (db.now_iso(), fu["id"]))
        db.log_event(lead["id"], "followup_sent", {"kind": fu["kind"], "attempt": fu["attempt"], "how": how,
                                                   "channel": fu["channel"]})
        _finish_sequence(lead, fu)
        stats["sent"] += 1
    return stats
