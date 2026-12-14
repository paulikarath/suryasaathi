"""Pure pricing functions. No I/O, no model: every rupee the agent quotes starts here.

Inputs are plain rows (from the products/subsidies tables), so a price or subsidy change
is a database edit, never a code or prompt edit.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

UNITS_PER_KW_MONTH = 100      # assumption: 1 kW makes ~100 units/month in Odisha (yearly average)
SQFT_PER_KW = 100             # shadow-free roof needed per kW
DEMO_TARIFF_PER_UNIT = 6.0    # assumption: average marginal residential tariff, INR/unit
PLAUSIBLE_RATE = (3.0, 10.0)  # INR/unit range a real domestic bill falls in (incl. fixed charges)


def recommend_kw(monthly_units: float, roof_sqft: float | None, sizes: list[float]) -> float | None:
    """Smallest catalogue size that covers consumption and fits the roof.

    If nothing covers consumption, the biggest size that fits. None if nothing fits.
    """
    need = monthly_units / UNITS_PER_KW_MONTH
    candidates = sorted(sizes)
    if roof_sqft is not None:
        fits = roof_sqft // SQFT_PER_KW
        candidates = [s for s in candidates if s <= fits]
    if not candidates:
        return None
    return next((s for s in candidates if s >= need), candidates[-1])


def subsidy_for(kw: float, subsidy_rows: list[dict]) -> dict[str, int]:
    """Per scheme, the amount of the largest slab whose kw_min <= kw."""
    out: dict[str, int] = {}
    for scheme in sorted({r["scheme"] for r in subsidy_rows}):
        slabs = sorted((r for r in subsidy_rows if r["scheme"] == scheme), key=lambda r: r["kw_min"])
        applicable = [r for r in slabs if r["kw_min"] <= kw]
        out[scheme] = int(applicable[-1]["amount"]) if applicable else 0
    return out


def units_from_bill(monthly_bill: float) -> float:
    return monthly_bill / DEMO_TARIFF_PER_UNIT


def check_bill_units(monthly_bill: float | None, monthly_units: float | None) -> str | None:
    """Return a human-readable conflict if bill and units cannot both be true."""
    if not monthly_bill or not monthly_units:
        return None
    rate = monthly_bill / monthly_units
    lo, hi = PLAUSIBLE_RATE
    if rate < lo or rate > hi:
        return (f"bill of Rs {int(monthly_bill)} and {int(monthly_units)} units imply Rs {rate:.2f}/unit, "
                f"outside the normal Rs {lo:.0f}-{hi:.0f}/unit range; ask which figure is right")
    return None


@dataclass
class Estimate:
    kw: float
    sku: str
    product_name: str
    price: int
    central_subsidy: int
    state_subsidy: int
    total_subsidy: int
    net_cost: int
    monthly_generation_units: int
    yearly_generation_units: int
    monthly_savings: int
    payback_years: float
    upfront_payment: int  # customer pays full price first; subsidy is credited after installation

    def as_dict(self) -> dict:
        return asdict(self)


def estimate(product: dict, subsidy_rows: list[dict], monthly_units: float) -> Estimate:
    kw = float(product["kw"])
    subs = subsidy_for(kw, subsidy_rows)
    central = subs.get("central", 0)
    state = subs.get("odisha_topup", 0)
    total = central + state
    price = int(product["price"])
    net = max(price - total, 0)
    gen_month = int(kw * UNITS_PER_KW_MONTH)
    saved_units = min(gen_month, monthly_units)
    savings = int(round(saved_units * DEMO_TARIFF_PER_UNIT))
    payback = round(net / (savings * 12), 1) if savings > 0 else float("inf")
    return Estimate(
        kw=kw, sku=product["sku"], product_name=product["name"], price=price,
        central_subsidy=central, state_subsidy=state, total_subsidy=total, net_cost=net,
        monthly_generation_units=gen_month, yearly_generation_units=gen_month * 12,
        monthly_savings=savings, payback_years=payback, upfront_payment=price,
    )


def apply_offer(price: int, kw: float, offer: dict | None) -> int:
    """Approved offers only. A discount the model invents never reaches this function."""
    if not offer or kw < float(offer.get("min_kw", 0)):
        return price
    return max(price - int(offer["amount"]), 0)


def is_odisha_pincode(pincode: str) -> bool:
    return pincode.isdigit() and len(pincode) == 6 and 751 <= int(pincode[:3]) <= 770


def lead_score(facts: dict) -> int:
    """0-100 qualification score from collected facts. Transparent rules, not a model."""
    s = 0
    units = facts.get("monthly_units") or (units_from_bill(facts["monthly_bill_inr"]) if facts.get("monthly_bill_inr") else 0)
    if units >= 300:
        s += 30
    elif units >= 150:
        s += 20
    elif units > 0:
        s += 8
    if facts.get("roof_owner") is True:
        s += 20
    if (facts.get("roof_area_sqft") or 0) >= 100:
        s += 10
    if facts.get("pincode") and is_odisha_pincode(str(facts["pincode"])):
        s += 10
    timeline = str(facts.get("timeline") or "").lower()
    if any(k in timeline for k in ("now", "month", "asap", "week", "immediately")):
        s += 20
    elif timeline:
        s += 8
    if facts.get("payment_preference") in ("cash", "loan"):
        s += 10
    if facts.get("existing_subsidy_claim") is True:
        s -= 30  # already claimed once: subsidy not available again
    return max(0, min(100, s))
