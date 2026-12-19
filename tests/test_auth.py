"""자체 비밀번호 잠금 테스트. 비밀번호·비밀값은 테스트용 임의 값이다."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.auth import Auth, hash_password, verify_password
from app.api.server import create_app

from test_live_agent import _agent

PW = "test-0000"


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def _auth(cfg, clock=None):
    return Auth(cfg.live.server.auth, hash_password(PW, iterations=1000), b"test-secret", clock or Clock())


def test_hash_roundtrip():
    h = hash_password(PW, iterations=1000)
    assert verify_password(PW, h) and not verify_password("x", h) and not verify_password(PW, "garbage")


def test_disabled_without_env(cfg, monkeypatch):
    monkeypatch.delenv("COIN_RADAR_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("COIN_RADAR_SESSION_SECRET", raising=False)
    assert not Auth.from_env(cfg.live.server.auth).enabled
    c = TestClient(create_app(_agent(cfg), start_agent=False))
    assert c.get("/api/watch").status_code == 200          # 로컬은 잠금 없음


def test_requires_login_and_keeps_session(cfg):
    c = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg)))
    assert c.get("/api/watch").status_code == 401
    r = c.get("/", follow_redirects=False)                 # 로그인 전 첫 화면은 서비스 소개
    assert r.status_code == 200 and "/signup" in r.text and "app.js" not in r.text
    r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/admin"
    assert c.get("/login").status_code == 200
    assert c.post("/login", data={"username": "admin", "password": "wrong"}).status_code == 401
    r = c.post("/login", data={"username": "admin", "password": PW}, follow_redirects=False)
    assert r.status_code == 303 and "cr_session" in r.cookies
    assert c.get("/api/watch").status_code == 200 and "/static/app.js" in c.get("/").text     # 로그인 뒤에는 앱 화면


def test_cookie_expiry_and_tamper(cfg):
    clk = Clock()
    a = _auth(cfg, clk)
    tok = a.issue()
    assert a.valid(tok) and not a.valid(tok[:-1] + ("0" if tok[-1] != "0" else "1")) and not a.valid("1.abc")
    clk.t += cfg.live.server.auth.session_days * 86400 + 1
    assert not a.valid(tok)


def test_lockout_per_ip_and_global(cfg):
    clk = Clock()
    a = _auth(cfg, clk)
    c = cfg.live.server.auth
    for _ in range(c.max_failures):
        assert not a.attempt("1.1.1.1", "bad")
    assert a.locked("1.1.1.1") and not a.attempt("1.1.1.1", PW)     # 잠긴 동안은 맞아도 거부
    assert a.attempt("2.2.2.2", PW)                                    # 다른 IP 는 영향 없음
    clk.t += c.lockout_min * 60 + 1
    assert a.attempt("1.1.1.1", PW)
    for i in range(c.global_max_failures_per_hour):
        a.attempt(f"9.9.{i}.1", "bad")
    assert a.locked("3.3.3.3")                                         # IP 를 바꿔도 전체 차단
    clk.t += 3601
    assert not a.locked("3.3.3.3")
