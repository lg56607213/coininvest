"""AI투자조언(app.live.advice): 되밀림 사실 계산, 조언 형식 검증, 손절가·익절가 감시, API. 모델 호출은 모의 클라이언트 — 외부로 아무것도 보내지 않는다."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live.advice import (SCHEMA, SYSTEM, AdviceBook, AdviceService, atr_pct, clean_plan, level_view, pnl_pct,
                             position_context, swing_facts, swing_text)
from app.live.leading import align, flow_facts, lead_facts, run_facts, zones

from conftest import T0
from test_advisor import KEY, FakeClient, FakeStream, _svc
from test_auth import _auth
from test_live_agent import SYM, _agent

M5 = 300_000


def _bars(closes, vols, start=T0):
    """종가·거래대금 목록 → 5분봉. 시가 = 직전 종가, 고가·저가는 시가·종가의 ±0.1%."""
    out, prev = [], closes[0]
    for i, (c, v) in enumerate(zip(closes, vols)):
        out.append([start + i * M5, prev, max(prev, c) * 1.001, min(prev, c) * 0.999, c, v])
        prev = c
    return out


def _plan(**over):
    p = {"score": 6.5, "stance": "다소 유리", "headline": "눌림 뒤 재상승 자리", "action": "유지", "action_reason": "직전 저점 위",
         "entry_suggest": {"price": 98.5, "reason": "매수 거래가 몰린 가격대 위쪽"}, "reverse_suggest": {"price": 0, "reason": ""},
         "win_prob_pct": 55, "prob_basis": "거리와 방향 근거", "stop_loss": {"price": 95.0, "reason": "직전 저점"},
         "take_profit_1": {"price": 106.0, "reason": "매물대"}, "take_profit_2": {"price": 112.0, "reason": "7일 고점"},
         "early_exit": [{"signal": "거래 늘며 꺾임", "now": "해당 아님", "detail": "되밀림 거래 0.6배"}],
         "supports": ["정배열"], "risks": ["펀딩 높음"], "analysis": "결론부터.", "unknowns": "뉴스"}
    return p | over


def test_swing_facts_separates_quiet_dip_from_turn_with_volume(cfg):
    c = cfg.live.advice
    rise = [100 + i * 0.5 for i in range(21)]                       # 100 → 110 꾸준히 상승
    dip = _bars(rise + [109.2, 108.6, 108.0], [1000.0] * 21 + [400.0] * 3)
    f = swing_facts(dip, "long", c)
    assert f["state"] == "dip" and f["back_bars"] == 3 and f["against_bars"] == 3 and f["vol_ratio"] == 0.4
    assert f["depth_pct"] == pytest.approx((110 * 1.001 - 108.0) / (110 * 1.001) * 100, abs=0.01) and "거래가 줄며" in swing_text(f, "long")
    turn = swing_facts(_bars(rise + [109.2, 108.6, 108.0], [1000.0] * 21 + [2500.0] * 3), "long", c)
    assert turn["state"] == "turn" and turn["vol_ratio"] == 2.5 and "거래가 늘며 꺾이는" in swing_text(turn, "long")
    near = swing_facts(_bars(rise + [109.95], [1000.0] * 22), "long", c)
    assert near["state"] == "near" and near["vol_ratio"] is None      # 평균 변동폭 안쪽이면 거래대금을 견주지 않는다
    assert swing_facts(_bars(rise, [1000.0] * 21), "long", c)["state"] == "near"      # 마지막 봉이 고점
    # 숏은 뒤집어서: 내려온 뒤 거래가 붙으며 반등
    fall = [110 - i * 0.5 for i in range(21)]
    s = swing_facts(_bars(fall + [100.8, 101.4, 102.0], [1000.0] * 21 + [2000.0] * 3), "short", c)
    assert s["state"] == "turn" and s["against_bars"] == 3 and "반등" in swing_text(s, "short")
    # 봉이 모자라거나 구간 첫 봉이 고점이면 판단 불가(값을 지어내지 않는다)
    assert swing_facts(_bars([100, 101, 102], [1.0] * 3), "long", c)["state"] is None
    first_top = swing_facts(_bars([120] + [100 - i * 0.3 for i in range(20)], [1000.0] * 21), "long", c)
    assert first_top["state"] is None and "판단할 수 없습니다" in swing_text(first_top, "long")
    assert atr_pct(_bars(rise, [1.0] * 21), 14) == pytest.approx(0.69, abs=0.05) and atr_pct(_bars(rise[:5], [1.0] * 5), 14) is None


def test_levels_are_computed_by_code_not_taken_from_model():
    lv = level_view("long", 100.0, 102.0, _plan())
    assert lv["sl"] == {"price": 95.0, "from_entry_pct": -5.0, "from_now_pct": -6.86, "passed": False}
    assert lv["tp1"]["from_entry_pct"] == 6.0 and lv["tp1"]["from_now_pct"] == 3.92 and lv["rr"] == round(3.92 / 6.86, 2)
    sh = level_view("short", 100.0, 98.0, _plan(stop_loss={"price": 103.0, "reason": ""}, take_profit_1={"price": 94.0, "reason": ""},
                                               take_profit_2={"price": 0, "reason": ""}))
    assert sh["sl"]["from_entry_pct"] == -3.0 and sh["tp1"]["from_entry_pct"] == 6.0 and sh["tp2"] is None
    assert level_view("long", 100.0, 94.0, _plan())["sl"]["passed"] is True       # 지금 가격이 손절가 아래
    assert level_view("long", 100.0, None, _plan())["rr"] is None and level_view("long", 100.0, 100.0, None)["sl"] is None
    assert pnl_pct("short", 100.0, 95.0) == 5.0 and pnl_pct("long", 100.0, None) is None


def test_clean_plan_rejects_bad_shapes_and_clamps():
    assert clean_plan(_plan(score=12, win_prob_pct=140.4))["score"] == 10.0
    assert clean_plan(_plan(win_prob_pct=54.6))["win_prob_pct"] == 55
    for bad in ({}, _plan(action="매수하세요"), _plan(score="높음"), _plan(stop_loss={"price": 0, "reason": ""}), "글"):
        with pytest.raises(ValueError):
            clean_plan(bad)
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"]) and SCHEMA["additionalProperties"] is False
    assert "주문을 하지 않" in SYSTEM and "추정" in SYSTEM


def _service(cfg, tmp_path, replies, done):
    fc = FakeClient(replies)
    adv = _svc(cfg, tmp_path, fc)
    adv.set_key(KEY)
    book = AdviceBook(tmp_path / "e.sqlite")
    return AdviceService(cfg.live.advice, adv, book, lambda pos: (f"[관측 자료] {pos['symbol']}", 100.0), done.append), book, fc


def test_request_runs_model_saves_plan_and_reports_errors(cfg, tmp_path):
    done = []
    svc, book, fc = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan(), ensure_ascii=False)]), FakeStream(["{깨진 답"]),
                                             FakeStream([json.dumps(_plan(action="1차 정리 고려"), ensure_ascii=False)])], done)
    pos = book.add(SYM, "long", 100.0, True, " 눌림이라 봄 ", T0)
    assert svc.request(pos["id"], "new", now=T0) == {"queued": True, "reason": ""}
    svc.drain()
    kw = fc.calls[0]
    assert kw["model"] == cfg.live.advice.model and kw["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert kw["output_config"]["effort"] == cfg.live.advice.effort and "thinking" not in kw and "tool_choice" not in kw
    assert "[관측 자료]" in kw["messages"][0]["content"] and KEY not in json.dumps(kw, ensure_ascii=False, default=str)
    p = book.get(pos["id"])
    assert p["plan"]["score"] == 6.5 and p["plan_kind"] == "new" and p["plan_price"] == 100.0 and p["note"] == "눌림이라 봄" and p["runs"] == 1
    assert done[0]["error"] is None and done[0]["symbol"] == SYM and done[0]["changed"] is None
    svc.request(pos["id"], "manual", now=T0 + 1000)
    svc.drain()
    p = book.get(pos["id"])
    assert "조언 형식을 읽지 못했습니다" in done[1]["error"] and p["error"] == done[1]["error"] and p["plan"]["score"] == 6.5   # 실패해도 직전 조언은 남는다
    svc.request(pos["id"], "manual", now=T0 + 2000)
    svc.drain()
    assert done[2]["changed"] == {"from": "유지", "to": "1차 정리 고려"} and book.get(pos["id"])["error"] is None
    assert [r["outcome"] for r in book.runs(pos["id"])] == [None, None, "replaced"]      # 결과 전에 바뀐 조언은 따로 센다
    assert book.record() == {"tp1": 0, "sl": 0, "open": 1, "replaced": 1, "ungraded": 0, "decided": 0, "tp1_pct": None, "avg_est_pct": None,
                             "lead": {k: {"tp1": 0, "sl": 0} for k in ("with", "against", "none")}}


def test_levels_already_passed_are_not_graded_or_alerted(cfg, tmp_path):
    """모델이 이미 지나간 가격을 익절가·손절가로 내면 '도달'로 세지 않는다(사후 대조를 부풀리지 않는다)."""
    done = []
    svc, book, _ = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan(take_profit_1={"price": 99.0, "reason": ""}), ensure_ascii=False)]),
                                            FakeStream([json.dumps(_plan(), ensure_ascii=False)])], done)
    pos = book.add(SYM, "long", 100.0, True, "", T0)
    svc.request(pos["id"], "new", now=T0)
    svc.drain()
    p = book.get(pos["id"])
    assert p["outcome"] == "ungraded" and "1차 익절가가 조언 시점 가격을 이미 지나 있어" in p["plan_note"] and p["plan"]["take_profit_1"]["price"] == 99.0
    assert svc.tick({SYM: {"price": 100.0}}, T0 + 1000) == [] and svc.tick({SYM: {"price": 94.0}}, T0 + 2000) == []
    r = book.record()
    assert (r["tp1"], r["sl"], r["ungraded"], r["open"], r["decided"]) == (0, 0, 1, 0, 0)
    svc.request(pos["id"], "manual", now=T0 + 3000)                    # 정상 조언을 다시 받으면 그 조언부터 대조한다
    svc.drain()
    assert book.get(pos["id"])["outcome"] is None and [x["outcome"] for x in book.runs(pos["id"])] == [None, "ungraded"]
    assert [a["rule"] for a in svc.tick({SYM: {"price": 94.0}}, T0 + 4000)] == ["advice_sl"]


def test_auto_requests_keep_cooldown_and_daily_cap(cfg, tmp_path):
    done = []
    svc, book, fc = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan())]) for _ in range(3)], done)
    c = cfg.live.advice
    a, b = book.add(SYM, "long", 100.0, True, "", T0), book.add(SYM, "short", 100.0, True, "", T0)
    assert svc.request(a["id"], "auto", "꺾임", now=T0)["queued"]
    svc.drain()
    assert "간격" in svc.request(a["id"], "auto", now=T0 + 60_000)["reason"]
    assert svc.request(b["id"], "auto", now=T0 + 60_000)["queued"]                         # 다른 포지션은 따로 센다
    svc.drain()
    assert svc.request(a["id"], "manual", now=T0 + 120_000)["queued"]                      # 직접 누른 것은 간격 밖
    svc.drain()
    assert "감시가 다음을 알렸습니다: 꺾임" in fc.calls[0]["messages"][0]["content"]
    for i in range(c.auto_daily_max):
        book.add_run(a["id"], T0 + 200_000 + i, "auto", 100.0, None, "x")
    assert "상한" in svc.request(b["id"], "auto", now=T0 + int(c.auto_cooldown_min * 60_000) + 300_000)["reason"]
    empty = AdviceService(c, _svc(cfg, tmp_path / "nokey"), book, lambda p: ("", None), done.append)
    assert "키" in empty.request(a["id"], "new")["reason"] and empty.status()["ready"] is False


def test_monitor_alerts_on_levels_and_new_turn(cfg, tmp_path):
    done = []
    svc, book, _ = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan())]), FakeStream([json.dumps(_plan(
        stop_loss={"price": 104.0, "reason": ""}, take_profit_1={"price": 96.0, "reason": ""}))])], done)
    lo, sh = book.add(SYM, "long", 100.0, True, "", T0), book.add("BBBUSDT", "short", 100.0, True, "", T0)
    for p in (lo, sh):
        svc.request(p["id"], "new", now=T0)
        svc.drain()
    rows = {SYM: {"price": 103.0}, "BBBUSDT": {"price": 101.0}}
    assert svc.tick(rows, T0 + 1000) == [] and book.get(lo["id"])["best"] == 103.0 and book.get(sh["id"])["best"] == 101.0
    rows = {SYM: {"price": 99.0}, "BBBUSDT": {"price": 99.5}}
    assert svc.tick(rows, T0 + 2000) == [] and book.get(lo["id"])["best"] == 103.0 and book.get(sh["id"])["best"] == 99.5
    assert svc.tick({SYM: {"price": 90.0, "stale": True}}, T0 + 2500) == []               # 지연 중인 값으로는 판정하지 않는다
    al = svc.tick({SYM: {"price": 106.5}, "BBBUSDT": {"price": 104.2}}, T0 + 3000)
    assert [(a["rule"], a["pos"]["id"]) for a in al] == [("advice_sl", sh["id"]), ("advice_tp1", lo["id"])]
    assert "손절가 104에 닿았습니다" in al[0]["message"] and "평가 손익 -4.2%" in al[0]["message"] and "1차 익절가 106" in al[1]["message"]
    assert svc.tick({SYM: {"price": 107.0}, "BBBUSDT": {"price": 105.0}}, T0 + 4000) == []   # 같은 조언은 한 번만
    r = book.record()
    assert (r["tp1"], r["sl"], r["tp1_pct"], r["avg_est_pct"]) == (1, 1, 50.0, 55.0)
    assert book.get(lo["id"])["outcome"] == "tp1" and book.get(lo["id"])["outcome_price"] == 106.5

    rise = [100 + i * 0.5 for i in range(21)]
    quiet = _bars(rise + [109.2, 108.6, 108.0], [1000.0] * 21 + [400.0] * 3)
    loud = _bars(rise + [109.2, 108.6, 108.0, 107.5], [1000.0] * 21 + [400.0] * 3 + [9000.0])
    book.hide(sh["id"], T0)
    twins = [book.add(SYM, "long", 101.0 + i, True, "", T0) for i in range(2)]            # 같은 종목·같은 방향을 더 등록해 둔 경우
    other = book.add(SYM, "short", 100.0, True, "", T0)
    assert svc.slow_tick(lambda s: loud, T0) == []                                        # 가동 직후 첫 판정은 알리지 않는다
    assert svc.slow_tick(lambda s: quiet, T0) == [] and svc.facts[lo["id"]]["state"] == "dip"
    calls = []
    al = svc.slow_tick(lambda s: calls.append(s) or loud, T0)
    assert [a["rule"] for a in al] == ["advice_turn"] and "거래가 늘며 꺾이는" in al[0]["message"]
    assert al[0]["count"] == 3 and "롱 포지션 3개 ·" in al[0]["message"] and calls == [SYM]      # 같은 종목·방향은 한 번만 알리고, 봉도 한 번만 받는다
    assert all(svc.facts[p["id"]]["state"] == "turn" for p in twins) and svc.facts[other["id"]]["state"] != "turn"
    assert svc.slow_tick(lambda s: loud, T0) == []                                        # 이어지는 동안 되풀이하지 않는다

    def boom(s):
        raise RuntimeError("x")
    assert svc.slow_tick(boom, T0) == [] and svc.facts[lo["id"]]["state"] == "turn"       # 봉 조회 실패는 직전 값을 두고 넘어간다
    v = svc.view(book.get(lo["id"]), {"price": 105.0})
    assert v["pnl_pct"] == 5.0 and v["levels"]["sl"]["price"] == 95.0 and v["swing"]["state"] == "turn" and v["pending"] is False


def test_position_context_has_position_bars_and_previous_plan(cfg, tmp_path):
    c = cfg.live.advice
    book = AdviceBook(tmp_path / "e.sqlite")
    pos = book.add(SYM, "short", 100.0, False, "숏 근거", T0)
    book.add_run(pos["id"], T0, "new", 100.0, _plan())
    bars = _bars([100 + i * 0.5 for i in range(21)], [1000.0] * 21)
    text = position_context(book.get(pos["id"]), 101.0, swing_facts(bars, "short", c), bars, bars[:3], c)
    assert "[포지션] 숏(내리면 이익) · 진입가 100 · 아직 진입 전(검토 중)" in text and "평가 손익 -1%" in text and "사용자 메모: 숏 근거" in text
    assert "[직전 조언" in text and "손절가 95" in text and "[되밀림]" in text and "1시간봉 없음%" in text      # 봉이 모자란 값은 '없음'
    assert "[최근 확정 5분봉 21개" in text and "[최근 확정 1시간봉 3개" in text and text.count("1,000") == 24


def test_advice_api(cfg, tmp_path):
    a = _agent(cfg)
    a.rows[SYM] = {"symbol": SYM, "price": 100.0, "stale": False, "data_ts": T0, "triggered": [], "eligible": True}
    fc = FakeClient([FakeStream([json.dumps(_plan(), ensure_ascii=False)]), FakeStream([json.dumps(_plan(action="전부 정리 고려"), ensure_ascii=False)])])
    adv = _svc(cfg, tmp_path, fc)
    app = create_app(a, start_agent=False, advisor=adv)
    c, svc = TestClient(app), app.state.advice
    d = c.get("/api/advice").json()
    assert d["positions"] == [] and d["status"]["ready"] is False and "AI가 관측 자료로 추정" in d["status"]["notice"] and d["record"]["decided"] == 0
    r = c.post("/api/advice", json={"symbol": SYM.lower(), "side": "long", "entry_price": 100, "note": "메모"}).json()
    assert r["queued"] is False and "키" in r["reason"] and r["position"]["plan"] is None        # 키가 없어도 포지션은 남는다
    pid = r["position"]["id"]
    assert c.post("/api/advice", json={"symbol": SYM, "side": "buy", "entry_price": 1}).status_code == 422
    assert c.post("/api/advice", json={"symbol": SYM, "side": "long", "entry_price": 0}).status_code == 422
    assert c.post("/api/advice", json={"symbol": "NOPEUSDT", "side": "long", "entry_price": 1}).status_code == 404
    assert c.post("/api/advice", json={"symbol": SYM, "side": "long", "entry_price": 1, "note": "가" * 600}).status_code == 422
    adv.set_key(KEY)
    assert c.post(f"/api/advice/{pid}/refresh").json()["queued"] is True
    svc.drain()
    p = c.get("/api/advice").json()["positions"][0]
    assert p["plan"]["score"] == 6.5 and p["levels"]["tp1"]["from_entry_pct"] == 6.0 and p["pnl_pct"] == 0.0 and p["plan_kind"] == "manual"
    assert "[포지션] 롱" in fc.calls[0]["messages"][0]["content"] and "[관측 자료]" in fc.calls[0]["messages"][0]["content"]
    assert c.patch(f"/api/advice/{pid}", json={"held": False, "entry_price": 101.5}).json()["entry_price"] == 101.5
    assert c.get(f"/api/advice/{pid}/runs").json()["runs"][0]["plan"]["action"] == "유지"
    # 감시 알림: 신호로 남고(매매 지시 문구 없음) 자동 재분석을 요청한다
    a.rows[SYM]["price"] = 94.0
    evs = app.state.advice_alerts(svc.tick(a.rows, T0 + 1000), T0 + 1000)
    assert [e["rule"] for e in evs] == ["advice_sl"] and evs[0]["notify"] and "하세요" not in evs[0]["message"]
    svc.drain()
    assert "감시가 다음을 알렸습니다: AI조언: 손절가 도달" in fc.calls[1]["messages"][0]["content"]
    assert c.get("/api/advice").json()["positions"][0]["plan"]["action"] == "전부 정리 고려"
    assert c.get("/api/snapshot").json()["labels"]["advice_turn"] == "AI조언: 꺾임 조짐"
    assert c.delete(f"/api/advice/{pid}").json() == {"closed": pid} and c.get("/api/advice").json()["positions"] == []
    assert c.post(f"/api/advice/{pid}/refresh").status_code == 404 and c.get("/api/advice/999/runs").status_code == 404
    assert c.get("/api/advice").json()["record"]["sl"] == 1                                # 닫아도 사후 대조 기록은 남는다

    locked = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=_svc(cfg, tmp_path / "x", fc)))
    assert locked.get("/api/advice").status_code == 401 and locked.post("/api/advice", json={}).status_code == 401
    assert locked.delete("/api/advice/1").status_code == 401


def test_entry_question_on_held_position_is_answered_as_pre_entry(cfg, tmp_path):
    """보유 중으로 등록했어도 답이 진입 판단(진입 가능·보류)이면 진입 전으로 돌리고 그 사실을 알린다. 지시문에도 그 규칙이 있다."""
    from app.live.advice import SYSTEM
    assert "진입 전으로 다룹니다" in SYSTEM and "진입한다면" in SYSTEM and "그 질문에 직접 답합니다" in SYSTEM
    done = []
    svc, book, fc = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan(action="진입 보류"), ensure_ascii=False)]),
                                             FakeStream([json.dumps(_plan(action="유지"), ensure_ascii=False)])], done)
    asked = book.add(SYM, "long", 100.0, True, "지금 롱 들어가려는데 어때", T0)
    svc.request(asked["id"], "new", now=T0)
    svc.drain()
    p = book.get(asked["id"])
    assert p["held"] is False and p["plan"]["action"] == "진입 보류" and "진입 전(검토)" in p["plan_note"]
    assert "아직 진입 전(검토 중)" in fc.calls[0]["system"] or "아직 진입 전" in SYSTEM
    held = book.add(SYM, "long", 100.0, True, "들고 있는데 어때", T0)                        # 보유 조언이면 그대로 둔다
    svc.request(held["id"], "new", now=T0 + 1000)
    svc.drain()
    p = book.get(held["id"])
    assert p["held"] is True and "진입 전(검토)" not in p["plan_note"]


# ---- 선행 관측(app.live.leading, 2026-12-16 지시) ------------------------------------------------
M3 = 180_000


def _kb(closes, vols, step):
    out, prev = [], closes[0]
    for i, (c, v) in enumerate(zip(closes, vols)):
        out.append([T0 + i * step, prev, max(prev, c) * 1.001, min(prev, c) * 0.999, c, v])
        prev = c
    return out


def test_run_facts_reads_direction_with_turnover_and_refuses_gaps(cfg):
    c = cfg.live.advice
    quiet = [100, 100.1, 100, 100.1, 100]
    up = _kb(quiet + [100.2, 100.4, 100.6, 100.8, 101], [100.0] * 5 + [150.0, 160.0, 170.0, 180.0, 190.0], M3)
    r = run_facts(up, c)
    assert r["state"] == "up_more" and (r["up"], r["down"], r["vol_ratio"], r["vol_steps"], r["chg_pct"]) == (5, 0, 1.7, 4, 1.0)
    assert r["end_ms"] == T0 + 10 * M3 and align("long", r) == "with" and align("short", r) == "against"
    thin = run_facts(_kb(quiet + [100.2, 100.4, 100.6, 100.8, 101], [100.0] * 5 + [50.0] * 5, M3), c)
    assert thin["state"] == "up_less" and align("long", thin) == "none"            # 거래가 줄며 오르면 같은 방향으로 세지 않는다
    down = run_facts(_kb(quiet + [99.8, 99.6, 99.4, 99.2, 99], [100.0] * 5 + [200.0] * 5, M3), c)
    assert down["state"] == "down_more" and align("short", down) == "with"
    gap = [b for i, b in enumerate(up) if i != 7]                                     # 빠진 봉이 있으면 판단하지 않는다
    assert run_facts(gap, c)["state"] is None and run_facts(up[:9], c)["state"] is None and align("long", run_facts(gap, c)) is None


def test_flow_and_zones_find_where_turnover_piled_up(cfg):
    c = cfg.live.advice
    n = c.lead_flow_bars
    f = flow_facts(_kb([100 + i % 2 for i in range(n)], [300.0 if i % 2 == 0 else 100.0 for i in range(n)], M3), c)
    assert f["state"] == "down_heavy" and f["ratio"] == 3.0 and (f["up_bars"], f["down_bars"]) == (n // 2, n // 2 - 1)
    assert flow_facts(_kb([100.0] * n, [1.0] * n, M3), c)["state"] is None            # 오른 봉·내린 봉이 없으면 판단 불가

    bars = [[T0 + i * M5, 100.0, 100.2, 99.8, 100.0, 1000.0] for i in range(40)]
    bars[10] = [T0 + 10 * M5, 104.0, 104.5, 102.0, 102.5, 5000.0]                   # 큰 거래와 함께 내린 봉 → 저항 후보
    bars[20] = [T0 + 20 * M5, 97.0, 98.5, 96.5, 98.0, 6000.0]                       # 큰 거래와 함께 오른 봉 → 지지 후보
    zs = {z["kind"]: z for z in zones(bars, 100.0, c)}
    assert (zs["supply"]["lo"], zs["supply"]["hi"], zs["supply"]["dist_pct"], zs["supply"]["x_median"], zs["supply"]["retests"]) == (102.5, 104.0, 2.5, 5.0, 0)
    assert (zs["demand"]["edge"], zs["demand"]["dist_pct"], zs["demand"]["turnover"]) == (98.0, -2.0, 6000)
    twin = bars[:30] + [[T0 + 30 * M5, 103.8, 104.2, 103.0, 103.2, 4000.0]] + bars[31:]      # 겹치는 큰 봉은 넓히지 않고 세기만 한다
    assert [(z["lo"], z["hi"], z["bars"]) for z in zones(twin, 100.0, c) if z["kind"] == "supply"] == [(102.5, 104.0, 2)]
    assert zones(bars, 103.0, c)[0]["dist_pct"] == 0.0                                # 지금 가격이 그 안
    broken = bars + [[T0 + 40 * M5, 100.0, 105.5, 100.0, 105.0, 1000.0]]             # 종가로 넘어선 저항 후보는 뺀다
    assert [z["kind"] for z in zones(broken, 105.0, c)] == ["demand"]
    assert zones(bars[:10], 100.0, c) == [] and zones(bars, None, c) == []            # 봉이 모자라거나 가격을 모르면 찾지 않는다

    lead = lead_facts(None, bars, 100.0, "short", c, "ConnectError")
    assert lead["align"] is None and "받지 못했습니다(ConnectError)" in lead["lines"][0] and "저항 후보) 102.5~104" in "\n".join(lead["lines"])


def test_lead_snapshot_is_saved_with_advice_and_counted_by_outcome(cfg, tmp_path):
    """조언 때의 선행 관측을 함께 남기고, 결과(익절·손절 먼저)를 선행 흐름별로 센다 → 다음 조언 문맥에 실측으로 들어간다."""
    done = []
    svc, book, fc = _service(cfg, tmp_path, [FakeStream([json.dumps(_plan(), ensure_ascii=False)])], done)
    lead = {"align": "with", "lines": ["3분봉 최근 5개: 거래 늘며 상승"], "run": {}, "flow": {}, "zones": []}
    svc.context_fn = lambda pos: ("[관측 자료]", 100.0, lead)
    pos = book.add(SYM, "long", 100.0, False, "", T0)
    svc.request(pos["id"], "new", now=T0)
    svc.drain()
    p = book.get(pos["id"])
    assert p["lead"] == lead and svc.view(p, {"price": 100.0})["levels"]["entry"] == {"price": 98.5, "from_now_pct": -1.5, "far": False}
    assert [a["rule"] for a in svc.tick({SYM: {"price": 106.5}}, T0 + 1000)] == ["advice_tp1"]
    rec = book.record()["lead"]
    assert rec == {"with": {"tp1": 1, "sl": 0}, "against": {"tp1": 0, "sl": 0}, "none": {"tp1": 0, "sl": 0}}
    bars = _bars([100 + i * 0.5 for i in range(21)], [1000.0] * 21)
    text = position_context(book.get(pos["id"]), 101.0, swing_facts(bars, "long", cfg.live.advice), bars, bars[:3], cfg.live.advice, lead, rec)
    assert "[선행 관측 — 감시 엔진이 확정봉에서 센 값]\n- 3분봉 최근 5개: 거래 늘며 상승" in text
    assert "[선행 관측 사후 대조 — 이 사용자의 지난 조언 실측] 선행 흐름이 포지션 방향과 같음 1건 중 1차 익절가 먼저 1건·손절가 먼저 0건" in text
    assert "entry_suggest" in SCHEMA["required"] and "확인했을 때는 이미 늦은" in SYSTEM
    with pytest.raises(ValueError):
        clean_plan(_plan(entry_suggest=None))
    assert level_view("long", 100.0, 100.0, _plan(entry_suggest={"price": 0, "reason": ""}))["entry"] is None      # 0 = 제안 없음


def test_entry_price_must_be_within_reach_of_current_price(cfg, tmp_path):
    """2026-12-22 지시: 닿지 않을 전저점·전고점 진입가를 내지 않는다 — 범위를 모델에 주고, 넘으면 화면에 표시한다."""
    from app.live.advice import entry_reach_pct
    c = cfg.live.advice
    bars = _bars([100 + i * 0.5 for i in range(21)], [1000.0] * 21)
    f = swing_facts(bars, "long", c)
    reach = entry_reach_pct(f, c)
    assert reach == pytest.approx(f["atr_pct"] * c.entry_reach_atr, abs=0.01) and entry_reach_pct({"atr_pct": None}, c) is None
    book = AdviceBook(tmp_path / "e.sqlite")
    pos = book.add(SYM, "long", 110.0, False, "", T0)
    text = position_context(book.get(pos["id"]), 110.0, f, bars, bars[:3], c)
    assert f"[진입가 범위] 지금 가격 110에서 ±{reach:g}%" in text and "진입가는 이 안에서만 냅니다(되밀린·되튄 가격대는 예외)" in text
    near = level_view("long", 110.0, 110.0, _plan(entry_suggest={"price": 110.0 * (1 - reach / 200), "reason": ""}), reach)
    far = level_view("long", 110.0, 110.0, _plan(entry_suggest={"price": 110.0 * (1 - reach / 50), "reason": ""}), reach)
    assert near["entry"]["far"] is False and far["entry"]["far"] is True
    assert level_view("long", 110.0, 110.0, _plan())["entry"]["far"] is False          # 범위를 모르면 표시하지 않는다
    assert "거래 흐름으로 정합니다" in SYSTEM and "[진입가 범위] 밖의 가격은 진입가로 내지 않습니다" in SYSTEM
    assert "지지 후보의 위쪽 가장자리 근처" not in SYSTEM


def test_rejection_level_is_found_and_offered_as_reverse_entry(cfg):
    """2026-12-22 지시: 어느 가격에만 닿으면 크게 되밀리는 자리 → 그 가격으로 숏 제안. 매수세 약한 상승은 롱을 말린다."""
    from app.live.leading import rejects
    c = cfg.live.advice
    wave = [100, 101, 102, 103, 104, 105, 104, 103, 102, 101]            # 105 근처까지 올랐다가 매번 4% 가까이 되밀림
    closes = [100.0] * 20 + wave * 3 + [101.5, 102.0]
    bars = _bars(closes, [1000.0] * len(closes))
    rs = rejects(bars, 102.0, c)
    top = [z for z in rs if z["kind"] == "top"]
    assert len(top) == 1 and top[0]["touches"] == 3 and top[0]["lo"] == pytest.approx(105 * 1.001) and top[0]["dist_pct"] > 0
    assert top[0]["back_pct"] >= c.reject_min_atr * 0.5 and top[0]["edge"] == top[0]["lo"]
    lead = lead_facts(None, bars, 102.0, "long", c, "x")
    assert lead["rejects"] == rs and any("위에서 되밀린 가격대(숏 진입 후보)" in x and "3번 닿아" in x for x in lead["lines"])
    broken = _bars(closes + [106.5], [1000.0] * (len(closes) + 1))        # 종가로 넘어서면 더는 되밀린 가격대가 아니다
    assert [z for z in rejects(broken, 106.5, c) if z["kind"] == "top"] == []
    flat = _bars([100.0 + (i % 2) * 0.05 for i in range(60)], [1000.0] * 60)
    assert rejects(flat, 100.0, c) == [] and rejects(bars[:10], 102.0, c) == []
    assert any("찾지 못했습니다" in x and "되밀린" in x for x in lead_facts(None, flat, 100.0, "long", c, "x")["lines"])
    plan = _plan(action="진입 보류", entry_suggest={"price": 0, "reason": ""}, reverse_suggest={"price": 105.0, "reason": "3번 되밀림"})
    lv = level_view("long", 102.0, 102.0, clean_plan(plan), 1.0, rs)
    assert lv["entry"] is None and lv["reverse"] == {"price": 105.0, "side": "short", "from_now_pct": 2.94}
    far_but_level = level_view("short", 102.0, 102.0, _plan(entry_suggest={"price": top[0]["lo"], "reason": ""}), 1.0, rs)
    assert far_but_level["entry"]["far"] is False and level_view("short", 102.0, 102.0, _plan(entry_suggest={"price": 110.0, "reason": ""}), 1.0, rs)["entry"]["far"] is True
    with pytest.raises(ValueError):
        clean_plan(_plan(reverse_suggest=None))
    assert "매수세가 약하면 롱을 말립니다" in SYSTEM and "위에서 되밀린 가격대" in SYSTEM and "reverse_suggest" in SCHEMA["required"]
