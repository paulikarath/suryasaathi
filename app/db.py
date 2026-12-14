"""Tiny database layer over Postgres (psycopg) or SQLite.

Write SQL once with %s placeholders; for SQLite they are rewritten to ?.
Every call opens a short connection and commits: simple, and plenty fast for a prototype.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from app import config

def is_sqlite(url: str | None = None) -> bool:
    """Checked on every call, so evals can switch config.DATABASE_URL to a throwaway SQLite file
    while the app's real database is Postgres."""
    return (url or config.DATABASE_URL).startswith("sqlite")


@contextmanager
def _conn(url: str | None = None) -> Iterator[Any]:
    url = url or config.DATABASE_URL
    if is_sqlite(url):
        con = sqlite3.connect(url.replace("sqlite:///", "", 1), timeout=10, check_same_thread=False)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except sqlite3.IntegrityError as e:
            con.rollback()
            raise IntegrityError(str(e)) from e
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
    else:
        import psycopg
        from psycopg.rows import dict_row

        # prepare_threshold=None: Supabase's transaction pooler does not support prepared statements.
        con = psycopg.connect(url, row_factory=dict_row, prepare_threshold=None)
        try:
            yield con
            con.commit()
        except psycopg.errors.UniqueViolation as e:
            con.rollback()
            raise IntegrityError(str(e)) from e
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def _sql(sql: str, url: str | None = None) -> str:
    return sql.replace("%s", "?") if is_sqlite(url) else sql


def query(sql: str, params: tuple | list = (), url: str | None = None) -> list[dict]:
    with _conn(url) as con:
        cur = con.execute(_sql(sql, url), tuple(params))
        rows = cur.fetchall() if cur.description else []
        return [dict(r) for r in rows]


def one(sql: str, params: tuple | list = (), url: str | None = None) -> dict | None:
    rows = query(sql, params, url)
    return rows[0] if rows else None


def execute(sql: str, params: tuple | list = (), url: str | None = None) -> int:
    with _conn(url) as con:
        cur = con.execute(_sql(sql, url), tuple(params))
        return cur.rowcount


def init_db(url: str | None = None) -> None:
    script = (Path(__file__).resolve().parent.parent / "schema.sql").read_text()
    # Drop comment lines first (comments may contain ';'), then split into statements.
    code = "\n".join(line.split("--", 1)[0] for line in script.splitlines())
    statements = [s.strip() for s in code.split(";") if s.strip()]
    with _conn(url) as con:
        if is_sqlite(url):
            con.execute("PRAGMA journal_mode=WAL")
        for stmt in statements:
            con.execute(stmt)


def reset_db() -> None:
    tables = ["quota_usage", "outbox", "flagged", "eval_runs", "reports", "dispositions", "kb_chunks", "events",
              "traces", "llm_calls", "handoffs", "followups", "bookings", "offers", "subsidies",
              "products", "messages", "leads", "settings"]
    with _conn() as con:
        for t in tables:
            con.execute(f"DROP TABLE IF EXISTS {t}")
    init_db()


# --- helpers ----------------------------------------------------------------

def new_id() -> str:
    return uuid.uuid4().hex[:12]


def iso(dt: datetime, precise: bool = False) -> str:
    dt = dt.astimezone(timezone.utc)
    return (dt if precise else dt.replace(microsecond=0)).isoformat()


def parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def get_setting(key: str, default: str = "", url: str | None = None) -> str:
    try:
        row = one("SELECT value FROM settings WHERE key = %s", (key,), url)
    except Exception:
        return default
    return row["value"] if row else default


def set_setting(key: str, value: str, url: str | None = None) -> None:
    execute(
        "INSERT INTO settings (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value), url,
    )


def now() -> datetime:
    """Current UTC time plus the demo-clock offset (lets a demo skip a day in a minute)."""
    offset = float(get_setting("clock_offset_seconds", "0") or 0)
    return datetime.now(timezone.utc) + timedelta(seconds=offset)


def now_iso(precise: bool = False) -> str:
    return iso(now(), precise)


def log_event(lead_id: str | None, type_: str, data: dict | None = None) -> None:
    execute(
        "INSERT INTO events (id, lead_id, type, data, created_at) VALUES (%s, %s, %s, %s, %s)",
        (new_id(), lead_id, type_, json.dumps(data or {}), now_iso()),
    )
