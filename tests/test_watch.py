"""보유 종목 추적(흐름 약화 조건) 테스트. 데이터는 전부 모의다."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live.watch import Watch, WatchBook, evaluate_watch, indicators, rsi_series

from conftest import T0
from test_live_agent import SYM, _agent, ticker


def _on(v: dict) -> set[str]:
    return set(v["on"])


def test_watchbook_persists_and_tracks_peak(tmp_path):
    path = tmp_path / "e.sqlite"
    b = WatchBook(path)
    b.add("XUSDT", 1.0, T0)
    assert b.update_peak("XUSDT", 1.2, T0 + 1) and not b.update_peak("XUSDT", 1.1, T0 + 2)
    b.close()
    b2 = WatchBook(path)
    w = b2.items["XUSDT"]
    assert (w.entry_price, w.peak, w.peak_ms) == (1.0, 1.2, T0 + 1)
    assert b2.remove("XUSDT") and "XUSDT" not in WatchBook(path).items


def test_rsi_extremes():
    assert rsi_series([float(i) for i in range(1, 40)], 14)[-1] == 100.0
    assert rsi_series([float(40 - i) for i in range(40)], 14)[-1] == 0.0
    assert rsi_series([1.0] * 10, 14) == [None] * 10


def test_trail_and_stop(cfg):
    c = cfg.live.watch
    w = Watch("X", entry_price=1.0, entry_ms=T0, peak=1.3, peak_ms=T0)
    v = evaluate_watch(w, {"price": 1.16}, {}, c)        # 최고가 대비 -10.8%, 매수가 대비 +16%
    assert _on(v) == {"watch_trail"} and v["pnl_pct"] == 16.0
    w2 = Watch("X", 1.0, T0, 1.0, T0)
    assert _on(evaluate_watch(w2, {"price": 0.93}, {}, c)) == set()          # -7%: 아직 아님
    assert "watch_stop" in _on(evaluate_watch(w2, {"price": 0.919}, {}, c))  # -8.1%


def test_hourly_indicator_conditions(cfg):
    c = cfg.live.watch
    w = Watch("X", 1.0, T0, 1.0, T0)
    up = [1.0 + 0.01 * i for i in range(40)]
    # 계속 오르다가 마지막 봉에서 크게 꺾임: RSI 과열 후 꺾임 + 볼린저 상단 위→안
    closes = up + [up[-1] * 1.08, up[-1] * 0.97]
    ind = indicators(closes, c)
    v = evaluate_watch(w, {"price": closes[-1]}, ind, c)
    assert {"watch_rsi_cool", "watch_bb_back"} <= _on(v), v["conditions"]
    # 20이평 아래 마감
    ind2 = indicators(up + [up[-1] * 0.8], c)
    assert "watch_ma_break" in _on(evaluate_watch(w, {"price": 1.0}, ind2, c))
    # 지표 데이터가 부족하면 판단 불가(None)이지 '조건 아님'으로 숨기지 않는다
    v3 = evaluate_watch(w, {"price": 1.0}, indicators([1.0, 1.1], c), c)
    assert {x["key"]: x["on"] for x in v3["conditions"]}["watch_rsi_cool"] is None


def test_market_conditions_and_stale(cfg):
    c = cfg.live.watch
    w = Watch("X", 1.0, T0, 1.0, T0)
    row = {"price": 1.0, "oi_chg_1h": -6.0, "chg_1h": -2.0, "funding": 0.002, "funding_high": 0.0015,
           "triggered": ["liq_5m"], "chg_5m": -1.0, "liq_5m": 500000}
    assert {"watch_oi_exit", "watch_funding_hot", "watch_liq_down"} <= _on(evaluate_watch(w, row, {}, c))
    v = evaluate_watch(w, row | {"stale": True}, {}, c)
    assert v["on"] == [] and all(x["on"] is None for x in v["conditions"])   # 지연이면 판단하지 않음


def test_no_trade_instruction_wording(cfg):
    w = Watch("X", 1.0, T0, 1.3, T0)
    v = evaluate_watch(w, {"price": 0.5, "oi_chg_1h": -9, "chg_1h": -5}, {}, cfg.live.watch)
    text = " ".join(x["label"] + x["detail"] for x in v["conditions"])
    for bad in ("매도", "매수하", "팔", "확률"):
        assert bad not in text


def test_agent_watch_api_and_alert(cfg):
    a = _agent(cfg)
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    client = TestClient(create_app(a, start_agent=False))
    assert client.post("/api/watch", json={"symbol": "NOPEUSDT", "entry_price": 1}).status_code == 404
    assert client.post("/api/watch", json={"symbol": SYM, "entry_price": 0}).status_code == 422
    r = client.post("/api/watch", json={"symbol": SYM.lower(), "entry_price": 110})
    assert r.status_code == 200 and r.json()["symbol"] == SYM
    assert r.json()["pnl_pct"] == round((100 / 110 - 1) * 100, 2)     # -9.09% → 손실 조건 켜짐
    # 등록 순간 켜진 조건은 이벤트로 기록되고 화면으로 전송된다
    assert any(e["rule"] == "watch_stop" for e in a.events.recent(10, SYM))
    q = a.subscribe()
    a.watch_view.clear()
    a.events._last.clear()                       # 쿨다운 해제 후 다시 켜지면 알림 표시
    _, evs = a.tick(now + 1000)
    assert any(e["rule"] == "watch_stop" and e["notify"] for e in evs)
    assert not q.empty()
    snap = client.get("/api/snapshot").json()
    assert snap["watch"][0]["symbol"] == SYM and "watch_stop" in snap["labels"]
    assert client.delete(f"/api/watch/{SYM}").status_code == 200
    assert client.get("/api/watch").json() == []
    assert client.delete(f"/api/watch/{SYM}").status_code == 404
