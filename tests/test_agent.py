"""End-to-end turn tests with a scripted model: they prove the code-side guarantees
(the model cannot break them, whatever it says). One test per mandatory demo scenario."""
import json
from datetime import timedelta

from app import agent, db, followups, leads, llm, reports, tools
from tests.conftest import call


def new_lead(consent=True, **kw):
    return leads.create("web", db.new_id(), name=kw.get("name", "Asha"), phone=kw.get("phone", "9876543210"),
                        consent=consent)


QUALIFY = call("save_facts", monthly_units=300, pincode="751024", roof_owner=True, roof_area_sqft=400)


def test_happy_path_estimate_then_booking(fake_llm):
    lead = new_lead()
    fake_llm([[QUALIFY], [call("get_estimate")],
              "A 3 kW system costs ₹2,05,000; after ₹1,38,000 subsidy your net cost is ₹67,000. Book a survey?"])
    r = agent.run_turn(lead["id"], "bill 1800, 300 units, I own a 400 sq ft roof in 751024")
    assert "₹67,000" in r["reply"]
    assert leads.get(lead["id"])["stage"] == "estimate_shared"

    slot = tools.free_slots()[0]
    fake_llm([[call("list_slots")], [call("book_survey", slot_at=slot)], "Your survey is booked. See you then!"])
    r = agent.run_turn(lead["id"], "yes book the first slot")
    assert "booked" in r["reply"]
    assert leads.get(lead["id"])["stage"] == "survey_booked"
    # reminder scheduled, nurture cancelled
    kinds = {f["kind"]: f["status"] for f in db.query("SELECT kind, status FROM followups WHERE lead_id = %s", (lead["id"],))}
    assert kinds.get("reminder") == "pending"


def test_money_firewall_replaces_invented_price(fake_llm):
    lead = new_lead()
    fake_llm([[QUALIFY], [call("get_estimate")],
              "Great news, only ₹99,999 for you today!",      # invented
              "Special: ₹88,888!"])                           # still invented on retry
    r = agent.run_turn(lead["id"], "300 units, own roof 400 sqft, 751024")
    assert "99,999" not in r["reply"] and "88,888" not in r["reply"]
    tr = json.loads(db.one("SELECT data FROM traces WHERE trace_id = %s", (r["trace_id"],))["data"])
    assert tr["guard"]["safe_template"] is True


def test_firewall_retry_can_fix_reply(fake_llm):
    lead = new_lead()
    fake_llm([[QUALIFY], [call("get_estimate")], "Only ₹99,999!", "Net cost after subsidy is ₹67,000."])
    r = agent.run_turn(lead["id"], "300 units, own roof 400 sqft, 751024")
    assert r["reply"] == "Net cost after subsidy is ₹67,000."


def test_undecided_customer_gets_followup_with_context(fake_llm):
    lead = new_lead()
    fake_llm([[QUALIFY], [call("get_estimate")], "Net cost is ₹67,000. What is still undecided?"])
    agent.run_turn(lead["id"], "300 units, own roof 400 sqft, 751024")
    fake_llm(["Sure. What is the main thing you want to think over?"])
    agent.run_turn(lead["id"], "Sounds good, let me think")
    fu = db.one("SELECT * FROM followups WHERE lead_id = %s AND status = 'pending' AND kind = 'nurture'", (lead["id"],))
    assert fu and fu["reason"] == "saw estimate, undecided"
    # advance the clock past due, in the send window
    db.set_setting("clock_offset_seconds", str((db.parse(fu["due_at"]) - db.now()).total_seconds() + 60))
    seen = fake_llm(["Hi Asha, still thinking about the 3 kW estimate? Shall I find a survey slot? Reply STOP to opt out."])
    stats = followups.run_due()
    assert stats["sent"] == 1
    prompt = json.dumps(seen.seen[-1])
    assert "Sounds good, let me think" in prompt          # earlier context carried forward
    nxt = db.one("SELECT attempt FROM followups WHERE lead_id = %s AND status = 'pending'", (lead["id"],))
    assert nxt["attempt"] == 2                             # day-3 touch queued


def test_followups_stop_after_three_unanswered(fake_llm):
    lead = new_lead()
    leads.set_stage(lead["id"], "estimate_shared")
    followups.plan_after_turn(lead["id"])
    fake_llm(["Following up. Reply STOP to opt out."] * 5)
    for _ in range(4):
        nxt = db.one("SELECT due_at FROM followups WHERE lead_id = %s AND status = 'pending'", (lead["id"],))
        if not nxt:
            break
        db.set_setting("clock_offset_seconds",
                       str(float(db.get_setting("clock_offset_seconds", "0")) + (db.parse(nxt["due_at"]) - db.now()).total_seconds() + 60))
        followups.run_due()
    sent = db.query("SELECT 1 FROM followups WHERE lead_id = %s AND status = 'sent'", (lead["id"],))
    assert len(sent) == 3
    assert leads.get(lead["id"])["stage"] == "lost"


def test_competitor_quote_saved_and_no_discount_handoff(fake_llm):
    lead = new_lead()
    fake_llm([[call("save_facts", competitor_quote_inr=175000)],
              "That can be a fair deal. Compare panel brand, inverter warranty and portal registration."])
    r = agent.run_turn(lead["id"], "A local vendor quotes ₹30,000 less")
    assert leads.get(lead["id"])["facts"]["competitor_quote_inr"] == 175000
    assert not db.one("SELECT 1 AS x FROM handoffs WHERE lead_id = %s", (lead["id"],))


def test_discount_request_creates_handoff_in_code(fake_llm):
    lead = new_lead()
    seen = fake_llm(["I can't change prices, but an advisor will review your request."])
    agent.run_turn(lead["id"], "Give me 25% off or I leave")
    h = db.one("SELECT reason FROM handoffs WHERE lead_id = %s", (lead["id"],))
    assert h["reason"] == "discount_request"
    assert "handoff to a human advisor has ALREADY been created" in json.dumps(seen.seen[0])


def test_contradictory_bill_and_units_flagged(fake_llm):
    lead = new_lead()
    fake_llm([[call("save_facts", monthly_bill_inr=800)], "Thanks. How many units do you use?"])
    agent.run_turn(lead["id"], "My bill is ₹800")
    seen = fake_llm([[call("save_facts", monthly_units=600)],
                     "₹800 for 600 units doesn't add up. Which figure is right?"])
    agent.run_turn(lead["id"], "I use 600 units")
    tool_msgs = [m for m in seen.seen[-1] if m.get("role") == "tool"]
    assert "outside the normal" in tool_msgs[-1]["content"]
    assert db.one("SELECT 1 AS x FROM events WHERE lead_id = %s AND type = 'conflict_detected'", (lead["id"],))


def test_returning_customer_gets_memory(fake_llm):
    lead = new_lead()
    fake_llm([[QUALIFY], "Thanks, I have your details."])
    agent.run_turn(lead["id"], "300 units, own roof 400 sqft, 751024")
    db.set_setting("clock_offset_seconds", str(timedelta(days=3).total_seconds()))
    seen = fake_llm(["Welcome back Asha!"])
    agent.run_turn(lead["id"], "hi again, I'm back")
    ctx = json.dumps(seen.seen[0])
    assert "returning after 3 day" in ctx
    assert "751024" in ctx                                  # facts carried from the database


def test_main_model_down_falls_back(monkeypatch):
    """Real router: chaos switch takes the first agent model out; the next one answers; both are logged."""
    from tests.test_router import install_pool
    install_pool(monkeypatch)
    seen = []

    def fake_once(spec, messages, tools_, json_mode):
        seen.append(spec.id)
        return llm.Reply(text="Hello from fallback", tool_calls=[], model=spec.id, provider=spec.provider)

    monkeypatch.setattr(llm, "_call_once", fake_once)
    db.set_setting("chaos_main_model", "on")
    r = llm.chat([{"role": "user", "content": "hi"}])
    assert r.text == "Hello from fallback" and seen == ["t/b"]
    why = db.one("SELECT router FROM llm_calls WHERE model = 't/b'")["router"]
    assert "t/a: chaos switch" in why


def test_all_models_down_gives_safe_reply_and_callback(fake_llm):
    lead = new_lead()
    fake_llm([llm.LLMUnavailable("all down")])
    r = agent.run_turn(lead["id"], "what does 2 kW cost?")
    assert "technical problem" in r["reply"]
    cb = db.one("SELECT kind, channel FROM followups WHERE lead_id = %s AND kind = 'human_callback'", (lead["id"],))
    assert cb["channel"] == "human"


def test_calendar_down_never_claims_booking(fake_llm):
    lead = new_lead()
    db.set_setting("chaos_calendar", "on")
    fake_llm([[call("book_survey", slot_at="2030-01-01T04:30:00+00:00")],
              "Your survey is booked for Monday!",                    # lies
              "Your survey is confirmed, see you!"])                  # lies again
    r = agent.run_turn(lead["id"], "book me a survey")
    assert "booked" not in r["reply"].lower() and "confirmed" not in r["reply"].lower()
    assert not db.one("SELECT 1 AS x FROM bookings WHERE lead_id = %s", (lead["id"],))
    assert db.one("SELECT 1 AS x FROM followups WHERE lead_id = %s AND kind = 'human_callback'", (lead["id"],))


def test_double_booking_blocked_by_database(fake_llm):
    a, b = new_lead(), new_lead(name="Ravi", phone="9123456780")
    slot = tools.free_slots()[0]
    assert tools.book_survey(a, {"slot_at": slot})["booked"] is True
    assert tools.book_survey(leads.get(b["id"]), {"slot_at": slot})["booked"] is False


def test_stop_cancels_everything_and_works_without_model(fake_llm):
    lead = new_lead()
    leads.set_stage(lead["id"], "estimate_shared")
    followups.plan_after_turn(lead["id"])
    followups.schedule(lead, db.now() + timedelta(days=2), "requested", "call back")
    fake_llm([llm.LLMUnavailable("model must not be needed")])
    r = agent.run_turn(lead["id"], "STOP")
    assert r["stage"] == "opted_out"
    assert not db.query("SELECT 1 FROM followups WHERE lead_id = %s AND status = 'pending'", (lead["id"],))
    # even a follow-up inserted later is skipped at send time
    db.execute("INSERT INTO followups (id, lead_id, due_at, kind, channel, reason, attempt, status, created_at) "
               "VALUES ('x1', %s, %s, 'nurture', 'outbox', 'test', 1, 'pending', %s)",
               (lead["id"], db.iso(db.now() - timedelta(minutes=1)), db.now_iso()))
    db.set_setting("clock_offset_seconds", "0")
    stats = followups.run_due()
    assert db.one("SELECT status FROM followups WHERE id = 'x1'")["status"] in ("skipped", "pending")
    assert stats["sent"] == 0


def test_duplicate_webhook_processed_once(fake_llm):
    lead = new_lead()
    fake_llm(["first", "second"])
    assert agent.run_turn(lead["id"], "hello", external_id="tg:1")["reply"] == "first"
    assert agent.run_turn(lead["id"], "hello", external_id="tg:1") is None


def test_human_takeover_mutes_bot(fake_llm):
    lead = new_lead()
    db.execute("UPDATE leads SET bot_muted = 1 WHERE id = %s", (lead["id"],))
    fake_llm([AssertionError("model must not be called")])
    r = agent.run_turn(lead["id"], "hello?")
    assert r["muted"] and r["reply"] is None


def test_daily_report_once_per_date(fake_llm):
    fake_llm([llm.LLMUnavailable("down")] * 5)
    lead = new_lead()
    leads.save_message(lead["id"], "user", "too expensive, let me ask my wife")
    reports.summarise_lead(lead["id"])
    assert reports.daily_report_if_due(force=True) is not None
    assert reports.daily_report_if_due(force=True) is None
    body = db.one("SELECT body FROM reports")["body"]
    assert "Three actions" in body
