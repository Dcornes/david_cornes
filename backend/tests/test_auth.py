import base64

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import auth
from trading import paper_trading

SECRET = base64.b32encode(b"12345678901234567890").decode()  # RFC 6238's test key
PASSWORD = "correct horse battery"
SITE = {"origin": "http://testserver"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(auth, "_sessions", {})
    monkeypatch.setattr(auth, "_failures", {})
    monkeypatch.setattr(auth, "_last_counter", -1)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("LOGIN_REQUIRED", "1")
    monkeypatch.setenv("LOGIN_PASSWORD_HASH", auth.hash_password(PASSWORD))
    monkeypatch.setenv("LOGIN_TOTP_SECRET", SECRET)


def client() -> TestClient:
    app = FastAPI()
    app.include_router(auth.router)

    @app.get("/api/predictions/thing", dependencies=[Depends(auth.require_login)])
    def thing() -> dict:
        return {"ok": True}

    @app.post("/api/predictions/thing", dependencies=[Depends(auth.require_login)])
    def change() -> dict:
        return {"ok": True}

    return TestClient(app)


def code_now() -> str:
    import time

    return auth.totp(SECRET, int(time.time() // auth.TOTP_STEP))


def test_codes_match_rfc_6238():
    assert auth.totp(SECRET, 59 // 30, digits=8) == "94287082"
    assert auth.totp(SECRET, 1111111109 // 30, digits=8) == "07081804"
    assert auth.check_code("287082", SECRET, now=59) == 1  # the 6-digit code for T=59
    assert auth.check_code("287082", SECRET, now=89) == 1  # one step late still counts
    assert auth.check_code("287082", SECRET, now=200) is None
    assert auth.check_code("abc", SECRET, now=59) is None


def test_passwords_are_hashed_and_checked():
    stored = auth.hash_password(PASSWORD)
    assert PASSWORD not in stored and stored.startswith("scrypt$")
    assert auth.check_password(PASSWORD, stored)
    assert not auth.check_password("wrong", stored)
    assert not auth.check_password(PASSWORD, "garbage")


def test_routes_need_signing_in_then_work_until_signing_out():
    c = client()
    assert c.get("/api/predictions/thing").status_code == 401
    assert c.get("/api/auth/me").json() == {"required": True, "configured": True, "signed_in": False}
    signed = c.post("/api/auth/login", json={"password": PASSWORD, "code": code_now()}, headers=SITE)
    assert signed.status_code == 200 and "httponly" in signed.headers["set-cookie"].lower()
    assert "samesite=strict" in signed.headers["set-cookie"].lower()
    assert c.get("/api/predictions/thing").json() == {"ok": True}
    assert c.post("/api/predictions/thing", headers=SITE).status_code == 200
    assert c.post("/api/predictions/thing", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/predictions/thing").status_code == 403  # no Origin or Referer
    assert c.post("/api/auth/logout", headers=SITE).status_code == 200
    assert c.get("/api/predictions/thing").status_code == 401


def test_a_code_works_once():
    c = client()
    code = code_now()
    assert c.post("/api/auth/login", json={"password": PASSWORD, "code": code}, headers=SITE).status_code == 200
    again = TestClient(c.app)
    assert again.post("/api/auth/login", json={"password": PASSWORD, "code": code}, headers=SITE).status_code == 401


def test_wrong_tries_lock_the_address_out():
    c = client()
    for _ in range(auth.MAX_FAILURES):
        assert c.post("/api/auth/login", json={"password": "nope", "code": code_now()}, headers=SITE).status_code == 401
    locked = c.post("/api/auth/login", json={"password": PASSWORD, "code": code_now()}, headers=SITE)
    assert locked.status_code == 429


def test_signing_in_from_another_site_is_refused():
    r = client().post("/api/auth/login", json={"password": PASSWORD, "code": code_now()}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_nothing_signs_in_without_the_settings(monkeypatch):
    monkeypatch.delenv("LOGIN_TOTP_SECRET")
    r = client().post("/api/auth/login", json={"password": PASSWORD, "code": "123456"}, headers=SITE)
    assert r.status_code == 503


def test_a_local_server_is_open(monkeypatch):
    monkeypatch.delenv("LOGIN_REQUIRED")
    c = client()
    assert c.get("/api/predictions/thing").json() == {"ok": True}
    assert c.get("/api/auth/me").json()["signed_in"] is True


def test_trading_runs_on_the_live_site_only_behind_signing_in(monkeypatch):
    monkeypatch.setenv("RENDER", "1")
    monkeypatch.delenv("TRADING_PAGE", raising=False)
    assert not paper_trading.enabled()
    monkeypatch.setenv("TRADING_PAGE", "live")
    assert paper_trading.enabled()
    monkeypatch.delenv("LOGIN_PASSWORD_HASH")
    assert not paper_trading.enabled()  # no way to sign in: no trading
    monkeypatch.delenv("RENDER")
    assert paper_trading.enabled()  # a local server, as before
