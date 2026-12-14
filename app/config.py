"""All settings come from environment variables (.env locally, Render dashboard online).

Nothing secret lives in code. Read once at import; tests override via monkeypatch.
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


# --- storage ---------------------------------------------------------------
# Postgres URL (Supabase pooler) in production; a SQLite file for local dev/tests.
DATABASE_URL = _env("DATABASE_URL", "sqlite:///./suryasaathi.db")

# --- models ----------------------------------------------------------------
# The free model pool (providers, model ids, free-tier limits, preference per job) is in app/models.yaml.
# API keys are read from the env vars named there: GROQ_API_KEY, MISTRAL_API_KEY, GEMINI_API_KEY,
# OPENROUTER_API_KEY, and OLLAMA_BASE_URL for a local Ollama (evals only).
LLM_TIMEOUT_S = _float("LLM_TIMEOUT_S", 15.0)
# Longest a live reply may wait for a per-minute quota to refill before the safe path takes over.
ROUTER_MAX_WAIT_S = _float("ROUTER_MAX_WAIT_S", 25.0)
# Eval response cache (a local SQLite path). Empty in production.
LLM_CACHE = _env("LLM_CACHE", "")
USD_TO_INR = _float("USD_TO_INR", 90.0)

# --- channels --------------------------------------------------------------
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_WEBHOOK_SECRET = _env("TELEGRAM_WEBHOOK_SECRET")
MANAGER_TELEGRAM_CHAT_ID = _env("MANAGER_TELEGRAM_CHAT_ID")

# --- ops -------------------------------------------------------------------
TICK_SECRET = _env("TICK_SECRET", "dev-tick-secret")
DASHBOARD_USER = _env("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = _env("DASHBOARD_PASSWORD", "change-me")
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL", "http://localhost:8000")

# Business policy (documented in docs/business.md)
SEND_WINDOW_START_HOUR = 9   # IST, inclusive
SEND_WINDOW_END_HOUR = 20    # IST, exclusive
DAILY_REPORT_HOUR = 21       # IST
QUIET_MINUTES_BEFORE_SUMMARY = 30
BRAND = "SuryaSaathi"
