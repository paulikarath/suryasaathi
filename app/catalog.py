"""Reference data: products, subsidies, approved offers and the KB.

Prices are INVENTED DEMO DATA. Subsidy amounts: central PM Surya Ghar + Odisha state top-up as
published (SolarSquare Odisha guide, updated Nov 2026; same top-up in Tata Power's June 2025 release).
Confirm current terms with OREDA before relying on them. Change any of these with one row update.
"""
from __future__ import annotations

from pathlib import Path

from app import db

AS_OF = "2026-11-30"

PRODUCTS = [
    # sku, kw, name, price, panel, inverter, warranty
    ("SS-1KW", 1, "SuryaSaathi Home 1 kW", 75_000, "2 x 540 Wp mono-PERC (demo brand)", "1 kW on-grid string",
     "25-yr panel performance, 5-yr inverter, 5-yr workmanship"),
    ("SS-2KW", 2, "SuryaSaathi Home 2 kW", 145_000, "4 x 540 Wp mono-PERC (demo brand)", "2 kW on-grid string",
     "25-yr panel performance, 5-yr inverter, 5-yr workmanship"),
    ("SS-3KW", 3, "SuryaSaathi Home 3 kW", 205_000, "6 x 540 Wp mono-PERC (demo brand)", "3 kW on-grid string",
     "25-yr panel performance, 5-yr inverter, 5-yr workmanship"),
    ("SS-5KW", 5, "SuryaSaathi Home 5 kW", 320_000, "10 x 540 Wp mono-PERC (demo brand)", "5 kW on-grid string",
     "25-yr panel performance, 8-yr inverter, 5-yr workmanship"),
]

SUBSIDIES = [
    ("central", 1, 30_000), ("central", 2, 60_000), ("central", 3, 78_000),
    ("odisha_topup", 1, 25_000), ("odisha_topup", 2, 50_000), ("odisha_topup", 3, 60_000),
]
SUBSIDY_SOURCE = "SolarSquare Odisha guide (Nov 2026); Tata Power Odisha release (Jun 2025); confirm with OREDA"

OFFERS = [
    ("MONSOON-PREBOOK", "Rs 5,000 off for surveys booked before 31 Jan 2027 (demo offer)", 5_000, 2, "2027-01-31"),
]


def seed_catalog() -> None:
    for sku, kw, name, price, panel, inv, war in PRODUCTS:
        db.execute("INSERT INTO products (sku, kw, name, price, panel, inverter, warranty, active, as_of) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s) ON CONFLICT (sku) DO NOTHING",
                   (sku, kw, name, price, panel, inv, war, AS_OF))
    for scheme, kw_min, amount in SUBSIDIES:
        db.execute("INSERT INTO subsidies (scheme, kw_min, amount, source, as_of) VALUES (%s,%s,%s,%s,%s) "
                   "ON CONFLICT (scheme, kw_min) DO NOTHING", (scheme, kw_min, amount, SUBSIDY_SOURCE, AS_OF))
    for code, desc, amount, min_kw, until in OFFERS:
        db.execute("INSERT INTO offers (code, description, amount, min_kw, valid_until) VALUES (%s,%s,%s,%s,%s) "
                   "ON CONFLICT (code) DO NOTHING", (code, desc, amount, min_kw, until))


def load_kb(embed: bool = False) -> int:
    """Split kb/*.md into chunks on '## ' headings. Retrieval is BM25 (app/retrieval.py): no embeddings."""
    kb_dir = Path(__file__).resolve().parent.parent / "kb"
    chunks = []
    for path in sorted(kb_dir.glob("*.md")):
        for part in path.read_text().split("\n## ")[1:]:
            title, _, body = part.partition("\n")
            chunks.append((path.stem, f"{title.strip()}: {' '.join(body.split())}"))
    db.execute("DELETE FROM kb_chunks")
    for i, (src, text) in enumerate(chunks):
        db.execute("INSERT INTO kb_chunks (id, source, text, embedding) VALUES (%s,%s,%s,NULL)", (f"kb{i:03d}", src, text))
    return len(chunks)
