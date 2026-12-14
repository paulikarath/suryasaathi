from fastapi.testclient import TestClient

from app import config, db
from app.main import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json()["ok"] is True


def test_lead_form_records_consent_and_greets():
    r = client.post("/api/leads", json={"name": "Meera", "consent": True}).json()
    lead = db.one("SELECT consent, consent_at FROM leads WHERE id = %s", (r["lead_id"],))
    assert lead["consent"] == 1 and lead["consent_at"]
    assert "AI" in r["greeting"]


def test_telegram_rejects_wrong_secret(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_WEBHOOK_SECRET", "s3cret")
    r = client.post("/telegram", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})
    assert r.status_code == 403


def test_tick_requires_secret(monkeypatch):
    monkeypatch.setattr(config, "TICK_SECRET", "tick")
    assert client.post("/tasks/tick").status_code == 403
    assert client.post("/tasks/tick", headers={"X-Tick-Secret": "tick"}).status_code == 200


def test_dashboard_requires_password(monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "pw")
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", auth=("admin", "pw")).status_code == 200


def test_chaos_switch_roundtrip(monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "pw")
    r = client.post("/api/admin/chaos", json={"calendar": True}, auth=("admin", "pw")).json()
    assert r["calendar"] == "on"
