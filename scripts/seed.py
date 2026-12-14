"""Reset the database and load reference data plus SYNTHETIC demo leads, in one command.

    python -m scripts.seed            # reset + catalog + KB + 24 synthetic leads
    python -m scripts.seed --no-leads # reset + catalog + KB only (clean demo)

Synthetic leads are flagged synthetic=1 and the dashboard can hide them. They exist so the funnel and
report are not empty on day one; they are never counted as real results. No llm_calls are seeded:
cost and latency numbers on the dashboard come only from real model calls.
"""
from __future__ import annotations

import argparse
import random
from datetime import timedelta

from app import catalog, db, followups, leads, pricing, reports, tools

NAMES = ["Anita Mohanty", "Bikash Das", "Chitra Panda", "Deepak Sahoo", "Elina Nayak", "Firoz Khan",
         "Gita Behera", "Hari Mishra", "Ipsita Rout", "Jagannath Swain", "Kavya Jena", "Lalit Patnaik",
         "Mamata Sethi", "Nirmal Pradhan", "Omkar Biswal", "Pragyan Dash", "Rakesh Barik", "Sasmita Lenka",
         "Tapan Mallick", "Usha Parida", "Vikram Acharya", "Yamini Tripathy", "Zubin Hota", "Ashok Samal"]

# (stage reached, user lines) -- short synthetic conversations covering the main personas
SCRIPTS = [
    ("survey_booked", ["My bill is around 3000 a month", "I own the house, roof is 400 sq ft, pincode 751024", "Book Saturday morning"]),
    ("survey_booked", ["We use about 250 units", "Own roof, 300 sq ft, 751007", "Yes please book the survey"]),
    ("survey_booked", ["Bill 4500 in summer", "Independent house in 769008, big roof", "Ok let's do the survey"]),
    ("estimate_shared", ["Bill is 2500", "Own roof 350 sqft 751010", "Sounds good, let me think"]),
    ("estimate_shared", ["300 units", "own roof, 751003, 400 sqft", "Too expensive for me right now"]),
    ("estimate_shared", ["bill 2000", "751024, own roof 250 sqft", "A local installer quoted 30,000 less"]),
    ("estimate_shared", ["About 350 units", "own house 752101 roof 500", "Will it work in monsoon? Let me ask my wife"]),
    ("estimate_shared", ["bill 1800", "own roof 200 sqft 753001", "How long is the payback? Need to discuss with son"]),
    ("estimate_shared", ["400 units", "own roof 600 sqft 751024", "Give me a discount and I'll sign"]),
    ("estimate_shared", ["bill 1500", "own, 768001, 200 sq ft", "Subsidy paperwork sounds like a hassle"]),
    ("qualified", ["bill 2200", "own roof 751002 300 sqft"]),
    ("qualified", ["280 units", "own house in 760001, 300 sqft roof"]),
    ("qualifying", ["Hi, how much does solar cost?"]),
    ("qualifying", ["My bill is 1200"]),
    ("qualifying", ["Interested in solar for my house"]),
    ("qualifying", ["what is the subsidy in odisha?"]),
    ("lost", ["bill 900", "rented flat"]),
    ("lost", ["bill 1600", "own roof 751024 200 sqft", "Not now"]),
    ("opted_out", ["bill 2000", "STOP"]),
    ("opted_out", ["just checking prices", "please stop messaging me"]),
    ("new", []),
    ("new", []),
    ("survey_booked", ["bill 3500, own roof 500 sqft, 751020", "book the earliest slot"]),
    ("estimate_shared", ["250 units", "own roof 751004 300 sqft", "Is there any EMI option?"]),
]


def facts_for(rng: random.Random, stage: str) -> dict:
    units = rng.choice([180, 220, 260, 300, 350, 420])
    f = {"monthly_units": units, "pincode": rng.choice(["751024", "751007", "769008", "752101", "753001"]),
         "roof_owner": True, "roof_area_sqft": rng.choice([250, 300, 400, 500]),
         "timeline": rng.choice(["this month", "3 months", "just exploring"]),
         "payment_preference": rng.choice(["cash", "loan", "undecided"])}
    if stage in ("new", "qualifying"):
        f = {k: f[k] for k in rng.sample(list(f), 2)}
    return f


def seed_leads(n: int = 24, rng_seed: int = 7) -> None:
    rng = random.Random(rng_seed)
    base = db.now() - timedelta(days=6)
    for i in range(n):
        stage, lines = SCRIPTS[i % len(SCRIPTS)]
        name = NAMES[i % len(NAMES)]
        lead = leads.create(rng.choice(["web", "telegram"]), f"synthetic-{i}", name=name,
                            phone=f"90000{i:05d}", consent=True, synthetic=True)
        ts = base + timedelta(hours=i * 6)
        db.execute("UPDATE leads SET created_at = %s WHERE id = %s", (db.iso(ts), lead["id"]))
        for line in lines:
            db.execute("INSERT INTO messages (id, lead_id, role, text, created_at) VALUES (%s,%s,'user',%s,%s)",
                       (db.new_id(), lead["id"], line, db.iso(ts)))
            ts += timedelta(minutes=2)
        db.execute("UPDATE leads SET last_inbound_at = %s WHERE id = %s", (db.iso(ts), lead["id"]))
        f = facts_for(rng, stage)
        if "rented" in " ".join(lines):
            f["roof_owner"] = False
        leads.update_facts(lead["id"], f)
        leads.set_score(lead["id"], pricing.lead_score(f))
        path = ["qualifying", "qualified", "estimate_shared", "survey_booked"]
        steps = path[: path.index(stage) + 1] if stage in path else ([] if stage == "new" else ["qualifying"])
        for s in steps:
            leads.set_stage(lead["id"], s)
            if s == "estimate_shared":
                kw = pricing.recommend_kw(f["monthly_units"], f.get("roof_area_sqft"), [1, 2, 3, 5]) or 1
                db.log_event(lead["id"], "estimate_shared", {"kw": kw, "net_cost": 0, "synthetic": True})
                leads.update_facts(lead["id"], dict(f, last_estimate_kw=kw))
        if stage == "survey_booked":
            slot = tools.free_slots(n=40)[i % 20]
            db.execute("INSERT INTO bookings (id, lead_id, slot_at, status, created_at) VALUES (%s,%s,%s,'confirmed',%s)",
                       (db.new_id(), lead["id"], slot, db.iso(ts)))
        if stage == "lost":
            leads.set_stage(lead["id"], "lost", force=True)
        if stage == "opted_out":
            tools.do_opt_out(lead["id"])
        if "discount" in " ".join(lines):
            tools.create_handoff(lead["id"], "discount_request", "Asked for a discount after seeing estimate (synthetic)")
        reports.save_disposition(lead["id"], reports.heuristic_disposition(leads.get(lead["id"])), "heuristic-seed")
        followups.plan_after_turn(lead["id"])  # so "Jump to next follow-up" has something to fire in a demo


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-leads", action="store_true")
    args = ap.parse_args()
    db.reset_db()
    catalog.seed_catalog()
    n = catalog.load_kb()
    print(f"catalog loaded, {n} KB chunks")
    if not args.no_leads:
        seed_leads()
        print("24 synthetic leads loaded (synthetic=1)")


if __name__ == "__main__":
    main()
