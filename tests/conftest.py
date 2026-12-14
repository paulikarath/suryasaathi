import json
import os

# Default: throwaway SQLite per test. To run the same suite on Postgres:
#   TEST_DATABASE_URL=postgresql://postgres@localhost:5432/postgres pytest -q
PG_URL = os.getenv("TEST_DATABASE_URL", "")
os.environ["DATABASE_URL"] = PG_URL or "sqlite:///./test_bootstrap.db"
os.environ["GEMINI_API_KEY"] = ""
os.environ["GROQ_API_KEY"] = ""

import pytest  # noqa: E402

from app import catalog, config, db, llm  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    if PG_URL:
        db.reset_db()
    else:
        monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
        db.init_db()
    catalog.seed_catalog()
    catalog.load_kb(embed=False)
    yield


def call(name, **args):
    return {"id": f"c_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class FakeLLM:
    """Scripted model: each step is a str (final text) or a list of tool calls. Records what it was sent."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.seen = []

    def __call__(self, messages, tools=None, **kw):
        self.seen.append(messages)
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, Exception):
            raise step
        if isinstance(step, list):
            return llm.Reply(text="", tool_calls=step, model="fake", provider="fake")
        return llm.Reply(text=step, tool_calls=[], model="fake", provider="fake")


@pytest.fixture
def fake_llm(monkeypatch):
    def install(steps):
        f = FakeLLM(steps)
        monkeypatch.setattr(llm, "chat", f)
        return f
    return install
