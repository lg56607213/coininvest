"""회원 계정 테스트: 가입 → 바로 로그인, 구글·카카오 간편 로그인, 아이디 찾기, 비밀번호 재설정, 관리자 권한, 회원별 AI 키.

아이디·비밀번호·이름·전화번호는 모두 테스트용 임의 값이다.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.accounts import AccountError, Accounts
from app.api.oauth import OAuth, OAuthError, parse_identity
from app.api.server import create_app
from app.live.advisor import AdvisorService

from test_auth import PW, _auth
from test_live_agent import _agent

NEW = {"username": "tester1", "password": "pw-12345678", "password2": "pw-12345678", "name": "시험 회원", "phone": "010-0000-1234", "agree": "1"}
KEY = "sk-ant-" + "a" * 30


def _app(cfg, tmp_path):
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", env={})
    app = create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=svc)
    return app, svc


def _login(c, username="admin", password=PW):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def test_signup_logs_in_right_away(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    admin, user = TestClient(app), TestClient(app)
    assert user.get("/signup").status_code == 200 and user.get("/find").status_code == 200      # 로그인 없이 열린다
    assert user.post("/signup", data=NEW | {"password2": "x"}).status_code == 422
    r = user.post("/signup", data={k: v for k, v in NEW.items() if k != "agree"})
    assert r.status_code == 422 and "동의" in r.text                                    # 약관 동의 없이는 가입하지 않는다
    assert "/terms" in user.get("/signup").text and "/privacy" in user.get("/signup").text
    assert user.post("/signup", data=NEW | {"username": "A b"}).status_code == 422
    assert user.post("/signup", data=NEW | {"password": "short", "password2": "short"}).status_code == 422
    assert user.get("/api/watch").status_code == 401
    r = user.post("/signup", data=NEW, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/" and "cr_session" in r.cookies   # 승인 없이 바로 로그인된다
    assert user.get("/api/watch").status_code == 200
    assert "이미 쓰고 있는 아이디" in TestClient(app).post("/signup", data=NEW).text
    assert _login(TestClient(app), NEW["username"], NEW["password"]).status_code == 303          # 다른 기기에서도 바로 로그인

    assert _login(admin).status_code == 303
    d = admin.get("/api/admin/users").json()
    u = next(x for x in d["users"] if x["username"] == NEW["username"])
    assert u["status"] == "active" and u["via"] is None and u["phone_tail"] == "1234" and "pw_hash" not in u and "phone_mac" not in u
    assert admin.post(f"/api/admin/users/{u['id']}/approve").status_code == 422                 # 승인할 것이 없다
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
    """이용권·충전 기능이 꺼진 서버의 옛 방식(회원마다 자기 키). 켜진 서버는 test_billing 에서 본다(회원은 키 없이 충전금으로)."""
    cfg.live.server.billing.enabled = False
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
    assert u["username"] == "tester1" and u["name"] == "시험 회원" and u["status"] == "active"
    row = a.db.execute("SELECT pw_hash, phone_mac, phone_tail FROM users WHERE id = ?", (u["id"],)).fetchone()
    assert "pw-12345678" not in row[0] and "0000" not in row[1] and row[2] == "1234"           # 원문을 두지 않는다
    with pytest.raises(AccountError):
        a.decide(adm["id"], "suspend")
    a.decide(u["id"], "suspend")
    assert a.login("tester1", "pw-12345678") == (None, "사용이 정지된 계정입니다")
    a.decide(u["id"], "restore")
    assert a.login("tester1", "pw-12345678")[0]["id"] == u["id"] and a.login("tester1", "bad") == (None, "아이디 또는 비밀번호가 맞지 않습니다")
    # 무더기 가입 방지: 최근 1시간 가입 수(관리자 포함 지금 2명)가 상한이면 받지 않고, 시간이 지나면 다시 받는다
    cfg.live.server.auth.max_signups_per_hour = 3
    a.signup("second1", "pw-12345678", "둘", "01011112222")
    with pytest.raises(AccountError):
        a.signup("third11", "pw-12345678", "셋", "01011113333")
    assert a.social_login("google", "g-9", "넷")[0] is None
    a._clock = lambda: int(__import__("time").time() * 1000) + 3_600_001
    assert a.signup("third11", "pw-12345678", "셋", "01011113333")["status"] == "active"


def test_old_pending_signups_become_active(cfg, tmp_path):
    a = Accounts(cfg.live.server.auth, tmp_path / "u.sqlite", b"s")
    a.db.execute("INSERT INTO users (username, name, pw_hash, created_ms) VALUES ('waiting1', '대기', 'x', 1)")     # 승인제 때의 신청
    a.db.execute("INSERT INTO users (username, name, pw_hash, status, created_ms) VALUES ('refused1', '거절', 'x', 'rejected', 1)")
    a.db.commit()
    b = Accounts(cfg.live.server.auth, tmp_path / "u.sqlite", b"s")
    assert {u["username"]: u["status"] for u in b.list()} == {"waiting1": "active", "refused1": "rejected"}


class FakeOAuth(OAuth):
    """구글·카카오 서버를 부르지 않는다. 인가 코드가 곧 그 사람의 고유 번호인 것으로 친다."""

    async def identity(self, provider, code, redirect_uri):
        if code == "bad":
            raise OAuthError("로그인을 확인하지 못했습니다")
        self.seen = (provider, redirect_uri)
        return code, "간편 회원"


def _social_app(cfg, tmp_path, env=None):
    env = {"COIN_RADAR_GOOGLE_CLIENT_ID": "gid", "COIN_RADAR_GOOGLE_CLIENT_SECRET": "gsec", "COIN_RADAR_KAKAO_CLIENT_ID": "kid",
           "COIN_RADAR_PUBLIC_URL": "https://example.test/"} if env is None else env
    oauth = FakeOAuth(cfg.live.server.auth.oauth_timeout_sec, env)
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", env={})
    return create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=svc, oauth=oauth), oauth


def _start(c, provider):
    """간편 로그인 시작 → 제공자 화면으로 보내는 주소에서 state 를 꺼낸다."""
    from urllib.parse import parse_qs, urlsplit
    r = c.get(f"/auth/{provider}", follow_redirects=False)
    assert r.status_code == 303
    return urlsplit(r.headers["location"]), parse_qs(urlsplit(r.headers["location"]).query)


def test_social_login_signs_up_and_logs_in(cfg, tmp_path):
    app, oauth = _social_app(cfg, tmp_path)
    c = TestClient(app)
    page = c.get("/login").text
    assert 'href="/auth/google"' in page and 'href="/auth/kakao"' in page and 'href="/auth/kakao"' in c.get("/signup").text
    url, q = _start(c, "google")
    assert url.netloc == "accounts.google.com" and q["client_id"] == ["gid"] and q["response_type"] == ["code"]
    assert q["redirect_uri"] == ["https://example.test/auth/google/callback"] and "client_secret" not in q
    state = q["state"][0]
    # 다른 브라우저(쿠키 없음)나 틀린 state 로는 끝낼 수 없다
    assert TestClient(app).get(f"/auth/google/callback?code=g-1&state={state}", follow_redirects=False).status_code == 401
    assert c.get("/auth/google/callback?code=g-1&state=nope", follow_redirects=False).status_code == 401
    _, q = _start(c, "google")
    r = c.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/" and "cr_session" in r.cookies
    assert oauth.seen == ("google", "https://example.test/auth/google/callback")
    me = c.get("/api/me").json()["user"]
    assert me["name"] == "간편 회원" and me["role"] == "user" and me["username"].startswith("googl_")
    assert c.get("/api/watch").status_code == 200 and c.get("/admin").status_code == 403

    # 같은 구글 계정으로 다시 들어오면 같은 회원, 카카오는 다른 회원
    c2 = TestClient(app)
    _, q = _start(c2, "google")
    c2.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert c2.get("/api/me").json()["user"]["id"] == me["id"]
    c3 = TestClient(app)
    url, q = _start(c3, "kakao")
    assert url.netloc == "kauth.kakao.com" and q["client_id"] == ["kid"] and "scope" not in q
    c3.get(f"/auth/kakao/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert c3.get("/api/me").json()["user"]["id"] != me["id"]
    # state 는 시작한 제공자에만 맞는다
    _, q = _start(c3, "kakao")
    assert c3.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False).status_code == 401

    # 간편 로그인 회원은 비밀번호가 없다: 아이디·비밀번호 로그인 불가, 관리자 화면에 경로 표시, 정지하면 못 들어온다
    assert _login(TestClient(app), me["username"], "").status_code == 401
    assert c.post("/api/me/password", json={"old": "x", "new": "new-pw-12345678"}).status_code == 422
    admin = TestClient(app)
    _login(admin)
    assert {u["username"][:5]: u["via"] for u in admin.get("/api/admin/users").json()["users"]} == {"admin": None, "googl": "google", "kakao": "kakao"}
    admin.post(f"/api/admin/users/{me['id']}/suspend")
    assert c.get("/api/watch").status_code == 401
    _, q = _start(c, "google")
    r = c.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert r.status_code == 403 and "정지된" in r.text
    # 제공자 확인 실패
    _, q = _start(c, "google")
    assert c.get(f"/auth/google/callback?code=bad&state={q['state'][0]}", follow_redirects=False).status_code == 502


def test_social_login_off_without_keys(cfg, tmp_path):
    app, _ = _social_app(cfg, tmp_path, env={"COIN_RADAR_GOOGLE_CLIENT_ID": "gid"})          # 구글은 비밀값까지 있어야 켜진다
    c = TestClient(app)
    assert "/auth/" not in c.get("/login").text
    assert c.get("/auth/google", follow_redirects=False).status_code == 404
    assert c.get("/auth/kakao/callback?code=x&state=y", follow_redirects=False).status_code == 404
    assert c.get("/auth/naver", follow_redirects=False).status_code == 404


def test_parse_identity():
    assert parse_identity("google", {"sub": "108", "name": "홍길동"}) == ("108", "홍길동")
    assert parse_identity("kakao", {"id": 42, "kakao_account": {"profile": {"nickname": "길동"}}}) == ("42", "길동")
    assert parse_identity("kakao", {"id": 42}) == ("42", "")                                 # 별명 동의가 없어도 된다
    with pytest.raises(OAuthError):
        parse_identity("google", {"name": "x"})


def test_local_without_lock_has_no_accounts(cfg, monkeypatch):
    monkeypatch.delenv("COIN_RADAR_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("COIN_RADAR_SESSION_SECRET", raising=False)
    c = TestClient(create_app(_agent(cfg), start_agent=False))
    assert c.get("/api/me").json() == {"accounts": False, "user": None, "billing": None, "paper": True, "club": False, "diary": False, "journal": True, "trade": True}
    assert c.get("/admin").status_code == 404 and c.get("/api/admin/users").status_code == 404
    assert c.get("/signup", follow_redirects=False).status_code == 303


# ---- 2단계: 기록은 회원별로 ------------------------------------------------------------
from app.common import actor
from app.live.push import PushService

from conftest import T0
from test_live_agent import SYM, ticker


def _two(cfg, tmp_path):
    """관리자와 승인된 회원 한 명이 각자 로그인한 화면, 그리고 그 회원의 기록 번호."""
    sent = []
    push = PushService(cfg.live.push, tmp_path / "p.sqlite", tmp_path / "vapid.pem", lambda sub, body: sent.append((sub["endpoint"], body)) or 201)
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", env={})
    agent = _agent(cfg)
    agent.state.apply(ticker(ts=T0), T0)
    agent.tick(T0)
    app = create_app(agent, start_agent=False, auth=_auth(cfg), advisor=svc, push=push)
    admin, user = TestClient(app), TestClient(app)
    user.post("/signup", data=NEW)
    _login(admin)
    uid = next(x for x in admin.get("/api/admin/users").json()["users"] if x["username"] == "tester1")["id"]
    admin.post(f"/api/admin/users/{uid}/approve")
    _login(user, NEW["username"], NEW["password"])
    return app, agent, push, sent, admin, user, uid


def test_watch_and_signals_are_per_member(cfg, tmp_path):
    app, agent, push, sent, admin, user, uid = _two(cfg, tmp_path)
    assert admin.post("/api/watch", json={"symbol": SYM, "entry_price": 100}).status_code == 200
    assert [w["symbol"] for w in admin.get("/api/watch").json()] == [SYM]
    assert user.get("/api/watch").json() == []                                              # 남의 추적은 보이지 않는다
    assert user.patch(f"/api/watch/{SYM}", json={"note": "x"}).status_code == 404
    assert user.delete(f"/api/watch/{SYM}").status_code == 404
    # 같은 종목을 각자 다른 매수가로 추적할 수 있다
    assert user.post("/api/watch", json={"symbol": SYM, "entry_price": 50, "stop_pct": 5}).status_code == 200
    assert admin.get("/api/watch").json()[0]["entry_price"] == 100 and user.get("/api/watch").json()[0]["entry_price"] == 50
    tables = {r[0] for r in agent._books[0]._con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"watch", f"watch_u{uid}"} <= tables

    # 회원의 손절 기준만 넘는 가격: 그 회원에게만 신호가 가고, 관리자 화면·기록에는 없다
    for c, label in ((admin, "adm"), (user, "usr")):
        assert c.post("/api/push/subscribe", json={"endpoint": f"https://fcm.googleapis.com/fcm/send/{label}-000000",
                                                   "keys": {"p256dh": "p" * 40, "auth": "a" * 16}}).status_code == 200
    with actor.scope(uid):
        agent.watch.items[SYM].entry_price = 200.0                                           # 지금 가격 100 → -50%
    qa, qu = agent.subscribe(), None
    with actor.scope(uid):
        qu = agent.subscribe()
    _, evs = agent.tick(T0 + 1000)
    mine = [e for e in evs if e["rule"] == "watch_stop"]
    assert len(mine) == 1 and mine[0]["uid"] == uid

    def got(q):
        out = []
        while not q.empty():
            ev, d = q.get_nowait()
            if ev == "signals":
                out += [e["rule"] for e in d]
        return out
    assert "watch_stop" in got(qu) and "watch_stop" not in got(qa)
    assert any(e["rule"] == "watch_stop" for e in user.get(f"/api/events?symbol={SYM}").json())
    assert not any(e["rule"] == "watch_stop" for e in admin.get(f"/api/events?symbol={SYM}").json())
    for t in list(__import__("threading").enumerate()):                                      # 푸시는 스레드에서 나간다
        if t is not __import__("threading").current_thread() and t.daemon:
            t.join(timeout=5)
    assert sent and all("usr-" in ep for ep, _ in sent)                                      # 그 회원 기기로만
    assert [x["title"] for x in user.get("/api/alerts").json()["items"]] and admin.get("/api/alerts").json()["items"] == []


def test_conditions_shared_and_private(cfg, tmp_path):
    app, agent, push, sent, admin, user, uid = _two(cfg, tmp_path)
    ids = lambda c: [x["id"] for x in c.get("/api/conditions").json()]
    spec = {k: v for k, v in admin.get("/api/conditions").json()[0].items() if k not in ("id", "summary", "explain", "auto", "mine", "shared")}
    adm_own = admin.post("/api/conditions", json=spec | {"name": "관리자 조건"}).json()["id"]
    assert set(ids(user)) == {"u1"} and set(ids(admin)) == {"u1", "u2", adm_own}             # 1만 모두에게(2는 2026-12-26 에 뺌), 나머지는 만든 사람만
    shared = {x["id"]: x for x in user.get("/api/conditions").json()}
    assert shared["u1"]["shared"] and shared["u1"]["mine"] is False
    assert user.put("/api/conditions/u1", json={"desc": "x"}).status_code == 403             # 함께 쓰는 조건은 못 바꾼다
    assert user.delete("/api/conditions/u1").status_code == 403 and user.delete("/api/conditions/u2").status_code == 404
    assert user.put(f"/api/conditions/{adm_own}", json={"desc": "x"}).status_code == 404     # 남의 조건은 없는 것으로
    assert user.post(f"/api/conditions/{adm_own}/run").status_code == 404
    assert admin.put("/api/conditions/u1", json={"desc": "관리자가 바꿈"}).status_code == 200  # 만든 사람(관리자)은 바꿀 수 있다

    r = user.post("/api/conditions", json=spec | {"name": "내 조건"})
    assert r.status_code == 200 and r.json()["mine"] is True
    cid = r.json()["id"]
    assert cid in ids(user) and cid not in ids(admin)
    assert admin.put(f"/api/conditions/{cid}", json={"desc": "x"}).status_code == 404
    assert user.put(f"/api/conditions/{cid}", json={"desc": "바꿈"}).json()["desc"] == "바꿈"

    # 자동 조회 설정도 각자: 처음부터 켜진 조건은 없고 스스로 켜야 한다
    auto = lambda c: {x["id"]: x for x in c.get("/api/alerts").json()["conds"]}
    assert auto(admin)["u2"]["enabled"] is False and auto(user)["u1"]["enabled"] is False and "u2" not in auto(user)
    assert user.post("/api/alerts/cond/u1", json={"enabled": True, "interval_min": 5}).status_code == 200
    assert auto(user)["u1"]["interval_min"] == 5 and auto(admin)["u1"]["interval_min"] == cfg.user_conditions.auto.interval_min
    assert user.post("/api/alerts/kind", json={"kind": "cond", "on": False}).status_code == 200
    kinds = lambda c: {x["key"]: x["on"] for x in c.get("/api/alerts").json()["kinds"]}
    assert kinds(user)["cond"] is False and kinds(admin)["cond"] is True


def test_advice_and_chat_are_per_member(cfg, tmp_path):
    app, agent, push, sent, admin, user, uid = _two(cfg, tmp_path)
    book = app.state.advice.book
    with actor.scope(0):
        mine = book.add(SYM, "long", 100.0, True, "", T0)
    with actor.scope(uid):
        theirs = book.add(SYM, "short", 90.0, True, "", T0)
    assert [p["id"] for p in admin.get("/api/advice").json()["positions"]] == [mine["id"]]
    assert [p["id"] for p in user.get("/api/advice").json()["positions"]] == [theirs["id"]]
    assert user.patch(f"/api/advice/{mine['id']}", json={"note": "x"}).status_code == 404
    assert user.delete(f"/api/advice/{mine['id']}").status_code == 404 and user.get(f"/api/advice/{mine['id']}/runs").status_code == 404
    assert len(book.open(everyone=True)) == 2                                                # 감시는 모두의 포지션을 본다

    svc = app.state.advisor_auto.svc
    with actor.scope(0):
        svc._save(SYM, "user", "관리자 질문", T0)
    with actor.scope(uid):
        svc._save(SYM, "user", "회원 질문", T0)
    assert [m["text"] for m in admin.get(f"/api/advisor/{SYM}").json()["messages"]] == ["관리자 질문"]
    assert [m["text"] for m in user.get(f"/api/advisor/{SYM}").json()["messages"]] == ["회원 질문"]
    assert user.post(f"/api/advisor/{SYM}/reset").json()["hidden"] == 1                       # 내 대화만 숨긴다
    assert len(admin.get(f"/api/advisor/{SYM}").json()["messages"]) == 1
