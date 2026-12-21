"""가입 때 휴대폰 문자 인증 테스트. 문자 업체는 부르지 않는다(보낸 문자를 가짜 발송기가 모아 둔다).

번호·인증번호·이름은 모두 테스트용 임의 값이다.
"""
from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from app.api.accounts import Accounts
from app.api.server import create_app
from app.api.sms import PhoneVerify, SmsError, SolapiSender
from app.live.advisor import AdvisorService

from test_accounts import NEW, FakeOAuth, _start
from test_auth import _auth
from test_live_agent import _agent


class FakeSender:
    def __init__(self):
        self.sent, self.fail = [], False

    async def send(self, to, text):
        if self.fail:
            raise SmsError("문자를 보내지 못했습니다. 잠시 후 다시 시도해 주세요")
        self.sent.append((to, text))

    def code(self, i=-1):
        return re.search(r"\d{6}", self.sent[i][1]).group()


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self):
        return self.t


def _verify(cfg, tmp_path, clock=None):
    a = Accounts(cfg.live.server.auth, tmp_path / "u.sqlite", b"s")
    s = FakeSender()
    return PhoneVerify(cfg.live.server.auth.phone_verify, tmp_path / "u.sqlite", a._mac, a._phone, sender=s, clock=clock or Clock()), s, a


def test_code_roundtrip_and_limits(cfg, tmp_path):
    clock = Clock()
    v, s, _ = _verify(cfg, tmp_path, clock)
    c = cfg.live.server.auth.phone_verify
    with pytest.raises(SmsError, match="먼저 받아"):
        v.check("010-0000-1234", "123456")
    with pytest.raises(SmsError, match="휴대폰 번호"):
        asyncio.run(v.request("02-123-4567"))               # 문자를 받을 수 없는 번호
    out = asyncio.run(v.request("010-0000-1234", "1.1.1.1"))
    assert out == {"resend_sec": c.resend_sec, "ttl_min": c.code_ttl_min}
    assert s.sent[0][0] == "01000001234" and "인증번호" in s.sent[0][1] and len(s.code()) == c.code_len
    row = v.db.execute("SELECT phone_mac, code_mac, ip_mac FROM phone_codes").fetchone()
    assert all(len(x) == 64 and "1.1.1.1" not in x for x in row)             # 번호·인증번호·IP 를 그대로 남기지 않는다(MAC 만)
    with pytest.raises(SmsError, match="초 뒤에"):
        asyncio.run(v.request("01000001234"))               # 바로 다시 받을 수 없다
    wrong = "000000" if s.code() != "000000" else "111111"
    with pytest.raises(SmsError, match="맞지 않습니다"):
        v.check("01000001234", wrong)
    v.check("010 0000 1234", s.code())
    v.check("01000001234", s.code())                         # 맞은 뒤에는 가입을 마칠 때까지 다시 통과한다
    with pytest.raises(SmsError):
        v.check("01000001234", wrong)                        # 그래도 틀린 번호는 안 된다
    clock.t += int(c.verified_ttl_min * 60_000) + 1
    with pytest.raises(SmsError, match="다시 받아"):
        v.check("01000001234", s.code())
    asyncio.run(v.request("01000001234"))
    v.check("01000001234", s.code())
    v.consume("01000001234")
    with pytest.raises(SmsError, match="먼저 받아"):
        v.check("01000001234", s.code())                     # 가입에 쓴 인증번호는 다시 못 쓴다


def test_expiry_tries_and_caps(cfg, tmp_path):
    clock = Clock()
    v, s, _ = _verify(cfg, tmp_path, clock)
    c = cfg.live.server.auth.phone_verify
    asyncio.run(v.request("01011112222", "2.2.2.2"))
    code = s.code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(c.max_tries):
        with pytest.raises(SmsError, match="맞지 않습니다"):
            v.check("01011112222", wrong)
    with pytest.raises(SmsError, match="여러 번 틀렸습니다"):
        v.check("01011112222", code)                         # 횟수를 넘기면 맞는 번호도 받지 않는다
    clock.t += c.resend_sec * 1000
    asyncio.run(v.request("01011112222", "2.2.2.2"))
    clock.t += int(c.code_ttl_min * 60_000) + 1
    with pytest.raises(SmsError, match="시간이 지났습니다"):
        v.check("01011112222", s.code())
    for _ in range(c.max_per_phone_per_day - 2):
        asyncio.run(v.request("01011112222", "2.2.2.2"))
        clock.t += c.resend_sec * 1000
    with pytest.raises(SmsError, match="오늘 받을 수 있는 횟수"):
        asyncio.run(v.request("01011112222", "2.2.2.2"))
    n = len(s.sent)
    s.fail = True
    with pytest.raises(SmsError, match="보내지 못했습니다"):
        asyncio.run(v.request("01033334444", "3.3.3.3"))
    s.fail = False
    asyncio.run(v.request("01033334444", "3.3.3.3"))         # 못 보낸 것은 횟수·간격에 넣지 않는다
    assert len(s.sent) == n + 1


def test_ip_and_global_caps(cfg, tmp_path):
    c = cfg.live.server.auth.phone_verify
    c.max_per_ip_per_hour, c.max_per_hour = 2, 3
    v, s, _ = _verify(cfg, tmp_path)
    asyncio.run(v.request("01000000001", "9.9.9.9"))
    asyncio.run(v.request("01000000002", "9.9.9.9"))
    with pytest.raises(SmsError, match="너무 많습니다"):
        asyncio.run(v.request("01000000003", "9.9.9.9"))
    asyncio.run(v.request("01000000003", "8.8.8.8"))
    with pytest.raises(SmsError, match="몰려"):
        asyncio.run(v.request("01000000004", "7.7.7.7"))     # 전체 상한(요금 보호)
    assert len(s.sent) == 3


def test_off_without_keys(cfg, tmp_path):
    a = Accounts(cfg.live.server.auth, tmp_path / "u.sqlite", b"s")
    v = PhoneVerify(cfg.live.server.auth.phone_verify, tmp_path / "u.sqlite", a._mac, a._phone, env={})
    assert not v.enabled
    with pytest.raises(SmsError, match="쓸 수 없습니다"):
        asyncio.run(v.request("01000001234"))
    env = {"COIN_RADAR_SMS_API_KEY": "k", "COIN_RADAR_SMS_API_SECRET": "s", "COIN_RADAR_SMS_FROM": "02-0000-0000"}
    v = PhoneVerify(cfg.live.server.auth.phone_verify, tmp_path / "u.sqlite", a._mac, a._phone, env=env)
    assert v.enabled and isinstance(v.sender, SolapiSender) and v.sender.sender == "0200000000"
    h = v.sender._auth()
    assert h.startswith("HMAC-SHA256 ApiKey=k, Date=") and ", salt=" in h and re.search(r"signature=[0-9a-f]{64}$", h)
    cfg.live.server.auth.phone_verify.enabled = False
    assert not PhoneVerify(cfg.live.server.auth.phone_verify, tmp_path / "u.sqlite", a._mac, a._phone, env=env).enabled


def _app(cfg, tmp_path, oauth=None):
    auth = _auth(cfg)
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", env={})
    sender = FakeSender()
    agent = _agent(cfg)
    auth.accounts = Accounts(auth.cfg, agent.cfg.resolve(agent.live.events_db), auth.secret)
    auth.accounts.bootstrap_admin(auth.cfg.admin_id, auth.pw_hash)
    v = PhoneVerify(auth.cfg.phone_verify, tmp_path / "pv.sqlite", auth.accounts._mac, auth.accounts._phone, sender=sender)
    return create_app(agent, start_agent=False, auth=auth, advisor=svc, oauth=oauth, verify=v), sender


def test_signup_needs_the_texted_code(cfg, tmp_path):
    app, s = _app(cfg, tmp_path)
    c = TestClient(app)
    page = c.get("/signup").text
    assert "인증번호 받기" in page and 'name="code"' in page and "/signup/code" in page
    r = c.post("/signup", data=NEW | {"code": "123456"})
    assert r.status_code == 422 and "먼저 받아" in r.text                    # 인증번호를 받지 않고는 가입되지 않는다
    assert c.post("/signup/code", json={"phone": "02-123-4567"}).status_code == 422
    assert c.post("/signup/code", json={}).status_code == 422
    r = c.post("/signup/code", json={"phone": NEW["phone"]})
    assert r.status_code == 200 and r.json()["resend_sec"] > 0 and s.sent[0][0] == "01000001234"
    assert c.post("/signup/code", json={"phone": NEW["phone"]}).status_code == 422       # 바로 다시 받을 수 없다
    wrong = "000000" if s.code() != "000000" else "111111"
    r = c.post("/signup", data=NEW | {"code": wrong})
    assert r.status_code == 422 and "맞지 않습니다" in r.text
    r = c.post("/signup", data=NEW | {"code": s.code(), "password2": "x"})
    assert r.status_code == 422 and "비밀번호 확인" in r.text
    r = c.post("/signup", data=NEW | {"code": s.code(), "username": "A b"})
    assert r.status_code == 422                                              # 인증은 맞았고 아이디만 틀렸다 → 같은 인증번호로 다시 낼 수 있다
    r = c.post("/signup", data=NEW | {"code": s.code()}, follow_redirects=False)
    assert r.status_code == 303 and "cr_session" in r.cookies
    assert app.state.accounts.get(c.get("/api/me").json()["user"]["id"])["phone_tail"] == "1234"

    # 같은 번호로는 계정을 하나 더 만들 수 없다(문자도 보내지 않는다)
    other = TestClient(app)
    r = other.post("/signup/code", json={"phone": "010 0000 1234"})
    assert r.status_code == 409 and "이미 가입된" in r.json()["detail"] and len(s.sent) == 1
    r = other.post("/signup", data=NEW | {"username": "tester2", "code": s.code()})
    assert r.status_code == 422


def test_social_first_signup_goes_through_phone(cfg, tmp_path):
    env = {"COIN_RADAR_GOOGLE_CLIENT_ID": "gid", "COIN_RADAR_GOOGLE_CLIENT_SECRET": "gsec", "COIN_RADAR_PUBLIC_URL": "https://example.test/"}
    app, s = _app(cfg, tmp_path, FakeOAuth(cfg.live.server.auth.oauth_timeout_sec, env))
    c = TestClient(app)
    assert c.get("/signup/phone", follow_redirects=False).headers["location"] == "/login"      # 구글 확인 없이는 열리지 않는다
    assert c.post("/signup/phone", data={"phone": "01000001234", "code": "1"}).status_code == 401
    _, q = _start(c, "google")
    r = c.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/signup/phone" and "cr_session" not in r.cookies
    assert c.get("/api/me").status_code == 401                                                # 아직 계정이 없다
    page = c.get("/signup/phone")
    assert page.status_code == 200 and "구글" in page.text and "인증번호 받기" in page.text
    assert c.post("/signup/code", json={"phone": "010-5555-6666"}).status_code == 200
    r = c.post("/signup/phone", data={"phone": "010-5555-6666", "code": "0"})
    assert r.status_code == 422 and "맞지 않습니다" in r.text
    r = c.post("/signup/phone", data={"phone": "010-5555-6666", "code": s.code()}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/" and "cr_session" in r.cookies
    me = c.get("/api/me").json()["user"]
    assert me["name"] == "간편 회원" and me["username"].startswith("googl_") and app.state.accounts.get(me["id"])["phone_tail"] == "6666"

    # 다시 들어올 때는 인증 없이 바로 로그인된다
    c2 = TestClient(app)
    _, q = _start(c2, "google")
    r = c2.get(f"/auth/google/callback?code=g-1&state={q['state'][0]}", follow_redirects=False)
    assert r.headers["location"] == "/" and c2.get("/api/me").json()["user"]["id"] == me["id"]

    # 다른 구글 계정이 같은 번호를 쓰면 가입되지 않는다
    c3 = TestClient(app)
    _, q = _start(c3, "google")
    c3.get(f"/auth/google/callback?code=g-2&state={q['state'][0]}", follow_redirects=False)
    assert c3.post("/signup/code", json={"phone": "01055556666"}).status_code == 409
    # 조작한 쿠키로는 열리지 않는다
    c4 = TestClient(app)
    c4.cookies.set("cr_session_social", c3.cookies.get("cr_session_social")[:-2] + "00")
    assert c4.get("/signup/phone", follow_redirects=False).headers["location"] == "/login"
