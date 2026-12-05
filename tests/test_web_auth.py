"""Hosted mode: nobody gets in without a password; viewers cannot change anything."""
from fastapi.testclient import TestClient

from fieldscout.web.app import app


def _client(monkeypatch, app_pw="admin-pw", view_pw="view-pw"):
    monkeypatch.setenv("APP_PASSWORD", app_pw)
    monkeypatch.setenv("VIEW_PASSWORD", view_pw)
    return TestClient(app, follow_redirects=False)


def test_locked_without_login(monkeypatch):
    c = _client(monkeypatch)
    assert c.get("/").status_code in (302, 307)
    assert c.get("/api/runs").status_code == 401
    assert c.get("/healthz").status_code == 200
    assert c.get("/login").status_code == 200


def test_wrong_password_rejected(monkeypatch):
    c = _client(monkeypatch)
    r = c.post("/login", data={"password": "nope"})
    assert "error" in r.headers["location"]
    assert c.get("/api/runs").status_code == 401


def test_viewer_is_read_only(monkeypatch):
    c = _client(monkeypatch)
    c.post("/login", data={"password": "view-pw"})
    assert c.get("/api/runs").status_code == 200
    assert c.get("/api/meta").json()["role"] == "viewer"
    assert c.post("/api/runs", json={"industry": "x", "city": "y"}).status_code == 403


def test_admin_can_act(monkeypatch):
    c = _client(monkeypatch)
    c.post("/login", data={"password": "admin-pw"})
    assert c.get("/api/meta").json()["role"] == "admin"
    assert c.post("/api/runs", json={"industry": "", "city": ""}).status_code == 400  # reached validation


def test_open_when_no_passwords(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.delenv("VIEW_PASSWORD", raising=False)
    c = TestClient(app)
    assert c.get("/api/runs").status_code == 200
