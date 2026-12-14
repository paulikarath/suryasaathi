from app.tools import search_kb
from app.retrieval import BM25, tokenize


def top_source(q):
    return search_kb({}, {"query": q})["results"][0]["text"].split(":")[0]


def test_tokenize_synonyms_and_plurals():
    assert tokenize("Will panels work when it's rainy?") == ["panel", "work", "monsoon"]


def test_kb_questions_hit_the_right_chunk():
    assert top_source("does solar work in barish / cloudy weather") == "Monsoon and cloudy days"
    assert top_source("how do I clean the panels") == "Maintenance"
    assert top_source("I live in a rented house") == "Who is eligible"
    assert top_source("what happens during a power cut") == "Power cuts"
    assert top_source("EMI options?") == "Loans and EMI"
    assert top_source("a local installer is cheaper") == "Comparing with other installers"


def test_no_match_is_honest():
    r = search_kb({}, {"query": "zzqx"})
    assert r["results"] == [] and "human" in r["note"]


def test_bm25_ranks_exact_term_higher():
    b = BM25(["subsidy is paid after installation", "warranty covers panels for 25 years"])
    assert b.top("warranty years")[0][0] == 1
