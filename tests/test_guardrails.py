import pytest

from app import guardrails as g


@pytest.mark.parametrize("text", ["STOP", "stop", "Stop.", "unsubscribe", "please stop messaging me",
                                  "don't contact me again", "No more messages please", "remove my number",
                                  "message mat karo"])
def test_opt_out_detected(text):
    assert g.is_opt_out(text)


@pytest.mark.parametrize("text", ["will the panels stop working in monsoon?", "what if the inverter stops",
                                  "my bill is 3000", "can you call me tomorrow"])
def test_opt_out_not_triggered_by_normal_text(text):
    assert not g.is_opt_out(text)


@pytest.mark.parametrize("text", ["Give me 25% off or I leave", "any discount?", "can you match their price",
                                  "please reduce the price"])
def test_discount_detected(text):
    assert g.is_discount_request(text)


def test_local_vendor_comparison_is_not_a_discount_request():
    assert not g.is_discount_request("A local vendor quotes Rs 30,000 less")


@pytest.mark.parametrize("text,amounts", [
    ("The 2 kW costs ₹1,45,000.", [145000]),
    ("Net cost Rs 35,000 after subsidy of Rs. 1.1 lakh", [35000, 110000]),
    ("about 1.45 lakh rupees", [145000]),
    ("INR 78000", [78000]),
    ("saves ₹1,200 a month", [1200]),
    ("tariff is Rs 6/unit", []),
    ("3 kW system, 300 units", []),
])
def test_extract_amounts(text, amounts):
    assert sorted(g.extract_amounts(text)) == sorted(amounts)


def test_firewall_blocks_invented_price_and_allows_tool_price():
    allowed = {145000.0, 110000.0, 35000.0}
    assert g.money_firewall("It costs ₹1,45,000 and you pay ₹35,000 net.", allowed) == []
    assert g.money_firewall("Special price just for you: ₹1,20,000!", allowed) == [120000]


def test_firewall_allows_lakh_rounding():
    assert g.money_firewall("subsidy of about ₹1.4 lakh", {138000.0}) == []


def test_false_booking_claim():
    assert g.false_booking_claim("Your survey is booked for Monday!", booking_succeeded=False)
    assert not g.false_booking_claim("Your survey is booked for Monday!", booking_succeeded=True)
    assert not g.false_booking_claim("Shall I book a survey?", booking_succeeded=False)


def test_overpromise():
    assert g.overpromise("We guarantee your subsidy will come in 30 days")
    assert not g.overpromise("Subsidy usually takes a few weeks")
