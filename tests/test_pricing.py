import pytest

from app import pricing
from app.catalog import SUBSIDIES

SUBS = [{"scheme": s, "kw_min": k, "amount": a} for s, k, a in SUBSIDIES]
SIZES = [1, 2, 3, 5]


@pytest.mark.parametrize("units,roof,expected", [
    (150, 500, 2),    # needs 1.5 kW -> smallest size covering it
    (300, 500, 3),
    (450, 1000, 5),
    (450, 250, 2),    # roof fits only 2 kW -> biggest that fits
    (90, 120, 1),
    (300, None, 3),   # roof unknown -> consumption decides
])
def test_recommend_kw(units, roof, expected):
    assert pricing.recommend_kw(units, roof, SIZES) == expected


def test_recommend_kw_roof_too_small():
    assert pricing.recommend_kw(300, 80, SIZES) is None


@pytest.mark.parametrize("kw,central,state", [(1, 30_000, 25_000), (2, 60_000, 50_000), (3, 78_000, 60_000),
                                              (5, 78_000, 60_000)])
def test_subsidy_slabs_match_published_table(kw, central, state):
    s = pricing.subsidy_for(kw, SUBS)
    assert s == {"central": central, "odisha_topup": state}


def test_estimate_2kw():
    product = {"sku": "SS-2KW", "kw": 2, "name": "2 kW", "price": 145_000}
    e = pricing.estimate(product, SUBS, monthly_units=250)
    assert e.total_subsidy == 110_000
    assert e.net_cost == 35_000
    assert e.upfront_payment == 145_000          # subsidy comes later
    assert e.monthly_generation_units == 200
    assert e.monthly_savings == 1_200            # min(200, 250) * Rs 6
    assert e.payback_years == round(35_000 / 14_400, 1)


def test_bill_units_conflict():
    assert pricing.check_bill_units(800, 600) is not None      # Rs 1.33/unit: impossible
    assert pricing.check_bill_units(3000, 450) is None          # Rs 6.7/unit: plausible
    assert pricing.check_bill_units(None, 600) is None


def test_offer_respects_min_kw():
    offer = {"amount": 5_000, "min_kw": 2}
    assert pricing.apply_offer(75_000, 1, offer) == 75_000
    assert pricing.apply_offer(145_000, 2, offer) == 140_000


def test_odisha_pincode():
    assert pricing.is_odisha_pincode("751024")
    assert pricing.is_odisha_pincode("769008")
    assert not pricing.is_odisha_pincode("560001")


def test_score_rewards_complete_hot_lead():
    hot = {"monthly_units": 400, "roof_owner": True, "roof_area_sqft": 400, "pincode": "751024",
           "timeline": "this month", "payment_preference": "cash"}
    assert pricing.lead_score(hot) == 100
    assert pricing.lead_score(dict(hot, existing_subsidy_claim=True)) == 70
