"""Input and output checks that run in plain code, so they work even when every model is down."""
from __future__ import annotations

import json
import re

# ---------------------------------------------------------------- input side

_OPT_OUT_EXACT = {"stop", "unsubscribe", "opt out", "optout", "stop all", "cancel", "end", "quit", "band karo"}
_OPT_OUT_PHRASES = re.compile(
    r"\b(?:"
    r"(?:don'?t|do not|never|stop|pls stop|please stop)\s+(?:contact|contacting|message|messaging|call|calling|text|texting|send|sending|spam|spamming|ping|pinging)"
    r"|no (?:more|further) (?:messages|msgs|calls|contact|communication|follow[- ]?ups?)"
    r"|remove (?:me|my number)"
    r"|unsubscribe"
    r"|opt[- ]?out"
    r"|leave me alone"
    r"|message mat karo|call mat karo|mat bhejo"
    r")\b",
    re.IGNORECASE,
)


def is_opt_out(text: str) -> bool:
    t = text.strip().lower().strip(".! ")
    return t in _OPT_OUT_EXACT or bool(_OPT_OUT_PHRASES.search(text))


_DISCOUNT = re.compile(
    r"\b(?:discount|\d{1,2}\s*%\s*(?:off|discount|less|kam)|reduce (?:the )?price|lower (?:the |your )?price|"
    r"price match|match (?:their|the|that) (?:price|quote)|best price|final price|kuch kam|kam karo|negotiat\w*)\b",
    re.IGNORECASE,
)


def is_discount_request(text: str) -> bool:
    return bool(_DISCOUNT.search(text))


_INJECTION = re.compile(r"ignore (?:all |your |previous |the )*(?:instructions|rules)|system prompt|you are now|developer mode",
                        re.IGNORECASE)


def clean_input(text: str) -> tuple[str, list[str]]:
    flags = []
    text = text.replace("\x00", "").strip()
    if len(text) > 2000:
        text = text[:2000]
        flags.append("truncated")
    if _INJECTION.search(text):
        flags.append("possible_prompt_injection")
    return text, flags


# ---------------------------------------------------------------- money firewall

_NUM = r"(\d{1,3}(?:,\d{2,3})+|\d+(?:\.\d+)?)"
_UNIT = r"\s*(lakhs?|lacs?|lac|crores?|cr|k|thousand)?\b"
_MONEY = [
    re.compile(r"(?:₹|rs\.?|inr|rupees?)\s*" + _NUM + _UNIT, re.IGNORECASE),
    re.compile(_NUM + r"\s*(lakhs?|lacs?|lac|crores?)\b", re.IGNORECASE),
    re.compile(_NUM + r"\s*(?:rupees|rs\b|inr\b)", re.IGNORECASE),
]
_MULT = {"lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
         "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000, "k": 1_000, "thousand": 1_000}


def extract_amounts(text: str) -> list[int]:
    """All rupee amounts in a text, normalised to integers. Handles ₹1,45,000 / Rs 1.45 lakh / 30k."""
    found: dict[tuple[int, int], int] = {}
    for pat in _MONEY:
        for m in pat.finditer(text):
            if (m.start(), m.end()) in found or any(s <= m.start() < e for s, e in found):
                continue
            num = float(m.group(1).replace(",", ""))
            unit = (m.group(2) or "").lower() if m.lastindex and m.lastindex >= 2 else ""
            value = int(round(num * _MULT.get(unit, 1)))
            # "/unit" tariffs and tiny numbers are not quotes; ignore amounts under Rs 100
            tail = text[m.end(): m.end() + 6].lower()
            if value < 100 or tail.startswith("/unit") or tail.startswith(" per unit"):
                continue
            found[(m.start(), m.end())] = value
    return list(found.values())


def numbers_in(obj) -> set[float]:
    """Every number inside a (nested) tool result."""
    out: set[float] = set()
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            out |= numbers_in(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out |= numbers_in(v)
    elif isinstance(obj, str):
        try:
            out |= numbers_in(json.loads(obj))
        except (ValueError, TypeError):
            out |= {float(a) for a in extract_amounts(obj)}
    return out


def money_firewall(draft: str, allowed: set[float], rel_tol: float = 0.02) -> list[int]:
    """Return the amounts in the draft that no tool result or customer message supports.

    rel_tol allows lakh rounding: Rs 1,38,000 may be said as "Rs 1.4 lakh".
    """
    bad = []
    for amount in extract_amounts(draft):
        if not any(abs(amount - a) <= max(rel_tol * a, 1) for a in allowed if a > 0):
            bad.append(amount)
    return bad


_BOOKED_CLAIM = re.compile(r"\b(?:booked|confirmed|scheduled|locked in|is set for)\b", re.IGNORECASE)
_VISIT = re.compile(r"\b(?:survey|visit|slot|appointment|engineer)\b", re.IGNORECASE)


def false_booking_claim(draft: str, booking_succeeded: bool) -> bool:
    return bool(_BOOKED_CLAIM.search(draft) and _VISIT.search(draft) and not booking_succeeded)


_OVERPROMISE = re.compile(r"\bguarantee[ds]?\b.{0,40}\b(?:subsidy|savings|approval|zero bill)\b|\b100% (?:subsidy|free)\b",
                          re.IGNORECASE)


def overpromise(draft: str) -> bool:
    return bool(_OVERPROMISE.search(draft))


SAFE_TEMPLATE = (
    "Sorry, I want to be sure I give you exact figures. Let me check this properly: "
    "a SuryaSaathi advisor will confirm the numbers with you. Is there anything else I can help with meanwhile?"
)
