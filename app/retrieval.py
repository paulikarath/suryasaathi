"""BM25 keyword retrieval over the knowledge base, in pure Python: no embedding API, no quota, no cost.

Why not embeddings: the KB is ~20 short policy chunks written in plain words, and customers ask about
the same words (subsidy, monsoon, warranty, net meter). BM25 handles that well, runs in microseconds,
and works when every model provider is down. A small synonym map covers Hinglish and common variants.
Prices never come from here: they come from SQL.
"""
from __future__ import annotations

import math
import re
from collections import Counter

SYNONYMS = {
    "rain": "monsoon", "rainy": "monsoon", "cloudy": "monsoon", "clouds": "monsoon", "barish": "monsoon",
    "baarish": "monsoon", "badal": "monsoon",
    "emi": "loan", "finance": "loan", "financing": "loan", "installment": "loan", "instalment": "loan",
    "guarantee": "warranty", "guaranty": "warranty",
    "clean": "maintenance", "cleaning": "maintenance", "dust": "maintenance", "service": "maintenance",
    "powercut": "power", "outage": "power", "blackout": "power", "light": "power",
    "flat": "apartment", "society": "apartment",
    "rented": "renter", "rent": "renter", "tenant": "renter", "landlord": "renter",
    "paperwork": "subsidy", "portal": "subsidy", "documents": "subsidy", "yojana": "subsidy",
    "competitor": "comparing", "vendor": "comparing", "installer": "comparing", "local": "comparing",
    "shade": "shadow", "shady": "shadow", "tree": "shadow", "space": "roof", "area": "roof",
    "netmeter": "net", "metering": "net", "export": "net", "grid": "net",
}
STOP = set("the a an is are was be to of and or in on for with my me i you your it this that do does can "
           "how what when will would should we our at by from as about any have has get".split())


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for w in words:
        if w in STOP or len(w) < 2:
            continue
        w = SYNONYMS.get(w, w)
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]  # crude plural folding: panels -> panel
        out.append(w)
    return out


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.4, b: float = 0.75):
        self.docs = [tokenize(d) for d in docs]
        self.k1, self.b = k1, b
        self.avgdl = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in self.docs]

    def scores(self, query: str) -> list[float]:
        q = tokenize(query)
        out = []
        for tf, d in zip(self.tf, self.docs):
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl))
            out.append(s)
        return out

    def top(self, query: str, k: int = 3) -> list[tuple[int, float]]:
        ranked = sorted(enumerate(self.scores(query)), key=lambda x: -x[1])
        return [(i, s) for i, s in ranked[:k] if s > 0]
