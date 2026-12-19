"""주소 나누기(홈페이지 ↔ 이용 화면)와 관리자 대시보드 테스트.

홈페이지 주소(coininvest.co.kr · www)에서는 소개 화면만 보이고 이용 화면은 r.coininvest.co.kr 에서 연다. 로그인 쿠키는 세 주소가 함께 쓴다.
결제 서버는 가짜(FakePay)이고 아이디·이름은 테스트용 임의 값이다.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.auth import safe_next

from test_accounts import NEW, _app
from test_auth import PW
from test_billing import _setup

WWW, APEX, APP = "https://www.coininvest.co.kr", "https://coininvest.co.kr", "https://r.coininvest.co.kr"


def test_home_hosts_show_landing_and_send_app_pages_to_app_host(cfg, tmp_path):
    site = cfg.live.server.site
    assert site.app_url == APP and "coininvest.co.kr" in site.home_hosts and "www.coininvest.co.kr" in site.home_hosts
    app, _ = _app(cfg, tmp_path)
    c = TestClient(app, follow_redirects=False)
    for home in (WWW, APEX):
        r = c.get(f"{home}/")
        assert r.status_code == 200 and f'href="{APP}/signup"' in r.text and f'href="{APP}/login"' in r.text and "/static/app.js" not in r.text
        assert c.get(f"{home}/login").headers["location"] == f"{APP}/login"            # 로그인·가입·결제 화면은 이용 화면 주소에서
        assert c.get(f"{home}/subscribe?pay=done&order=CW1-abc").headers["location"] == f"{APP}/subscribe?pay=done&order=CW1-abc"
        assert c.get(f"{home}/admin").headers["location"] == f"{APP}/login?next=/admin"  # 로그인 전 관리자 주소 → 로그인 뒤 돌아온다
        assert c.get(f"{home}/terms").status_code == 200 and c.get(f"{home}/api/watch").status_code == 401
    assert c.get(f"{APP}/").headers["location"] == "/login"                             # 이용 화면 주소의 첫 화면은 소개가 아니라 로그인
    assert c.get(f"{APP}/admin").headers["location"] == "/login?next=/admin"
    assert c.post(f"{WWW}/api/billing/notify", json={"orderNo": "CW1-none"}).status_code != 303      # 결제 서버 통보는 www 그대로 받는다


def test_login_returns_to_wanted_page_and_cookie_is_shared(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = TestClient(app, follow_redirects=False)
    assert 'name="next" value="/admin"' in c.get(f"{APP}/login?next=/admin").text
    r = c.post(f"{APP}/login", data={"username": "admin", "password": PW, "next": "/admin"})
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert "domain=.coininvest.co.kr" in r.headers["set-cookie"].lower()
    assert c.get(f"{APP}/admin").status_code == 200 and c.get(f"{WWW}/admin").status_code == 200 and c.get(f"{APEX}/admin").status_code == 200
    assert "/static/app.js" in c.get(f"{APP}/").text                                    # 이용 화면 주소 = 앱
    home = c.get(f"{WWW}/").text                                                        # 홈페이지 주소 = 로그인해도 소개 화면
    assert "/static/app.js" not in home and "내 화면으로" in home and f'href="{APP}/"' in home
    assert c.get(f"{WWW}/api/admin/users").status_code == 200                           # 관리자 화면이 쓰는 주소는 홈페이지 주소에서도 열린다
    out = c.post(f"{APP}/logout")
    assert out.headers["set-cookie"].lower().count("max-age=0") == 2                    # 예전 쿠키와 함께 쓰는 쿠키를 둘 다 지운다
    c.cookies.clear()
    assert c.get(f"{APP}/admin").headers["location"] == "/login?next=/admin"


def test_login_on_home_host_goes_to_app_host_and_next_stays_inside(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = TestClient(app, follow_redirects=False)
    assert c.post(f"{WWW}/login", data={"username": "admin", "password": PW}).headers["location"] == f"{APP}/"
    assert c.post(f"{APP}/login", data={"username": "admin", "password": PW, "next": "//evil.example/x"}).headers["location"] == "/"
    assert c.post(f"{WWW}/signup", data=NEW).headers["location"] == f"{APP}/"
    assert safe_next("/admin#pay") == "/admin#pay" and safe_next("https://evil.example") == "/" and safe_next("/\\evil") == "/"
    assert safe_next(None) == "/" and safe_next("/a\nb") == "/"
    local = TestClient(app, follow_redirects=False)                                     # 다른 주소(로컬 PC)에서는 아무것도 바뀌지 않는다
    r = local.post("/login", data={"username": "admin", "password": PW})
    assert r.headers["location"] == "/" and "domain=" not in r.headers["set-cookie"].lower()


def test_admin_dashboard_numbers(cfg, tmp_path):
    b = cfg.live.server.billing
    admin, user, bill, pay, clock, _ = _setup(cfg, tmp_path)
    uid = user.get("/api/me").json()["user"]["id"]
    user.get("/api/billing")                                                            # 무료 기간 시작
    paid = user.post("/api/billing/order", json={"product": "pass7", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(paid)
    assert user.post("/api/billing/check", json={"orderNo": paid}).json()["state"] == "paid"
    credit = user.post("/api/billing/order", json={"product": "credit5000", "method": "BANK"}).json()["orderNo"]
    pay.paid.add(credit)
    user.post("/api/billing/check", json={"orderNo": credit})
    bill.charge(uid, 1000, "AI투자조언")
    bill.charge(uid, 300, "논의·의견")
    bill.refund(uid, 300, "논의·의견 실패 환급")                                          # 실패해서 돌려준 호출은 세지 않는다
    stuck = user.post("/api/billing/order", json={"product": "pass7", "method": "BANK"}).json()["orderNo"]

    d = admin.get("/api/admin/users").json()
    assert d["stuck"] == [] and d["stuck_min"] == b.stuck_order_min                     # 방금 연 주문은 아직 '미완료'가 아니다
    clock.t += (b.stuck_order_min + 1) * 60_000
    d = admin.get("/api/admin/users").json()
    row = next(u for u in d["users"] if u["id"] == uid)
    assert row["plan"] == "pass" and row["billing"]["credit_won"] == 4000
    assert row["billing"]["days_left"] == round(b.trial_days + b.pass_days - (b.stuck_order_min + 1) / 1440, 1)
    assert row["stats"] == {"paid_won": b.pass_won + 5000, "paid_n": 2, "passes": 1, "ai_n": 1, "ai_won": 1000}
    assert row["last_seen_ms"] and row["last_login_ms"]
    assert d["sums"]["all"] == {"won": b.pass_won + 5000, "n": 2, "pass_won": b.pass_won, "credit_won": 5000}
    assert d["sums"]["today"]["won"] == b.pass_won + 5000 and d["pay_series"][-1] == {"day": d["pay_series"][-1]["day"], "won": b.pass_won + 5000, "n": 2}
    assert len(d["pay_series"]) == 14 and d["credit_total"] == 4000 and d["ai"]["all_n"] == 1 and d["ai"]["d7_won"] == 1000
    assert [p["order_no"] for p in d["paid"]] == [credit, paid] and d["paid"][0]["username"] == NEW["username"]
    assert [p["order_no"] for p in d["stuck"]] == [stuck] and d["stuck"][0]["name"] == NEW["name"]
    kinds = [(x["username"], x["kind"]) for x in d["logins"]]
    assert (NEW["username"], "signup") in kinds and ("admin", "login") in kinds and d["logins"][0]["kind_name"]
    assert next(u for u in d["users"] if u["role"] == "admin").get("stats") is None     # 관리자는 이용권·충전금이 없다

    r = admin.post(f"/api/admin/orders/{stuck}/check").json()                           # 결제 서버에도 미완료면 주지 않는다
    assert r["state"] == "wait" and [p["order_no"] for p in r["stuck"]] == [stuck]
    pay.paid.add(stuck)                                                                 # 승인 통보를 놓친 결제: 다시 확인하면 그때 지급
    r = admin.post(f"/api/admin/orders/{stuck}/check").json()
    assert r["state"] == "paid" and r["stuck"] == [] and r["sums"]["all"]["n"] == 3
    assert next(u for u in r["users"] if u["id"] == uid)["stats"]["passes"] == 2
    assert admin.post(f"/api/admin/orders/{stuck}/check").json()["sums"]["all"]["n"] == 3     # 두 번 눌러도 한 번만

    h = admin.get(f"/api/admin/users/{uid}/history").json()
    assert {o["order_no"]: o["status"] for o in h["orders"]} == {paid: "PAID", credit: "PAID", stuck: "PAID"}
    assert [x["kind"] for x in h["ledger"]].count("buy") == 3 and h["ledger"][-1]["kind"] == "trial"
    assert admin.get("/api/admin/users/999/history").status_code == 404
    for path in ("/api/admin/users", f"/api/admin/users/{uid}/history"):                 # 회원은 볼 수 없다
        assert user.get(path).status_code == 403
    assert user.post(f"/api/admin/orders/{stuck}/check").status_code == 403


def test_last_seen_is_written_only_every_few_minutes(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    user = TestClient(app)
    user.post("/signup", data=NEW, follow_redirects=False)
    acc = app.state.accounts
    uid = user.get("/api/me").json()["user"]["id"]
    first = next(u for u in acc.list() if u["id"] == uid)["last_seen_ms"]
    assert first and [x["kind"] for x in acc.logins()] == ["signup"]
    user.get("/api/me")
    assert next(u for u in acc.list() if u["id"] == uid)["last_seen_ms"] == first       # 바로 다시 와도 고쳐 적지 않는다
    acc._seen[uid] -= cfg.live.server.auth.seen_write_min * 60_000 + 1
    user.get("/api/me")
    assert next(u for u in acc.list() if u["id"] == uid)["last_seen_ms"] >= first
    assert acc._seen[uid] >= first


def test_scan_pack_needs_tool_token_and_never_calls_model(cfg, tmp_path, monkeypatch):
    from test_advisor import SYM
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path)
    agent = admin.app.state.agent
    agent.rows[SYM] = {"price": 100.0, "turnover_24h": 5e7, "rvol_1h": 3.0, "chg_1h": 2.0, "oi_chg_1h": 4.0}
    agent.rows["LOWUSDT"] = {"price": 1.0, "turnover_24h": 10.0, "rvol_1h": 9.0, "chg_1h": 9.0}       # 거래대금이 작아 빠진다
    guest = TestClient(admin.app, follow_redirects=False)
    assert guest.get("/api/tool/scan-pack").status_code == 404                           # 비밀값이 서버에 없으면 닫혀 있다
    token = "t" * 40
    monkeypatch.setenv("COIN_RADAR_TOOL_TOKEN", token)
    assert guest.get("/api/tool/scan-pack").status_code == 404
    assert guest.get("/api/tool/scan-pack", headers={"X-Tool-Token": "x" * 40}).status_code == 404
    assert admin.get("/api/tool/scan-pack").status_code == 404                           # 관리자 로그인으로도 열리지 않는다(도구 전용)
    d = guest.get("/api/tool/scan-pack?top=5", headers={"X-Tool-Token": token}).json()
    assert d["eligible"] == 1 and d["top"] == 1 and [p["symbol"] for p in d["packs"]] == [SYM]
    p = d["packs"][0]
    assert p["rank"] == 3.0 + 2.0 + 2.0 and "error" not in p, p.get("error")
    assert p["long"].startswith("[포지션] 롱") and p["short"].startswith("[포지션] 숏") and "아직 진입 전" in p["long"]
    assert p["common"].startswith(f"[관측 자료] {SYM}") and "[최근 확정 5분봉" in p["common"] and "[최근 확정 5분봉" not in p["long"]
    assert fc.calls == []                                                               # 모델 호출 없음
