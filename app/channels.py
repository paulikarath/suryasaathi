"""Channel adapters. Adding a channel = one adapter that calls agent.run_turn and one send() branch."""
from __future__ import annotations

import httpx

from app import config, db


def telegram_send(chat_id: str, text: str) -> bool:
    if not config.TELEGRAM_BOT_TOKEN:
        return False
    try:
        r = httpx.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                       json={"chat_id": chat_id, "text": text[:4000]}, timeout=10)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def send(lead: dict, text: str, channel: str | None = None) -> str:
    """Deliver an outbound (follow-up) message. Returns the channel actually used."""
    channel = channel or lead["channel"]
    if channel == "telegram" and telegram_send(lead["channel_id"], text):
        return "telegram"
    # Web leads (and any failed delivery) land in the outbox, shown on the chat page and dashboard.
    # Email is simulated here: no unsolicited messages to real people from a prototype.
    db.execute("INSERT INTO outbox (id, lead_id, channel, text, created_at) VALUES (%s,%s,%s,%s,%s)",
               (db.new_id(), lead["id"], channel, text, db.now_iso()))
    return "outbox"


def notify_manager(text: str) -> bool:
    if config.MANAGER_TELEGRAM_CHAT_ID:
        return telegram_send(config.MANAGER_TELEGRAM_CHAT_ID, text)
    return False
