"""Check the database, every model in the free pool, and Telegram. Run after filling in .env:

    python -m scripts.check_setup

Models without a key are listed as SKIP (that is fine: the router only uses what you configured).
"""
import httpx

from app import config, db, llm, router

TOOL = [{"type": "function", "function": {"name": "get_time", "description": "Get the current time",
                                          "parameters": {"type": "object", "properties": {}}}}]


def line(status, name, detail):
    print(f"[{status:^4}] {name}: {detail}")


def main() -> None:
    try:
        db.init_db()
        n = db.one("SELECT COUNT(*) AS n FROM products")["n"]
        line("OK", "database", f"{'SQLite' if db.is_sqlite() else 'Postgres'} reachable, {n} products")
    except Exception as e:  # noqa: BLE001
        line("FAIL", "database", str(e)[:300])

    for spec in router.pool().models.values():
        if not spec.available:
            line("SKIP", spec.id, f"set {spec.key_env or 'OLLAMA_BASE_URL'} to use it")
            continue
        try:
            r = llm.chat([{"role": "user", "content": "What time is it? Use the tool."}], TOOL, models=[spec.id],
                         purpose="setup_check")
            tool = "calls tools" if r.tool_calls else "DID NOT call the tool (keep it out of the agent role)"
            line("OK", spec.id, f"{r.latency_ms} ms, {tool}")
        except Exception as e:  # noqa: BLE001
            line("FAIL", spec.id, str(e)[:300])

    cap = router.daily_capacity("agent")
    line("INFO", "agent capacity today", f"~{cap['requests']} requests, ~{cap['tokens']:,} tokens"
         + (f", plus no published daily cap: {', '.join(cap['unlimited_models'])}" if cap["unlimited_models"] else ""))

    if not config.TELEGRAM_BOT_TOKEN:
        line("SKIP", "telegram", "TELEGRAM_BOT_TOKEN not set")
        return
    try:
        base = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"
        me = httpx.get(f"{base}/getMe", timeout=10).json()["result"]["username"]
        info = httpx.get(f"{base}/getWebhookInfo", timeout=10).json().get("result", {})
        line("OK", "telegram", f"@{me}; webhook={info.get('url') or 'not set'}; last error={info.get('last_error_message')}")
    except Exception as e:  # noqa: BLE001
        line("FAIL", "telegram", str(e)[:300])


if __name__ == "__main__":
    main()
