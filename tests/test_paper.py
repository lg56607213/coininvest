"""모의 투자 장부(app.live.paper) 테스트. 거래소 주문은 없고, 가짜 자산·가짜 가격으로 규칙(진입·1차/2차 손절·익절·기한)만 확인한다."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.live.paper import PaperBook, PaperError

from test_billing import _setup

SYM = "AAAUSDT"


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self) -> int:
        return self.t


def _book(cfg, tmp_path):
    clock = Clock()
    return PaperBook(tmp_path / "p.sqlite", cfg.live.paper, clock), clock, cfg.live.paper


def test_long_tp1_then_stop_moves_to_entry_then_tp2(cfg, tmp_path):
    book, clock, c = _book(cfg, tmp_path)
    t = book.place({"symbol": SYM, "side": "long", "entry": 100, "stop": 98, "tp1": 103, "tp2": 106, "score": 7.2, "prob": 55}, 100.0)
    risk = c.start_equity_usdt * c.risk_pct / 100
    assert t["status"] == "open" and t["fill_price"] == 100.0 and t["qty"] == pytest.approx(risk / 2)      # 수량 = 위험액 ÷ 손절 폭
    assert book.step({SYM: 101.0}) == []                                                # 아무 가격에도 닿지 않음
    ev = book.step({SYM: 103.5})
    t = ev[0]["trade"]
    assert [e["what"] for e in ev] == ["tp1"] and t["qty_open"] == pytest.approx(t["qty"] * (1 - c.tp1_frac)) and t["stop"] == 100.0
    assert t["legs"][0]["price"] == 103                                                 # 익절은 정한 가격으로 체결(더 유리하게 잡지 않는다)
    ev = book.step({SYM: 106.4})
    t = ev[0]["trade"]
    assert ev[0]["what"] == "tp2" and t["status"] == "closed" and t["exit_reason"] == "tp2"
    q, fee = t["qty"], c.fee_pct / 100
    want = q / 2 * 3 + q / 2 * 6 - (q / 2 * (100 + 103) + q / 2 * (100 + 106)) * fee
    assert t["realized_usdt"] == pytest.approx(want)
    v = book.view()
    assert v["equity_usdt"] == pytest.approx(c.start_equity_usdt + want, abs=0.01) and v["total"]["n"] == 1 and v["total"]["tp1_rate"] == 100.0
    assert v["by_score"]["7점대"]["n"] == 1 and v["by_side"]["long"]["ai_prob_avg"] == 55 and v["live"] == []


def test_second_stop_at_entry_after_tp1_and_first_stop_uses_worse_price(cfg, tmp_path):
    book, clock, c = _book(cfg, tmp_path)
    book.place({"symbol": SYM, "side": "short", "entry": 50, "stop": 51, "tp1": 48, "tp2": 46}, 50.0)
    book.step({SYM: 47.9})
    ev = book.step({SYM: 50.2})                                                          # 1차 익절 뒤 진입가로 옮긴 손절(2차 손절)
    t = ev[0]["trade"]
    assert ev[0]["what"] == "stop2" and t["exit_reason"] == "stop2" and t["realized_usdt"] > 0 and t["legs"][1]["price"] == 50.2
    book.place({"symbol": "BBBUSDT", "side": "long", "entry": 10, "stop": 9.5, "tp1": 11}, 10.0)
    ev = book.step({"BBBUSDT": 9.2})                                                     # 손절가를 건너뛰어 내려갔으면 그 가격으로 정리
    t = ev[0]["trade"]
    assert ev[0]["what"] == "stop" and t["legs"][0]["price"] == 9.2 and t["realized_usdt"] < -t["risk_usdt"]
    assert book.view()["total"]["wins"] == 1 and book.view()["total"]["n"] == 2


def test_pending_fills_at_entry_or_expires_and_time_exit(cfg, tmp_path):
    book, clock, c = _book(cfg, tmp_path)
    t = book.place({"symbol": SYM, "side": "long", "entry": 95, "stop": 93, "tp1": 99}, 100.0)      # 눌림을 기다리는 진입
    assert t["status"] == "pending" and book.step({SYM: 96.0}) == []
    ev = book.step({SYM: 94.8})
    assert ev[0]["what"] == "fill" and ev[0]["trade"]["fill_price"] == 95                 # 지정가는 정한 가격으로 체결
    clock.t += int(c.max_hold_hours * 3_600_000) + 1
    ev = book.step({SYM: 96.0})
    assert ev[0]["what"] == "time" and ev[0]["trade"]["legs"][0]["price"] == 96.0
    book.place({"symbol": SYM, "side": "short", "entry": 105, "stop": 107, "tp1": 101}, 100.0)
    assert book.step({}) == []                                                           # 가격이 없으면 건드리지 않는다
    clock.t += int(c.pending_ttl_min * 60_000) + 1
    ev = book.step({})
    assert ev[0]["what"] == "expired" and book.view()["unfilled"] == 1 and book.view()["total"]["n"] == 1


def test_place_rejects_bad_orders(cfg, tmp_path):
    book, clock, c = _book(cfg, tmp_path)
    ok = {"symbol": SYM, "side": "long", "entry": 100, "stop": 98, "tp1": 103}
    for bad, price in (({**ok, "stop": 101}, 100.0), ({**ok, "tp1": 99}, 100.0), ({**ok, "side": "buy"}, 100.0), (ok, None), (ok, 97.0),
                       ({**ok, "entry": "x"}, 100.0)):
        with pytest.raises(PaperError):
            book.place(bad, price)
    t = book.place({**ok, "stop": 99.99, "tp2": 102}, 100.0)                             # 손절이 아주 가까워도 포지션 금액은 자산의 max_notional_x 배까지
    assert t["qty"] * 100 == pytest.approx(c.start_equity_usdt * c.max_notional_x) and t["tp2"] is None      # 1차보다 가까운 2차 익절가는 버린다
    with pytest.raises(PaperError):
        book.place(ok, 100.0)                                                            # 같은 종목·같은 방향은 하나만


def test_paper_tool_and_admin_routes(cfg, tmp_path, monkeypatch):
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path)
    agent = admin.app.state.agent
    agent.rows[SYM] = {"price": 100.0, "turnover_24h": 5e7}
    agent.rows["OLDUSDT"] = {"price": 5.0, "stale": True}
    guest = TestClient(admin.app, follow_redirects=False)
    token = "t" * 40
    body = {"batch": "b1", "orders": [{"symbol": SYM, "side": "long", "entry": 100, "stop": 98, "tp1": 103, "tp2": 106, "score": 7.0, "prob": 52},
                                      {"symbol": "OLDUSDT", "side": "long", "entry": 5, "stop": 4, "tp1": 6},
                                      {"symbol": SYM, "side": "short", "entry": 100, "stop": 98, "tp1": 97}]}
    assert guest.post("/api/tool/paper/place", json=body).status_code == 404              # 비밀값 없이는 없는 주소
    assert guest.get("/api/tool/paper").status_code == 404
    monkeypatch.setenv("COIN_RADAR_TOOL_TOKEN", token)
    assert admin.post("/api/tool/paper/place", json=body).status_code == 404              # 관리자 로그인으로도 열리지 않는다
    h = {"X-Tool-Token": token}
    placed = guest.post("/api/tool/paper/place", json=body, headers=h).json()["placed"]
    assert [x["ok"] for x in placed] == [True, False, False] and "지금 가격" in placed[1]["error"]      # 오래된 값으로는 진입하지 않는다
    v = guest.get("/api/tool/paper", headers=h).json()
    assert len(v["live"]) == 1 and v["live"][0]["price"] == 100.0 and v["live"][0]["batch"] == "b1"
    assert user.get("/api/admin/paper").status_code == 403 and guest.get("/api/admin/paper").status_code == 401
    assert admin.get("/api/admin/paper").json()["live"][0]["symbol"] == SYM
    agent.rows[SYM]["price"] = 101.0
    d = admin.post(f"/api/admin/paper/{v['live'][0]['id']}/close").json()
    assert d["live"] == [] and d["closed"][0]["exit_reason"] == "manual" and d["closed"][0]["realized_usdt"] > 0
    assert admin.post(f"/api/admin/paper/{v['live'][0]['id']}/close").status_code == 422
    assert fc.calls == []                                                               # 모델 호출 없음


def test_leverage_margin_and_rule(cfg, tmp_path):
    book, clock, c = _book(cfg, tmp_path)
    eq = c.start_equity_usdt
    t = book.place({"symbol": SYM, "side": "short", "entry": 100, "stop": 102, "tp1": 96, "leverage": 10, "margin_pct": 10}, 100.0, "b1", "매수세·미결제약정·펀딩비")
    assert t["leverage"] == 10 and t["margin_usdt"] == pytest.approx(eq * 0.1) and t["qty"] * 100 == pytest.approx(eq)      # 증거금 × 배율 = 포지션 금액
    with pytest.raises(PaperError, match="청산"):
        book.place({"symbol": "BBBUSDT", "side": "long", "entry": 100, "stop": 95, "tp1": 110, "leverage": 20}, 100.0)      # 20배면 5% 전에 청산
    with pytest.raises(PaperError, match="배율"):
        book.place({"symbol": "BBBUSDT", "side": "long", "entry": 100, "stop": 99, "tp1": 110, "leverage": c.max_leverage + 1}, 100.0)
    for i in range(3):
        book.place({"symbol": f"C{i}USDT", "side": "long", "entry": 100, "stop": 99, "tp1": 110, "leverage": 2, "margin_pct": 30}, 100.0, "b1", "마음대로")
    with pytest.raises(PaperError, match="증거금"):
        book.place({"symbol": "DDDUSDT", "side": "long", "entry": 100, "stop": 99, "tp1": 110, "leverage": 2, "margin_pct": 30}, 100.0)      # 10% + 90% 사용 중
    book.step({SYM: 95.5})
    v = book.view()
    assert list(v["by_rule"]) == ["마음대로", "매수세·미결제약정·펀딩비"] and v["by_rule"]["매수세·미결제약정·펀딩비"]["n"] == 1 and v["by_rule"]["마음대로"]["live"] == 3
    assert v["margin_used_usdt"] == pytest.approx(eq * 0.9) and v["live"][0]["rule"] == "마음대로"


def test_each_member_has_own_book_rule_and_reset_starts_over(cfg, tmp_path, monkeypatch):
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path)
    c, agent = cfg.live.paper, admin.app.state.agent
    assert c.members is False and user.get("/api/me").json()["paper"] is False and admin.get("/api/me").json()["paper"] is True
    assert user.get("/api/paper").status_code == 404 and user.post("/api/paper/reset").status_code == 404      # 기본: 관리자에게만 열려 있다
    assert admin.get("/api/paper").status_code == 200
    token = "t" * 40
    monkeypatch.setenv("COIN_RADAR_TOOL_TOKEN", token)
    guest, h = TestClient(admin.app, follow_redirects=False), {"X-Tool-Token": token}
    me_name = user.get("/api/me").json()["user"]["username"]
    assert guest.post("/api/tool/paper/share", json={"viewer": me_name}).status_code == 404
    assert guest.post("/api/tool/paper/share", json={"viewer": "nobody-x"}, headers=h).status_code == 422
    assert len(guest.post("/api/tool/paper/share", json={"viewer": me_name}, headers=h).json()["shares"]) == 1      # 대표 장부를 이 회원에게 보기 전용으로
    assert user.get("/api/me").json()["paper"] is True
    sv = user.get("/api/paper").json()
    assert sv["readonly"] is True and sv["uid"] == 0 and sv["owner_name"]
    for path, kw in (("/api/paper/reset", {}), ("/api/paper/start", {})):
        assert user.post(path, **kw).status_code == 404                                   # 보기만 된다
    assert user.put("/api/paper/rule", json={"text": "x"}).status_code == 404 and admin.get("/api/paper").json()["rule"] == ""
    assert guest.post("/api/tool/paper/share", json={"viewer": me_name, "on": False}, headers=h).json()["shares"] == []
    assert user.get("/api/paper").status_code == 404 and admin.get("/api/paper").json()["readonly"] is False
    monkeypatch.setattr(c, "members", True)                                              # 회원에게 연 뒤
    assert user.get("/api/me").json()["paper"] is True
    agent.rows[SYM] = {"price": 100.0}
    uid = user.get("/api/me").json()["user"]["id"]
    v = user.get("/api/paper").json()
    assert v["equity_usdt"] == c.start_equity_usdt and v["round"] == 1 and v["rule"] == "" and v["live"] == []
    assert user.put("/api/paper/rule", json={"text": "x" * (c.rule_chars + 1)}).status_code == 422
    rule = "매수세와 미결제약정, 펀딩비를 중점으로"
    assert user.put("/api/paper/rule", json={"text": rule}).json()["rule"] == rule
    accts = guest.get("/api/tool/paper/accounts", headers=h).json()["accounts"]
    assert [(a["uid"], a["rule"]) for a in accts] == [(0, ""), (uid, rule)]                         # 운영자 도구가 회원의 기준을 읽는다
    order = {"symbol": SYM, "side": "long", "entry": 100, "stop": 98, "tp1": 103, "tp2": 106, "leverage": 5}
    for u in (uid, 0):                                                                    # 회원 장부와 관리자 장부에 같은 종목을 따로
        assert guest.post("/api/tool/paper/place", json={"uid": u, "orders": [order]}, headers=h).json()["placed"][0]["ok"]
    mine = user.get("/api/paper").json()
    assert len(mine["live"]) == 1 and mine["live"][0]["rule"] == rule                       # 조건을 따로 주지 않으면 회원이 적어 둔 기준이 붙는다
    other = admin.get("/api/paper").json()["live"][0]
    assert other["id"] != mine["live"][0]["id"] and user.post(f"/api/paper/{other['id']}/close").status_code == 422      # 남의 건은 못 닫는다
    admin.app.state.paper.step({SYM: 103.0})
    admin.app.state.paper.step({SYM: 106.0})
    done = user.get("/api/paper").json()
    assert done["total"]["n"] == 1 and done["return_pct"] > 0 and done["equity_usdt"] > c.start_equity_usdt
    assert guest.post("/api/tool/paper/place", json={"uid": uid, "orders": [order | {"side": "short", "stop": 102, "tp1": 97, "tp2": None}]}, headers=h).json()["placed"][0]["ok"]
    assert user.get("/api/paper").json()["request"] is None
    q = user.post("/api/paper/start").json()["request"]                                    # [모의투자 시작]: 그때의 기준으로 접수
    assert q["status"] == "waiting" and q["rule"] == rule and user.post("/api/paper/start").status_code == 422      # 처리 전에는 하나만
    assert guest.get("/api/tool/paper/requests").status_code == 404
    w = guest.get("/api/tool/paper/requests", headers=h).json()["waiting"]
    assert [(x["id"], x["uid"], x["rule"]) for x in w] == [(q["id"], uid, rule)]
    assert guest.post("/api/tool/paper/requests", json={"id": q["id"], "placed": 2, "note": "롱 2건"}, headers=h).json()["request"]["status"] == "done"
    assert guest.post("/api/tool/paper/requests", json={"id": q["id"]}, headers=h).status_code == 422
    q = user.get("/api/paper").json()["request"]
    assert q["status"] == "done" and q["placed"] == 2 and user.post("/api/paper/start").json()["request"]["status"] == "waiting"      # 끝난 뒤에는 다시 시작할 수 있다
    v = user.post("/api/paper/reset").json()                                              # 초기화: 열린 건을 닫고 처음 금액으로 다시
    assert v["round"] == 2 and v["equity_usdt"] == c.start_equity_usdt and v["live"] == [] and v["closed"] == [] and v["total"]["n"] == 0
    assert v["request"] is None and guest.get("/api/tool/paper/requests", headers=h).json()["waiting"] == []      # 초기화하면 기다리던 요청도 취소
    assert v["rule"] == rule and len(v["rounds"]) == 1 and v["rounds"][0]["equity_usdt"] == done["equity_usdt"] and v["rounds"][0]["n"] == 1
    assert v["rounds"][0]["return_pct"] == done["return_pct"]
    assert admin.get("/api/paper").json()["total"]["n"] == 1                                # 다른 회원의 장부는 그대로
    d = admin.get(f"/api/admin/paper?uid={uid}").json()
    assert d["uid"] == uid and d["round"] == 2 and {a["uid"] for a in d["accounts"]} == {0, uid}
    assert user.get(f"/api/admin/paper?uid=0").status_code == 403


def test_condition_hit_places_paper_position_without_model(cfg, tmp_path):
    """조건에 새로 걸린 종목 → 자동 진입을 켠 조건이면 그 순간 가격으로 모의 포지션이 들어간다(AI 호출 없음)."""
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path)
    agent, hook = admin.app.state.agent, admin.app.state.paper_cond
    agent.rows[SYM] = {"price": 100.0, "turnover_24h": 5e7}
    c = agent.conds.get("u1")
    done = [{"uid": 0, "cond": c, "picks": [{"symbol": SYM, "price": 100.0, "metrics": {"chg_1h": 3.2}}], "new": [SYM], "error": None, "ts": 1}]
    hook(done)                                                                           # 켜지 않은 조건은 아무 일도 없다
    assert admin.get("/api/paper").json()["live"] == []
    spec = {"cond": "u1", "enabled": True, "mode": "fixed", "side": "short", "leverage": 10, "margin_pct": 5, "stop_pct": 2, "tp1_pct": 2, "tp2_pct": 4, "interval_min": 1}
    assert user.put("/api/paper/auto", json=spec).status_code == 404                     # 자기 장부가 없는 회원은 못 쓴다
    assert admin.put("/api/paper/auto", json=spec | {"stop_pct": 10}).status_code == 422  # 10배에서 손절 10% = 청산
    assert admin.put("/api/paper/auto", json=spec | {"cond": "nope"}).status_code == 404
    v = admin.put("/api/paper/auto", json=spec).json()
    a = next(x for x in v["auto"] if x["cond"] == "u1")
    assert a["enabled"] and a["side"] == "short" and a["check_on"] and a["interval_min"] == 1
    assert agent.cond_auto.get("u1")["notify_empty"] is False                            # 새로 켠 조건은 1분마다 '조회 없음'을 울리지 않는다
    hook(done)
    t = admin.get("/api/paper").json()["live"][0]
    assert (t["symbol"], t["side"], t["status"], t["fill_price"], t["leverage"]) == (SYM, "short", "open", 100.0, 10)
    assert (round(t["stop"], 6), round(t["tp1"], 6), round(t["tp2"], 6)) == (102.0, 98.0, 96.0)
    assert round(t["margin_usdt"], 2) == 500.0 and t["batch"] == "auto:u1" and "u1" not in t["rule"] and c.name in t["rule"]
    hook(done)                                                                           # 같은 종목·같은 방향은 다시 들어가지 않는다
    assert len(admin.get("/api/paper").json()["live"]) == 1
    hook([done[0] | {"new": []}])                                                        # 새로 걸린 것이 아니면 들어가지 않는다
    book = admin.app.state.paper
    book.step({SYM: 97.9}, book._clock())                                                      # 1차 익절 → 손절가가 진입가로
    book.step({SYM: 95.9}, book._clock())                                                      # 2차 익절
    d = admin.get("/api/paper").json()
    assert d["live"] == [] and d["closed"][0]["exit_reason"] == "tp2" and d["closed"][0]["realized_usdt"] > 0
    assert admin.put("/api/paper/auto", json=spec | {"enabled": False}).json()["auto"][0]["enabled"] is False
    agent.rows[SYM]["price"] = 100.0
    hook(done)
    assert admin.get("/api/paper").json()["live"] == [] and fc.calls == []


def test_condition_hit_in_ai_mode_queues_signal_for_operator_tool(cfg, tmp_path, monkeypatch):
    """진입 방식 'AI 판단': 포착은 대기 목록으로만 간다. 운영자 도구가 그 종목 자료를 받아 분석한 뒤 place 로 올린다."""
    admin, user, bill, pay, clock, fc = _setup(cfg, tmp_path)
    agent, hook, book = admin.app.state.agent, admin.app.state.paper_cond, admin.app.state.paper
    agent.rows[SYM] = {"price": 100.0, "turnover_24h": 5e7}
    c = agent.conds.get("u1")
    done = [{"uid": 0, "cond": c, "picks": [{"symbol": SYM, "price": 100.0, "metrics": {"chg_1h": 3.2}}], "new": [SYM], "error": None, "ts": 1}]
    spec = {"cond": "u1", "enabled": True, "leverage": 5, "margin_pct": 5, "stop_pct": 2, "tp1_pct": 2}
    assert next(x for x in admin.put("/api/paper/auto", json=spec).json()["auto"] if x["cond"] == "u1")["mode"] == "ai"    # 기본은 AI 판단
    hook(done)
    hook(done)                                                                           # 같은 종목이 기다리는 동안은 또 올리지 않는다
    v = admin.get("/api/paper").json()
    assert v["live"] == [] and [(s["symbol"], s["status"]) for s in v["signals"]] == [(SYM, "waiting")]
    guest, token = TestClient(admin.app, follow_redirects=False), "t" * 40
    assert guest.get("/api/tool/paper/signals").status_code == 404
    monkeypatch.setenv("COIN_RADAR_TOOL_TOKEN", token)
    h = {"X-Tool-Token": token}
    w = guest.get("/api/tool/paper/signals", headers=h).json()
    assert [x["symbol"] for x in w["waiting"]] == [SYM] and [x["symbol"] for x in w["packs"]] == [SYM]
    assert guest.post("/api/tool/paper/signals", json={"ids": [w["waiting"][0]["id"]], "note": "숏 진입"}, headers=h).json() == {"done": 1}
    assert guest.get("/api/tool/paper/signals", headers=h).json()["waiting"] == []
    hook(done)                                                                           # 끝난 뒤 다시 포착되면 다시 기다린다
    real = book._clock
    book._clock = lambda: real() + 11 * 60_000                                           # 10분 안에 분석하지 못한 포착은 버린다
    assert book.signals_waiting() == [] and book.signals_recent(0)[0]["status"] == "expired" and fc.calls == []


def test_funding_is_paid_or_received_at_settlement_while_open(cfg, tmp_path):
    """보유 중 정산 시각을 지나면 수량 × 그때 가격 × 정산 직전 비율만큼: 비율이 양수면 롱이 내고 숏이 받는다."""
    book, clock, _ = _book(cfg, tmp_path)
    book.place({"symbol": SYM, "side": "long", "entry": 100, "stop": 90, "tp1": 120, "margin_pct": 10, "leverage": 2}, 100.0)      # 수량 20
    book.place({"symbol": "BBBUSDT", "side": "short", "entry": 50, "stop": 55, "tp1": 40, "margin_pct": 10, "leverage": 2}, 50.0)   # 수량 40
    t0 = clock.t
    nxt = t0 + 3_600_000
    px = {SYM: 100.0, "BBBUSDT": 50.0}
    assert book.step(px, funding={SYM: (0.001, nxt), "BBBUSDT": (0.001, nxt)}) == []          # 다음 정산 시각만 적어 둔다
    clock.t = nxt - 1000
    assert book.step(px, funding={SYM: (0.002, nxt), "BBBUSDT": (0.002, nxt)}) == []          # 정산 직전 비율 0.2%
    clock.t = nxt + 2000
    ev = book.step(px, funding={SYM: (0.0001, nxt + 28_800_000), "BBBUSDT": (0.0001, nxt + 28_800_000)})   # 정산 뒤에는 다음 회차 예상치가 온다
    assert sorted(e["what"] for e in ev) == ["funding", "funding"]
    v = book.view(px)
    lo, sh = (next(t for t in v["live"] if t["side"] == s) for s in ("long", "short"))
    assert round(lo["funding_usdt"], 4) == -4.0 and round(sh["funding_usdt"], 4) == 4.0      # 20 × 100 × 0.2% / 40 × 50 × 0.2%
    assert lo["legs"][-1]["reason"] == "funding" and lo["legs"][-1]["rate_pct"] == 0.2 and lo["status"] == "open"
    assert v["funding_usdt"] == 0.0 and round(v["equity_usdt"], 2) == 10000.0                # 낸 만큼 받은 경우 합은 0
    assert lo["fund_next_ms"] == nxt + 28_800_000 and book.step(px, funding={SYM: (0.0001, nxt + 28_800_000)}) == []   # 같은 정산을 두 번 치지 않는다
    assert book.step(px) == []                                                              # 펀딩 정보가 없으면 건드리지 않는다
