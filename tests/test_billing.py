"""이용권·AI 충전금 테스트: 가입 무료 기간, 기간 만료 차단, 주문 → 결제 서버 확인 → 한 번만 지급, AI 호출 차감·환급, 관리자 조정, 약관 공개.

결제 서버는 가짜(FakePay)다. 실제 결제·실제 모델 호출은 없다. 아이디·이름은 테스트용 임의 값이다.
"""
from __future__ import annotations

import json
import threading

import pytest
from fastapi.testclient import TestClient

from app.api.billing import DAY_MS, Billing, BillingError, StoryPay
from app.api.server import create_app
from app.live.advisor import AdvisorService

from test_accounts import KEY, NEW, _login
from test_advisor import SYM, FakeClient, FakeStream
from test_auth import _auth
from test_live_agent import _agent
from test_analysis import series
from conftest import T0


class FakePay:
    """결제 서버 흉내: prepare 한 주문을 기억하고, paid 에 넣은 주문만 PAID 라고 답한다."""

    def __init__(self):
        self.orders, self.paid = {}, set()

    def prepare(self, order_no, login, product, amount, mobile, method):
        self.orders[order_no] = {"product": product, "amount": amount}
        return {"action": "https://pay.example/pay/link", "fields": {"ORDERNO": order_no}, "orderNo": order_no, "popup": {"w": 500, "h": 600}}

    def refund_request(self, req_no, login, amount, detail):
        if getattr(self, "mail_down", False):
            raise BillingError("환불 요청을 보내지 못했습니다")
        self.refunds = getattr(self, "refunds", []) + [(req_no, login, amount, detail)]

    def status(self, order_no):
        o = self.orders.get(order_no)
        if o is None:
            return {"status": "NONE"}
        return {"status": "PAID" if order_no in self.paid else "READY", "orderNo": order_no, **o}


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self):
        return self.t


def _setup(cfg, tmp_path, replies=()):
    pay, clock, fc = FakePay(), Clock(), FakeClient(replies)
    bill = Billing(cfg.live.server.billing, tmp_path / "bill.sqlite", pay, clock)
    svc = AdvisorService(cfg.live.advisor, tmp_path / "adv.sqlite", tmp_path / "advisor_key", client_factory=lambda key: fc, env={})
    agent = _agent(cfg)
    agent.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    app = create_app(agent, start_agent=False, auth=_auth(cfg), advisor=svc, billing=bill)
    admin, user = TestClient(app), TestClient(app)
    _login(admin)
    assert user.post("/signup", data=NEW, follow_redirects=False).status_code == 303
    return admin, user, bill, pay, clock, fc


def test_trial_then_blocked_until_pass_is_paid(cfg, tmp_path):
    b = cfg.live.server.billing
    admin, user, bill, pay, clock, _ = _setup(cfg, tmp_path)
    v = user.get("/api/billing").json()
    assert v["billing"]["active"] and v["billing"]["until_ms"] == clock.t + b.trial_days * DAY_MS and v["billing"]["credit_won"] == 0
    assert v["ledger"][0]["kind"] == "trial" and user.get("/api/watch").status_code == 200
    assert user.get("/api/me").json()["billing"]["active"] is True and user.get("/api/me").json()["billing"]["plan"] == "trial"

    clock.t += int(b.trial_days * DAY_MS) + 1                       # 무료 기간이 끝났다
    assert user.get("/api/watch").status_code == 402
    assert user.get("/", follow_redirects=False).headers["location"] == "/subscribe"
    assert user.get("/subscribe").status_code == 200 and user.get("/api/me").status_code == 200       # 결제 화면과 내 계정은 열린다
    assert user.get("/static/util.js").status_code == 200
    assert admin.get("/api/watch").status_code == 200               # 관리자는 기한이 없다
    assert admin.get("/api/billing").json()["billing"]["admin"] is True

    assert user.post("/api/billing/order", json={"product": "nope", "method": "BANK"}).status_code == 422
    assert user.post("/api/billing/order", json={"product": "pass7", "method": "VACCOUNT"}).status_code == 422
    assert admin.post("/api/billing/order", json={"product": "pass7", "method": "BANK"}).status_code == 422
    o = user.post("/api/billing/order", json={"product": "pass7", "method": "BANK", "mobile": True}).json()
    no = o["orderNo"]
    assert no.startswith("CW") and pay.orders[no] == {"product": "pass7", "amount": b.pass_won}

    # 결제가 끝나기 전에는 누가 알려도, 본인이 확인해도 주지 않는다
    anon = TestClient(user.app)
    assert anon.post("/api/billing/notify", json={"orderNo": no}).json() == {"ok": False}
    assert user.post("/api/billing/check", json={"orderNo": no}).json() == {"state": "wait"}
    assert user.get("/api/watch").status_code == 402
    assert anon.post("/api/billing/notify", json={"orderNo": "CW1-unknownorder00"}).json() == {"ok": False}
    assert anon.post("/api/billing/notify", json={"orderNo": "x' OR 1=1"}).status_code == 422

    pay.paid.add(no)                                                # 결제 서버가 승인했다
    assert anon.post("/api/billing/notify", json={"orderNo": no}).json() == {"ok": True}
    v = user.get("/api/billing").json()["billing"]
    assert v["active"] and v["until_ms"] == clock.t + b.pass_days * DAY_MS          # 끝난 뒤에 샀으니 지금부터 7일
    assert user.get("/api/watch").status_code == 200 and user.get("/api/me").json()["billing"]["plan"] == "pass"
    # 같은 주문은 몇 번을 알려도 한 번만
    anon.post("/api/billing/notify", json={"orderNo": no})
    assert user.post("/api/billing/check", json={"orderNo": no}).json() == {"state": "paid"}
    assert user.get("/api/billing").json()["billing"]["until_ms"] == v["until_ms"]

    # 남은 기간이 있을 때 사면 뒤에 이어 붙는다
    no2 = user.post("/api/billing/order", json={"product": "pass7", "method": "KAKAOPAY"}).json()["orderNo"]
    pay.paid.add(no2)
    assert user.post("/api/billing/check", json={"orderNo": no2}).json() == {"state": "paid"}
    assert user.get("/api/billing").json()["billing"]["until_ms"] == v["until_ms"] + b.pass_days * DAY_MS

    clock.t = v["until_ms"] + b.pass_days * DAY_MS + 1              # 7일이 끝나면 다시 막힌다
    assert user.get("/api/watch").status_code == 402


def test_order_of_another_member_and_wrong_amount_are_not_paid(cfg, tmp_path):
    admin, user, bill, pay, clock, _ = _setup(cfg, tmp_path)
    other = TestClient(user.app)
    other.post("/signup", data=NEW | {"username": "tester2", "phone": "010-0000-5678"})
    no = user.post("/api/billing/order", json={"product": "credit5000", "method": "BANK"}).json()["orderNo"]
    assert no.startswith("CC")
    pay.paid.add(no)
    assert other.post("/api/billing/check", json={"orderNo": no}).json() == {"state": "none"}       # 남의 주문은 확인할 수 없다
    pay.orders[no]["amount"] = 100                                  # 결제 서버가 다른 금액이라고 답하면 주지 않는다
    assert user.post("/api/billing/check", json={"orderNo": no}).json() == {"state": "wait"}
    pay.orders[no]["amount"] = 5000
    assert user.post("/api/billing/check", json={"orderNo": no}).json() == {"state": "paid"}
    assert user.get("/api/billing").json()["billing"]["credit_won"] == 5000
    assert other.get("/api/billing").json()["billing"]["credit_won"] == 0


def test_ai_calls_take_credit_and_failures_give_it_back(cfg, tmp_path):
    price = cfg.live.server.billing.ai_price_won
    plan = json.dumps({"x": 1})
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path, [FakeStream(["답 ", "입니다."]), FakeStream([], fail=RuntimeError("boom"))])
    assert admin.post("/api/advisor/key", json={"key": KEY}).json()["ready"] is True        # 서버(대표 관리자) 키
    uid = user.get("/api/me").json()["user"]["id"]

    st = user.get("/api/advisor").json()
    assert st["ready"] is False and st["key_hint"] is None                                  # 충전금도 자기 키도 없으면 못 쓴다
    r = user.post(f"/api/advisor/{SYM}/ask", json={"question": "어때?"})
    assert "event: error" in r.text and "충전" in r.text and fc.calls == []
    assert user.get("/api/advisor").json()["pay"]["credit_won"] == 0

    bill.adjust(uid, won=price["ask"] * 2)
    st = user.get("/api/advisor").json()
    assert st["ready"] is True and st["credit"] is True and st["key_hint"] is None and "충전금" in st["notice"]      # 서버 키 끝자리는 보이지 않는다
    r = user.post(f"/api/advisor/{SYM}/ask", json={"question": "어때?"})
    assert "event: done" in r.text and bill.balance(uid) == price["ask"]                    # 답을 받았으니 한 번 값이 빠졌다
    r = user.post(f"/api/advisor/{SYM}/ask", json={"question": "다시"})
    assert "event: error" in r.text and bill.balance(uid) == price["ask"]                   # 실패하면 돌려준다
    kinds = [x["kind"] for x in user.get("/api/billing").json()["ledger"]]
    assert kinds.count("use") == 2 and kinds.count("back") == 1

    # 회원은 키를 등록하지 않는다(2026-12-17 지시: 키 없이 충전금으로)
    r = user.post("/api/advisor/key", json={"key": KEY[:-1] + "b"})
    assert r.status_code == 422 and "필요가 없습니다" in r.json()["detail"]
    st = user.get("/api/advisor").json()
    assert st["key_form"] is False and st["pay"]["credit_won"] == bill.balance(uid) and st["pay"]["prices"]["advice"] == price["advice"]
    assert "부과" in st["notice"]
    a = user.get("/api/advice").json()["status"]
    assert a["pay"]["prices"]["advice"] == 1000 and a["key_form"] is False
    # 관리자(대표)는 충전금과 상관없다
    st = admin.get("/api/advisor").json()
    assert st["credit"] is False and st["key_form"] is True and st["pay"] is None


def test_advisor_charge_rules(cfg, tmp_path):
    """자동 호출은 충전금으로 받지 않고, AI투자조언 한 번 값은 설정에서 온다."""
    from app.api.billing import Meter
    from app.common import actor
    from app.live.advisor import AdvisorError

    price = cfg.live.server.billing.ai_price_won
    bill = Billing(cfg.live.server.billing, tmp_path / "b.sqlite", FakePay(), Clock())
    svc = AdvisorService(cfg.live.advisor, tmp_path / "a.sqlite", tmp_path / "advisor_key", env={})
    svc.meter = Meter(bill)
    svc.set_key(KEY)                                                # 서버 키(대표 관리자 = uid 0)
    assert svc.charge("advice") is None                             # 대표 관리자는 차감 없음
    with actor.scope(7):
        assert svc.credit_mode() is False and svc.charge("advice") is None      # 충전금 없음 → 충전금 방식 아님(키 없음 안내로 간다)
        bill.adjust(7, won=price["advice"] + price["ask"])
        assert svc.credit_mode() is True
        with pytest.raises(AdvisorError):
            svc.charge("advice", auto=True)                         # 감시가 부른 자동 재분석
        assert bill.balance(7) == price["advice"] + price["ask"]
        fee = svc.charge("advice")
        assert bill.balance(7) == price["ask"]
        svc.refund(fee)
        assert bill.balance(7) == price["advice"] + price["ask"]


def test_admin_adjusts_period_and_credit(cfg, tmp_path):
    admin, user, bill, pay, clock, _ = _setup(cfg, tmp_path)
    uid = user.get("/api/me").json()["user"]["id"]
    row = lambda d: next(u for u in d["users"] if u["id"] == uid)
    assert admin.get("/api/admin/users").json()["billing"] is True
    before = user.get("/api/billing").json()["billing"]["until_ms"]
    d = admin.post(f"/api/admin/users/{uid}/billing", json={"days": 2, "won": 3000}).json()
    assert row(d)["billing"] == {"until_ms": before + 2 * DAY_MS, "credit_won": 3000, "active": True, "days_left": cfg.live.server.billing.trial_days + 2, "notified": False}   # 무료 3일 + 2일
    assert admin.post(f"/api/admin/users/{uid}/billing", json={"won": -5000}).status_code == 422       # 0 아래로는 못 뺀다
    assert admin.post(f"/api/admin/users/{uid}/billing", json={"days": 99999}).status_code == 422
    assert admin.post("/api/admin/users/999/billing", json={"days": 1}).status_code == 404
    assert user.post(f"/api/admin/users/{uid}/billing", json={"won": 99999}).status_code in (403, 404)   # 회원은 못 한다
    d = admin.post(f"/api/admin/users/{uid}/billing", json={"days": -30}).json()                        # 환불 뒤 회수
    assert row(d)["billing"]["active"] is False and user.get("/api/watch").status_code == 402


def test_terms_are_public_and_show_company(cfg, tmp_path):
    admin, user, *_ = _setup(cfg, tmp_path)
    co, b = cfg.live.server.company, cfg.live.server.billing
    anon = TestClient(user.app)
    for path in ("/terms", "/privacy", "/refund"):
        r = anon.get(path)
        assert r.status_code == 200 and co.name in r.text and co.biz_no in r.text and co.ceo in r.text
    assert f"{b.pass_won:,}원" in anon.get("/terms").text and "투자 자문" in anon.get("/terms").text
    assert co.biz_no in anon.get("/login").text and "/privacy" in anon.get("/login").text
    assert anon.get("/subscribe", follow_redirects=False).status_code in (303, 401)
    assert anon.get("/api/billing").status_code == 401


def test_storypay_signature_matches_public_key(cfg, tmp_path):
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    import base64

    sp = StoryPay(cfg.live.server.billing, tmp_path / "k.pem")
    sig = sp.sign("CW1-abcdef0123456789", "tester1", "pass7", 9900, 1_800_000_000)
    pub = load_der_public_key(base64.b64decode(sp.public_key()))
    pub.verify(base64.b64decode(sig), b"CW1-abcdef0123456789|tester1|pass7|9900|1800000000")       # 틀리면 예외
    assert StoryPay(cfg.live.server.billing, tmp_path / "k.pem").public_key() == sp.public_key()   # 키는 한 번 만들어 계속 쓴다


def test_refund_only_unused_paid_credit_goes_to_mail(cfg, tmp_path):
    price = cfg.live.server.billing.ai_price_won
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path, [FakeStream(["답"])])
    admin.post("/api/advisor/key", json={"key": KEY})
    uid = user.get("/api/me").json()["user"]["id"]
    v = user.get("/api/billing").json()["billing"]
    assert v["refundable_won"] == 0 and v["refund_mail"] == "jdgp@jdgp.co.kr" and v["refund_days"] == 1 and v["refund_fee"] == 1000
    assert user.post("/api/billing/refund").status_code == 422                     # 충전한 것이 없다

    bill.adjust(uid, won=3000)                                                      # 관리자가 넣어 준 금액은 환불 대상이 아니다
    assert user.get("/api/billing").json()["billing"]["refundable_won"] == 0
    no = user.post("/api/billing/order", json={"product": "credit5000", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(no)
    user.post("/api/billing/check", json={"orderNo": no})
    no2 = user.post("/api/billing/order", json={"product": "pass7", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(no2)
    user.post("/api/billing/check", json={"orderNo": no2})                         # 이용권은 환불 대상이 아니다
    assert user.get("/api/billing").json()["billing"]["refundable_won"] == 5000
    assert "event: done" in user.post(f"/api/advisor/{SYM}/ask", json={"question": "어때?"}).text     # 300원 사용 → 7,700원 남음
    assert user.get("/api/billing").json()["billing"]["refundable_won"] == 5000     # 쓴 만큼은 넣어 준 금액에서 빠진 것으로 본다

    pay.mail_down = True                                                            # 메일을 보내지 못하면 되돌린다
    r = user.post("/api/billing/refund")
    assert r.status_code == 422
    assert bill.balance(uid) == 8000 - price["ask"] and user.get("/api/billing").json()["billing"]["refund_open"] is None
    pay.mail_down = False
    d = user.post("/api/billing/refund").json()
    assert d["amount"] == 5000 and d["req_no"].startswith("CR") and bill.balance(uid) == 3000 - price["ask"]
    assert (d["fee"], d["net"]) == (1000, 4000)                                    # 거래수수료 1,000원을 빼고 환불(2026-12-19 지시)
    req, login, amount, detail = pay.refunds[-1]
    assert (login, amount) == (NEW["username"], 5000) and no in detail and no2 not in detail
    assert "실제 환불(결제 취소) 금액 4,000원" in detail                           # 담당자 메일에 실제로 취소할 금액이 보인다
    assert a_fee_ok(admin)
    v = d["billing"]
    assert v["refund_open"]["amount"] == 5000 and v["refundable_won"] == 0
    assert user.post("/api/billing/refund").status_code == 422                     # 처리 중에는 또 못 한다

    a = admin.get("/api/admin/users").json()
    assert a["refunds"][0]["status"] == "REQUESTED" and a["refunds"][0]["username"] == NEW["username"]
    assert user.post(f"/api/admin/refunds/{req}/done").status_code in (403, 404)
    a = admin.post(f"/api/admin/refunds/{req}/reject").json()                       # 거절하면 돌려준다
    assert a["refunds"][0]["status"] == "REJECTED" and bill.balance(uid) == 8000 - price["ask"]
    assert admin.post(f"/api/admin/refunds/{req}/done").status_code == 422          # 이미 처리됨
    req2 = user.post("/api/billing/refund").json()["req_no"]
    admin.post(f"/api/admin/refunds/{req2}/done")
    v = user.get("/api/billing").json()["billing"]
    assert v["refund_open"] is None and v["refundable_won"] == 0 and bill.balance(uid) == 3000 - price["ask"]
    page = TestClient(user.app).get("/refund").text
    assert "1영업일" in page and "jdgp@jdgp.co.kr" in page and "거래수수료 1,000원" in page and "9,000원 환불" in page
    assert "거래수수료 1,000원" in TestClient(user.app).get("/terms").text


def test_refund_request_pushes_to_primary_admin(cfg, tmp_path, monkeypatch):
    """접수된 환불 요청만 대표 관리자 휴대폰으로 바로 알린다. 회원 정보는 싣지 않는다."""
    _, user, bill, pay, clock, _ = _setup(cfg, tmp_path)
    push, got, ev = user.app.state.push, [], threading.Event()
    monkeypatch.setattr(type(push), "ready", property(lambda self: True))
    monkeypatch.setattr(push, "send", lambda payload, **kw: (got.append((payload, kw)), ev.set()))
    no = user.post("/api/billing/order", json={"product": "credit5000", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(no)
    user.post("/api/billing/check", json={"orderNo": no})
    pay.mail_down = True
    assert user.post("/api/billing/refund").status_code == 422 and not ev.wait(0.2) and got == []
    pay.mail_down = False
    d = user.post("/api/billing/refund").json()
    assert ev.wait(3) and len(got) == 1
    payload, kw = got[0]
    assert kw == {"owner": 0} and payload["url"] == "/admin#req"
    assert "4,000원" in payload["body"] and "1영업일" in payload["body"]
    text = json.dumps(payload, ensure_ascii=False)
    assert NEW["username"] not in text and NEW["name"] not in text and d["req_no"] not in text


def a_fee_ok(admin) -> bool:
    return all(r["fee"] == 1000 for r in admin.get("/api/admin/users").json()["refunds"])


def test_refund_blocked_when_unused_credit_is_not_above_fee(cfg, tmp_path):
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path, [FakeStream(["답"])])
    uid = user.get("/api/me").json()["user"]["id"]
    no = user.post("/api/billing/order", json={"product": "credit5000", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(no)
    user.post("/api/billing/check", json={"orderNo": no})
    bill.charge(uid, 4000, "AI투자조언")                                            # 1,000원만 남음 = 수수료와 같다
    r = user.post("/api/billing/refund")
    assert r.status_code == 422 and "거래수수료" in r.text and bill.balance(uid) == 1000 and not getattr(pay, "refunds", [])


def test_auto_condition_check_stops_after_expiry_and_resumes(cfg, tmp_path):
    """이용 기간이 끝난 회원의 조건 자동 확인은 쉬고, 다시 늘리면 설정 그대로 이어서 돈다. 관리자는 그대로 돈다."""
    admin, user, bill, _, clock, _ = _setup(cfg, tmp_path)
    agent, uid = user.app.state.agent, user.get("/api/me").json()["user"]["id"]
    for c in (admin, user):
        assert c.post("/api/alerts/cond/u1", json={"enabled": True, "interval_min": 5}).status_code == 200
    now = T0 + 10 * 60_000
    ran = lambda t: sorted(d["uid"] for d in agent.cond_auto_check(t)[1] if d["cond"].id == "u1")
    assert ran(now) == [0, uid]
    clock.t += int(cfg.live.server.billing.trial_days * DAY_MS) + 1
    assert ran(now + 5 * 60_000) == [0]
    bill.adjust(uid, days=1)
    assert ran(now + 10 * 60_000) == [0, uid]
