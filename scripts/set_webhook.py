"""Point the Telegram bot at the deployed /telegram route, with the secret header.

    python -m scripts.set_webhook            # uses PUBLIC_BASE_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET
    python -m scripts.set_webhook --info     # show getWebhookInfo (last error, pending updates)
"""
import argparse

import httpx

from app import config


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--info", action="store_true")
    args = ap.parse_args()
    base = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"
    if args.info:
        print(httpx.get(f"{base}/getWebhookInfo", timeout=10).json())
        return
    r = httpx.post(f"{base}/setWebhook", json={
        "url": f"{config.PUBLIC_BASE_URL.rstrip('/')}/telegram",
        "secret_token": config.TELEGRAM_WEBHOOK_SECRET,
        "allowed_updates": ["message"],
        "drop_pending_updates": True,
    }, timeout=10)
    print(r.json())


if __name__ == "__main__":
    main()
