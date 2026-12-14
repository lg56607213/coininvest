"""회원 계정 테스트: 가입 신청 → 관리자 승인 → 로그인, 아이디 찾기, 비밀번호 재설정, 관리자 권한, 회원별 AI 키.

아이디·비밀번호·이름·전화번호는 모두 테스트용 임의 값이다.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.accounts import AccountError, Accounts
from app.api.server import create_app
from app.live.advisor import AdvisorService

from test_auth import PW, _auth
from test_live_agent import _agent

NEW = {"username": "tester1", "password": "pw-12345678", "password2": "pw-12345678", "name": "시험 회원", "phone": "010-0000-1234"}
KEY = "sk-ant-" + "a" * 30


def _app(cfg, tmp_path):
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", env={})
    app = create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=svc)
    return app, svc


def _login(c, username="admin", password=PW):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def test_signup_needs_admin_approval(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    admin, user = TestClient(app), TestClient(app)
    assert user.get("/signup").status_code == 200 and user.get("/find").status_code == 200      # 로그인 없이 열린다
    assert user.post("/signup", data=NEW | {"password2": "x"}).status_code == 422
    assert user.post("/signup", data=NEW | {"username": "A b"}).status_code == 422
    assert user.post("/signup", data=NEW | {"password": "short", "password2": "short"}).status_code == 422
    r = user.post("/signup", data=NEW)
    assert r.status_code == 200 and "가입 신청을 받았습니다" in r.text
    assert "이미 쓰고 있는 아이디" in user.post("/signup", data=NEW).text
    r = _login(user, NEW["username"], NEW["password"])
    assert r.status_code == 401 and "승인을 기다리는" in r.text                                  # 승인 전에는 못 들어온다
    assert user.get("/api/watch").status_code == 401

    assert _login(admin).status_code == 303
    d = admin.get("/api/admin/users").json()
    u = next(x for x in d["users"] if x["username"] == NEW["username"])
    assert u["status"] == "pending" and u["phone_tail"] == "1234" and "pw_hash" not in u and "phone_mac" not in u
    d = admin.post(f"/api/admin/users/{u['id']}/approve").json()
    assert next(x for x in d["users"] if x["id"] == u["id"])["status"] == "active"
    assert _login(user, NEW["username"], NEW["password"]).status_code == 303
    assert user.get("/api/watch").status_code == 200
    assert user.get("/api/me").json()["user"] == {"id": u["id"], "username": "tester1", "name": "시험 회원", "role": "user"}

    # 일반 회원은 관리자 화면·API 를 못 쓴다
    assert user.get("/admin").status_code == 403 and user.get("/api/admin/users").status_code == 403
    assert user.post(f"/api/admin/users/{u['id']}/suspend").status_code == 403
    assert admin.get("/admin").status_code == 200

    # 정지하면 그 회원의 로그인은 바로 풀리고, 풀어 주면 다시 로그인해야 한다
    admin.post(f"/api/admin/users/{u['id']}/suspend")
    assert user.get("/api/watch").status_code == 401
    assert "정지된" in _login(user, NEW["username"], NEW["password"]).text
    admin.post(f"/api/admin/users/{u['id']}/restore")
    assert user.get("/api/watch").status_code == 401 and _login(user, NEW["username"], NEW["password"]).status_code == 303
    # 관리자 자신은 정지할 수 없다
    me = admin.get("/api/me").json()["user"]
    assert me["role"] == "admin" and admin.post(f"/api/admin/users/{me['id']}/suspend").status_code == 422
    assert admin.post("/api/admin/users/999/approve").status_code == 404
    assert admin.post(f"/api/admin/users/{u['id']}/delete").status_code == 422                 # 삭제 기능은 없다


def test_find_id_and_password_reset_needs_approval(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    admin, user = TestClient(app), TestClient(app)
    user.post("/signup", data=NEW)
    _login(admin)
    uid = next(x for x in admin.get("/api/admin/users").json()["users"] if x["username"] == "tester1")["id"]
    admin.post(f"/api/admin/users/{uid}/approve")

    r = user.post("/find", data={"what": "id", "name": NEW["name"], "phone": "01000001234"})
    assert r.status_code == 200 and "tes****" in r.text and "tester1" not in r.text           # 뒷부분은 가린다
    assert user.post("/find", data={"what": "id", "name": NEW["name"], "phone": "01099999999"}).status_code == 404

    new_pw = "new-pw-87654321"
    ask = {"what": "pw", "username": "tester1", "name": NEW["name"], "phone": NEW["phone"], "password": new_pw, "password2": new_pw}
    wrong = user.post("/find", data=ask | {"phone": "01099999999"})
    right = user.post("/find", data=ask)
    assert wrong.status_code == right.status_code == 200 and "요청을 받았습니다" in wrong.text      # 맞았는지 화면으로 알 수 없다
    assert _login(user, "tester1", new_pw).status_code == 401                                  # 승인 전에는 그대로
    resets = admin.get("/api/admin/users").json()["resets"]
    assert len(resets) == 1 and resets[0]["username"] == "tester1" and "pw_hash" not in resets[0]
    assert admin.post(f"/api/admin/resets/{resets[0]['id']}/approve").json()["resets"] == []
    assert _login(user, "tester1", NEW["password"]).status_code == 401
    assert _login(user, "tester1", new_pw).status_code == 303
    assert admin.post(f"/api/admin/resets/{resets[0]['id']}/approve").status_code == 422        # 두 번 처리하지 않는다

    # 내 비밀번호 바꾸기: 이 기기는 유지, 예전 비밀번호는 더 못 쓴다
    assert user.post("/api/me/password", json={"old": "bad", "new": "again-12345678"}).status_code == 422
    assert user.post("/api/me/password", json={"old": new_pw, "new": "again-12345678"}).status_code == 200
    assert user.get("/api/watch").status_code == 200
    assert _login(TestClient(app), "tester1", new_pw).status_code == 401
    # 로그아웃
    assert user.post("/logout", follow_redirects=False).status_code == 303 and user.get("/api/watch").status_code == 401


def test_each_member_has_own_ai_key(cfg, tmp_path):
    app, svc = _app(cfg, tmp_path)
    admin, user = TestClient(app), TestClient(app)
    user.post("/signup", data=NEW)
    _login(admin)
    uid = next(x for x in admin.get("/api/admin/users").json()["users"] if x["username"] == "tester1")["id"]
    admin.post(f"/api/admin/users/{uid}/approve")
    _login(user, NEW["username"], NEW["password"])

    assert admin.post("/api/advisor/key", json={"key": KEY}).json()["key_hint"] == "…aaaa"
    assert user.get("/api/advisor").json()["ready"] is False                                   # 관리자 키를 같이 쓰지 않는다
    assert user.post("/api/advisor/key", json={"key": "sk-ant-" + "b" * 30}).json()["key_hint"] == "…bbbb"
    assert admin.get("/api/advisor").json()["key_hint"] == "…aaaa" and user.get("/api/advisor").json()["key_hint"] == "…bbbb"
    assert (tmp_path / "advisor_key").read_text() == KEY and (tmp_path / f"advisor_key.u{uid}").read_text() == "sk-ant-" + "b" * 30
    keys = {x["username"]: x["has_key"] for x in admin.get("/api/admin/users").json()["users"]}
    assert keys == {"admin": True, "tester1": True}
    assert svc.status()["key_hint"] == "…aaaa"                                                 # 서버가 스스로 돌리는 작업은 기본 키


def test_accounts_store_rules(cfg, tmp_path):
    a = Accounts(cfg.live.server.auth, tmp_path / "u.sqlite", b"s")
    adm = a.bootstrap_admin("admin", "x")
    assert a.bootstrap_admin("other", "y")["id"] == adm["id"]                                   # 관리자는 한 번만 만든다
    u = a.signup("Tester1", "pw-12345678", " 시험  회원 ", "010 0000 1234")
    assert u["username"] == "tester1" and u["name"] == "시험 회원" and u["status"] == "pending"
    row = a.db.execute("SELECT pw_hash, phone_mac, phone_tail FROM users WHERE id = ?", (u["id"],)).fetchone()
    assert "pw-12345678" not in row[0] and "0000" not in row[1] and row[2] == "1234"           # 원문을 두지 않는다
    with pytest.raises(AccountError):
        a.decide(adm["id"], "suspend")
    with pytest.raises(AccountError):
        a.decide(u["id"], "suspend")                                                            # 승인 전 회원은 정지 대상이 아니다
    a.decide(u["id"], "reject")
    assert a.login("tester1", "pw-12345678")[0] is None
    a.decide(u["id"], "approve")
    assert a.login("tester1", "pw-12345678")[0]["id"] == u["id"] and a.login("tester1", "bad") == (None, "아이디 또는 비밀번호가 맞지 않습니다")
    cfg.live.server.auth.max_pending_signups = 1
    a.signup("second1", "pw-12345678", "둘", "01011112222")
    with pytest.raises(AccountError):
        a.signup("third11", "pw-12345678", "셋", "01011113333")


def test_local_without_lock_has_no_accounts(cfg, monkeypatch):
    monkeypatch.delenv("COIN_RADAR_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("COIN_RADAR_SESSION_SECRET", raising=False)
    c = TestClient(create_app(_agent(cfg), start_agent=False))
    assert c.get("/api/me").json() == {"accounts": False, "user": None}
    assert c.get("/admin").status_code == 404 and c.get("/api/admin/users").status_code == 404
    assert c.get("/signup", follow_redirects=False).status_code == 303
