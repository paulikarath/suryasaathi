"""HTTP routes. Thin: every route calls into agent / followups / reports."""
from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import agent, catalog, channels, config, db, followups, leads, reports, tools

STATIC = Path(__file__).resolve().parent / "static"
basic = HTTPBasic()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()  # idempotent: CREATE TABLE IF NOT EXISTS
    if not db.one("SELECT 1 AS x FROM products"):
        catalog.seed_catalog()
        catalog.load_kb()
    yield


app = FastAPI(title="SuryaSaathi AI sales agent (independent prototype)", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def admin(creds: HTTPBasicCredentials = Depends(basic)) -> str:
    ok = secrets.compare_digest(creds.username, config.DASHBOARD_USER) and \
        secrets.compare_digest(creds.password, config.DASHBOARD_PASSWORD)
    if not ok:
        raise HTTPException(401, "auth required", headers={"WWW-Authenticate": "Basic"})
    return creds.username


# ------------------------------------------------------------------ public

@app.get("/health")
def health() -> dict:
    db.one("SELECT 1 AS x")
    return {"ok": True, "now": db.now_iso()}


@app.get("/", response_class=HTMLResponse)
def chat_page() -> FileResponse:
    return FileResponse(STATIC / "chat.html")


class LeadIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=120)
    consent: bool = False


@app.post("/api/leads")
def create_lead(body: LeadIn) -> dict:
    lead = leads.create("web", db.new_id(), name=body.name.strip(), phone=(body.phone or "").strip() or None,
                        email=(body.email or "").strip() or None, consent=body.consent)
    greet = (f"Namaste {body.name.split(' ')[0]}! I'm the SuryaSaathi AI assistant (an AI, not a person; independent "
             "demo with invented prices). I can estimate your rooftop solar cost after subsidy and book a free site "
             "survey. What is your usual monthly electricity bill or units?")
    leads.save_message(lead["id"], "assistant", greet)
    followups.plan_after_turn(lead["id"])
    return {"lead_id": lead["id"], "greeting": greet}


class ChatIn(BaseModel):
    lead_id: str
    text: str = Field(min_length=1, max_length=4000)


@app.post("/chat")
def chat(body: ChatIn) -> dict:
    if not leads.get(body.lead_id):
        raise HTTPException(404, "unknown lead")
    return agent.run_turn(body.lead_id, body.text) or {"reply": None}


@app.get("/api/leads/{lead_id}/thread")
def thread(lead_id: str) -> dict:
    lead = leads.get(lead_id)
    if not lead:
        raise HTTPException(404)
    msgs = db.query("SELECT role, text, trace_id, created_at FROM messages WHERE lead_id = %s ORDER BY created_at, id",
                    (lead_id,))
    outbox = db.query("SELECT channel, text, created_at FROM outbox WHERE lead_id = %s ORDER BY created_at", (lead_id,))
    return {"stage": lead["stage"], "messages": msgs, "outbox": outbox}


class FlagIn(BaseModel):
    trace_id: str
    note: str = Field(default="", max_length=500)


@app.post("/api/flag")
def flag(body: FlagIn) -> dict:
    """Failure-to-test loop: a flagged reply becomes a permanent regression case (evals/run.py --flagged)."""
    tr = db.one("SELECT lead_id, data FROM traces WHERE trace_id = %s", (body.trace_id,))
    if not tr:
        raise HTTPException(404)
    data = json.loads(tr["data"])
    transcript = [m for m in leads.all_messages(tr["lead_id"])]
    db.execute("INSERT INTO flagged (id, trace_id, lead_id, transcript, bad_reply, note, created_at) "
               "VALUES (%s,%s,%s,%s,%s,%s,%s)",
               (db.new_id(), body.trace_id, tr["lead_id"], json.dumps({"facts": data.get("facts_known"), "user": data.get("user"),
                "history": transcript[-10:]}, default=str), data.get("reply") or "", body.note, db.now_iso()))
    db.log_event(tr["lead_id"], "reply_flagged", {"trace_id": body.trace_id})
    return {"flagged": True}


# ------------------------------------------------------------------ telegram

@app.post("/telegram")
async def telegram(request: Request, bg: BackgroundTasks,
                   x_telegram_bot_api_secret_token: str | None = Header(default=None)) -> dict:
    if not config.TELEGRAM_WEBHOOK_SECRET or not secrets.compare_digest(
            x_telegram_bot_api_secret_token or "", config.TELEGRAM_WEBHOOK_SECRET):
        raise HTTPException(403)
    update = await request.json()
    msg = update.get("message") or update.get("edited_message")
    if not msg or "text" not in msg:
        return {"ok": True}
    # Answer the webhook immediately; do the slow work after (Telegram retries slow webhooks -> duplicates).
    bg.add_task(handle_telegram, str(msg["chat"]["id"]), msg.get("from", {}).get("first_name"), msg["text"],
                f"tg:{update.get('update_id')}")
    return {"ok": True}


def handle_telegram(chat_id: str, first_name: str | None, text: str, external_id: str) -> None:
    lead = leads.by_channel("telegram", chat_id)
    if text.strip().startswith("/start"):
        if not lead:
            # The customer started the bot themselves; the greeting discloses follow-ups and STOP.
            lead = leads.create("telegram", chat_id, name=first_name, consent=True)
        greet = (f"Namaste{' ' + first_name if first_name else ''}! I'm the SuryaSaathi AI assistant (an AI, independent "
                 "demo, invented prices). I'll help you estimate rooftop solar after subsidy and book a free site survey. "
                 "I may send up to 3 reminders; reply STOP anytime. What is your monthly electricity bill or units?")
        leads.save_message(lead["id"], "assistant", greet, external_id=external_id)
        channels.telegram_send(chat_id, greet)
        return
    if not lead:
        lead = leads.create("telegram", chat_id, name=first_name, consent=True)
    result = agent.run_turn(lead["id"], text, external_id=external_id)
    if result and result.get("reply"):
        channels.telegram_send(chat_id, result["reply"])


# ------------------------------------------------------------------ scheduler

@app.post("/tasks/tick")
def tick(x_tick_secret: str | None = Header(default=None)) -> dict:
    """Called every 10 minutes by cron-job.org. Idempotent: safe to call twice."""
    if not secrets.compare_digest(x_tick_secret or "", config.TICK_SECRET):
        raise HTTPException(403)
    return run_tick()


def run_tick() -> dict:
    sent = followups.run_due()
    summarised = reports.summarise_quiet_leads()
    report = reports.daily_report_if_due()
    return {"followups": sent, "summarised": summarised, "report": report, "now": db.now_iso()}


# ------------------------------------------------------------------ dashboard (password protected)

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(_: str = Depends(admin)) -> FileResponse:
    return FileResponse(STATIC / "dashboard.html")


@app.get("/api/metrics")
def api_metrics(synthetic: bool = True, _: str = Depends(admin)) -> dict:
    m = reports.metrics(include_synthetic=synthetic)
    m["insights"] = reports.insights(m)
    m["settings"] = {"chaos_main_model": db.get_setting("chaos_main_model", "off"),
                     "chaos_calendar": db.get_setting("chaos_calendar", "off"),
                     "clock_offset_hours": round(float(db.get_setting("clock_offset_seconds", "0") or 0) / 3600, 2),
                     "now": db.now_iso()}
    return m


@app.get("/api/quota")
def api_quota(_: str = Depends(admin)) -> dict:
    """Free-tier usage per model today, cooldowns, and remaining agent capacity."""
    from app import router
    return {"models": router.snapshot(), "agent_capacity": router.daily_capacity("agent")}


@app.get("/api/leads")
def api_leads(_: str = Depends(admin)) -> list[dict]:
    return db.query("SELECT l.id, l.name, l.channel, l.stage, l.score, l.synthetic, l.bot_muted, l.updated_at, "
                    "d.data AS disposition FROM leads l LEFT JOIN dispositions d ON d.lead_id = l.id "
                    "ORDER BY l.updated_at DESC LIMIT 200")


@app.get("/api/lead/{lead_id}")
def api_lead(lead_id: str, _: str = Depends(admin)) -> dict:
    lead = leads.get(lead_id)
    if not lead:
        raise HTTPException(404)
    return {"lead": lead, "messages": db.query("SELECT role, text, trace_id, created_at FROM messages WHERE lead_id = %s "
                                               "ORDER BY created_at, id", (lead_id,)),
            "followups": db.query("SELECT * FROM followups WHERE lead_id = %s ORDER BY due_at", (lead_id,)),
            "bookings": db.query("SELECT * FROM bookings WHERE lead_id = %s", (lead_id,)),
            "disposition": db.one("SELECT data FROM dispositions WHERE lead_id = %s", (lead_id,)),
            "events": db.query("SELECT type, data, created_at FROM events WHERE lead_id = %s ORDER BY created_at", (lead_id,))}


@app.get("/api/trace/{trace_id}")
def api_trace(trace_id: str, _: str = Depends(admin)) -> dict:
    tr = db.one("SELECT * FROM traces WHERE trace_id = %s", (trace_id,))
    if not tr:
        raise HTTPException(404)
    return json.loads(tr["data"])


@app.get("/api/traces")
def api_traces(_: str = Depends(admin)) -> list[dict]:
    rows = db.query("SELECT trace_id, lead_id, data, created_at FROM traces ORDER BY created_at DESC LIMIT 50")
    out = []
    for r in rows:
        d = json.loads(r["data"])
        out.append({"trace_id": r["trace_id"], "lead_id": r["lead_id"], "created_at": r["created_at"],
                    "user": (d.get("user") or "")[:80], "reply": (d.get("reply") or "")[:80],
                    "tools": [t["tool"] for t in d.get("tools", [])], "models": d.get("models"),
                    "latency_ms": d.get("latency_ms"), "cost_usd": d.get("cost_usd"), "guard": d.get("guard")})
    return out


class ChaosIn(BaseModel):
    main_model: bool | None = None
    calendar: bool | None = None


@app.post("/api/admin/chaos")
def chaos(body: ChaosIn, _: str = Depends(admin)) -> dict:
    if body.main_model is not None:
        db.set_setting("chaos_main_model", "on" if body.main_model else "off")
    if body.calendar is not None:
        db.set_setting("chaos_calendar", "on" if body.calendar else "off")
    db.log_event(None, "chaos_changed", body.model_dump())
    return {"main_model": db.get_setting("chaos_main_model"), "calendar": db.get_setting("chaos_calendar")}


class ClockIn(BaseModel):
    advance_hours: float = 0
    reset: bool = False
    run_tick: bool = True


@app.post("/api/admin/clock")
def clock(body: ClockIn, _: str = Depends(admin)) -> dict:
    """Demo clock: move 'now' forward so a day of follow-ups plays out in a minute."""
    cur = 0.0 if body.reset else float(db.get_setting("clock_offset_seconds", "0") or 0)
    db.set_setting("clock_offset_seconds", str(cur + body.advance_hours * 3600))
    out = {"now": db.now_iso()}
    if body.run_tick:
        out["tick"] = run_tick()
    return out


class TakeoverIn(BaseModel):
    lead_id: str
    on: bool


@app.post("/api/admin/takeover")
def takeover(body: TakeoverIn, _: str = Depends(admin)) -> dict:
    db.execute("UPDATE leads SET bot_muted = %s WHERE id = %s", (int(body.on), body.lead_id))
    if body.on:
        db.execute("UPDATE handoffs SET status = 'taken' WHERE lead_id = %s AND status = 'open'", (body.lead_id,))
        followups.cancel_pending(body.lead_id, kinds=("nurture", "requested"), reason="human took over")
    db.log_event(body.lead_id, "takeover", {"on": body.on})
    return {"lead_id": body.lead_id, "bot_muted": body.on}


class HumanReplyIn(BaseModel):
    lead_id: str
    text: str = Field(min_length=1, max_length=2000)


@app.post("/api/admin/human_reply")
def human_reply(body: HumanReplyIn, _: str = Depends(admin)) -> dict:
    lead = leads.get(body.lead_id)
    if not lead:
        raise HTTPException(404)
    leads.save_message(lead["id"], "human", body.text)
    if lead["channel"] == "telegram":
        channels.telegram_send(lead["channel_id"], body.text)
    return {"sent": True}


@app.post("/api/admin/handoff/{hid}/close")
def close_handoff(hid: str, _: str = Depends(admin)) -> dict:
    db.execute("UPDATE handoffs SET status = 'closed' WHERE id = %s", (hid,))
    return {"closed": hid}


@app.post("/api/admin/report")
def force_report(_: str = Depends(admin)) -> dict:
    """Regenerate today's report now (demo button). The 9 pm automatic run needs no click."""
    reports.summarise_quiet_leads(limit=50)
    db.execute("DELETE FROM reports WHERE report_date = %s", (db.now().astimezone(tools.IST).strftime("%Y-%m-%d"),))
    return {"report_date": reports.daily_report_if_due(force=True)}


@app.get("/api/reports")
def api_reports(_: str = Depends(admin)) -> list[dict]:
    return db.query("SELECT report_date, body, delivered, created_at FROM reports ORDER BY report_date DESC LIMIT 14")


@app.get("/api/evals")
def api_evals(_: str = Depends(admin)) -> list[dict]:
    return [dict(r, data=json.loads(r["data"])) for r in
            db.query("SELECT id, label, data, created_at FROM eval_runs ORDER BY created_at DESC LIMIT 20")]


@app.get("/api/flagged")
def api_flagged(_: str = Depends(admin)) -> list[dict]:
    return db.query("SELECT id, trace_id, lead_id, bad_reply, note, created_at FROM flagged ORDER BY created_at DESC")


@app.get("/report/latest", response_class=PlainTextResponse)
def latest_report(_: str = Depends(admin)) -> str:
    r = db.one("SELECT body FROM reports ORDER BY report_date DESC LIMIT 1")
    return r["body"] if r else "No report yet."


@app.post("/api/admin/advance_followups_now")
def fire_next(_: str = Depends(admin)) -> dict:
    """Jump the demo clock to just past the next pending follow-up and run a tick."""
    nxt = db.one("SELECT due_at FROM followups WHERE status = 'pending' ORDER BY due_at LIMIT 1")
    if not nxt:
        return {"message": "no pending follow-ups"}
    gap = (db.parse(nxt["due_at"]) - db.now()).total_seconds() + 60
    if gap > 0:
        cur = float(db.get_setting("clock_offset_seconds", "0") or 0)
        db.set_setting("clock_offset_seconds", str(cur + gap))
    return {"now": db.now_iso(), "tick": run_tick(), "advanced_hours": round(max(gap, 0) / 3600, 2)}
