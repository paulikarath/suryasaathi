"""Response cache for evaluations, so a re-run spends no free quota on calls it has already made.

Off in production (LLM_CACHE empty). evals/run.py turns it on with a local SQLite file. The key is the
exact request (model or role, messages, tools, json flag): change the prompt and the cache misses, so a
fix is always tested against fresh model output, while unchanged cases replay for free.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict

from app import config


def _con():
    con = sqlite3.connect(config.LLM_CACHE)
    con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    return con


def key(route: str, messages, tools, json_mode: bool) -> str | None:
    if not config.LLM_CACHE:
        return None
    blob = json.dumps([route, messages, tools, json_mode], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def get(k: str | None) -> dict | None:
    if not k:
        return None
    con = _con()
    try:
        row = con.execute("SELECT v FROM cache WHERE k = ?", (k,)).fetchone()
        return json.loads(row[0]) if row else None
    finally:
        con.close()


def put(k: str | None, reply) -> None:
    if not k:
        return
    con = _con()
    try:
        con.execute("INSERT OR REPLACE INTO cache (k, v) VALUES (?, ?)", (k, json.dumps(asdict(reply), default=str)))
        con.commit()
    finally:
        con.close()
