"""급등 초기 실시간 모의 진입(app.live.early) 테스트. 모의 메시지로 판정 · 체결 가정 · 정리 · 비교 기록만 확인한다. 거래소 주문은 없다."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live.agent import Agent
from app.live.early import EarlyBook, buy_share
from app.live.state import M5, MarketState
from app.live.tradeflow import MIN

from test_live_agent import SYM, ticker

B0 = 1_800_000_000_000 // M5 * M5


class Market:
    """한 종목의 모의 시세: 조용한 5분봉 60개 뒤에 진행 중인 봉을 만든다."""

    def __init__(self, cfg, state=None):
        self.s = state or MarketState(cfg.live)
        self.s.trades.reconnect([SYM], 0, B0 - 100 * M5)
        self.turn = 0.0
        for i in range(60, 0, -1):
            self.bar(B0 - i * M5, 100, 100.2, 99.8, 100, 12_000, True)
        for i in range(30, -1, -1):
            self.s.apply(ticker(ts=B0 - i * MIN, lastPrice=100, bid1Price=99.99, ask1Price=100.01, openInterest=1000), B0 - i * MIN)

    def bar(self, start, o, h, lo, c, turnover, confirm=False):
        self.s.apply({"topic": f"kline.5.{SYM}", "ts": start + 1, "data": [{"start": start, "open": o, "high": h, "low": lo, "close": c, "volume": 1,
                                                                             "turnover": turnover, "confirm": confirm, "timestamp": start + 1}]}, start + 1)

    def at(self, now, price, buy=0.0, sell=0.0, oi=1010.0, bar=B0):
        self.turn += buy + sell
        self.s.apply(ticker(typ="delta", ts=now, lastPrice=price, bid1Price=price - 0.01, ask1Price=price + 0.01, openInterest=oi), now)
        self.s.apply({"topic": f"publicTrade.{SYM}", "data": [{"T": now, "v": 1, "p": v, "S": sd} for sd, v in (("Buy", buy), ("Sell", sell)) if v]}, now)
        self.bar(bar, 100, max(100, price), 99.9, price, self.turn)
        return {SYM: {"symbol": SYM, "price": price, "turnover_24h": 5e6, "stale": False}}


def _book(cfg, tmp_path):
    return EarlyBook(tmp_path / "e.sqlite", cfg.live.paper.early, cfg.live.paper.fee_pct)


def _enter(m, b, price=101.5):
    """신호 → 이어짐 확인 → 다음 확인에서 체결."""
    out = []
    for i in range(4):
        now = B0 + 60_000 + i * 1000
        out += b.tick(m.s, m.at(now, price + i * 0.1, 40_000 if i == 0 else 500, 10_000 if i == 0 else 100), now)
        if out:
            return now, out
    return now, out


def test_enters_inside_the_bar_after_confirm_and_fills_at_later_ask(cfg, tmp_path):
    m, b = Market(cfg), _book(cfg, tmp_path)
    now, todo = _enter(m, b)
    assert [x["do"] for x in todo] == ["enter"]                                       # 5분봉이 끝나기 전(63초)에 들어간다
    s = todo[0]["sig"]
    assert now - s["ms"] == 2000 and s["price"] == 101.5 and s["rise"] == pytest.approx(1.5) and s["buy_pct"] == pytest.approx(80, abs=.1)
    assert todo[0]["fill"] == pytest.approx((101.7 + 0.01) * 1.0005)                   # 신호 가격이 아니라 2초 뒤 매도 1호가 + 밀림
    assert s["vol_x"] == pytest.approx(50_000 / (61 / 300 if s["sec_in_bar"] > 60 else .2) / 12_000, rel=.05)      # 지난 시간만큼 환산


@pytest.mark.parametrize("kw", [{"buy": 20_000, "sell": 30_000}, {"buy": 4_000, "sell": 1_000}, {"buy": 40_000, "sell": 10_000, "oi": 1001.0}])
def test_no_entry_when_one_condition_fails(cfg, tmp_path, kw):
    """매도 우세 · 거래대금 부족 · 미결제약정이 안 늘어남 → 들어가지 않는다."""
    m, b = Market(cfg), _book(cfg, tmp_path)
    rows = m.at(B0 + 60_000, 101.5, **kw)
    for i in range(5):
        assert b.tick(m.s, rows, B0 + 60_000 + i * 1000) == []


def test_unknown_flow_is_not_a_signal(cfg, tmp_path):
    m, b = Market(cfg), _book(cfg, tmp_path)
    rows = m.at(B0 + 60_000, 101.5, 40_000, 10_000)
    m.s.trades.gaps[SYM] = [[B0 + 10_000, B0 + 20_000]]                                 # 체결 수집이 잠깐 빠짐
    assert buy_share(m.s.trades, SYM, B0 + 60_000, 2) is None and b.facts(m.s.get(SYM), m.s.trades, B0 + 60_000) is None
    assert b.tick(m.s, rows, B0 + 60_000) == []


def test_late_signal_is_skipped_but_tracked(cfg, tmp_path):
    m, b = Market(cfg), _book(cfg, tmp_path)
    rows = m.at(B0 + 60_000, 104.0, 40_000, 10_000)
    todo = b.tick(m.s, rows, B0 + 60_000)
    assert [(x["do"], x["kind"]) for x in todo] == [("shadow", "late")]
    b.add("late", todo[0]["sig"], todo[0]["fill"], B0 + 60_000)
    assert b.tick(m.s, rows, B0 + 61_000) == []                                         # 같은 급등을 되풀이해 적지 않는다


def test_signal_that_fades_before_confirm_is_dropped(cfg, tmp_path):
    m, b = Market(cfg), _book(cfg, tmp_path)
    b.tick(m.s, m.at(B0 + 60_000, 101.5, 40_000, 10_000), B0 + 60_000)
    assert SYM in b.pending
    assert b.tick(m.s, m.at(B0 + 60_500, 100.3), B0 + 60_500) == [] and not b.pending and b.faded == 1


def test_close_variant_enters_after_the_bar(cfg, tmp_path):
    m, b = Market(cfg), _book(cfg, tmp_path)
    m.at(B0 + 250_000, 102.0, 60_000, 20_000)
    b.seen_bar[SYM] = B0 - M5
    m.bar(B0, 100, 102, 99.9, 102, 80_000, True)
    now = B0 + M5 + 2000
    rows = m.at(now, 102.1, 100, 50, bar=B0 + M5)
    todo = b.tick(m.s, rows, now)
    assert [x["kind"] for x in todo if x["do"] == "shadow"] == ["close"] and todo[0]["fill"] == pytest.approx(102.11 * 1.0005)


def _open(cfg, tmp_path, kind="real"):
    m, b = Market(cfg), _book(cfg, tmp_path)
    now, todo = _enter(m, b)
    return m, b, now, b.add(kind, todo[0]["sig"], 101.0, now, 1)


def test_exit_when_sellers_take_over_and_price_slips(cfg, tmp_path):
    c = cfg.live.paper.early
    m, b, now, r = _open(cfg, tmp_path)
    t = B0 + 5 * MIN
    for i in range(4):                                                                   # 3분 동안 매수 우세 → 그대로 둔다
        assert b.tick(m.s, m.at(t + i * MIN, 102 + i * .1, 5_000, 2_000, bar=B0 + M5), t + i * MIN, on=False) == []
    t += 4 * MIN
    m.at(t + 2 * MIN, 102.2, 0, 0, bar=B0 + M5)
    t += 3 * MIN
    rows = m.at(t, 101.6, 1_000, 40_000, bar=B0 + 2 * M5)
    assert b.tick(m.s, rows, t, on=False) == []                                          # 한순간의 매도로는 나오지 않는다
    todo = b.tick(m.s, rows, t + int(c.exit_confirm_sec * 1000), on=False)
    assert [(x["do"], x["why"]) for x in todo] == [("exit", "flow")] and todo[0]["price"] == pytest.approx(101.59 * .9995)
    b.finish(r, todo[0]["price"], "flow", t)
    gross = (todo[0]["price"] / 101 - 1) * 100
    assert r["pnl_pct"] == pytest.approx(gross - .055 * (2 + gross / 100), abs=1e-3) and not b.open


def test_hard_stop_is_immediate_and_even_stop_after_rise(cfg, tmp_path):
    m, b, now, r = _open(cfg, tmp_path)
    assert b.tick(m.s, m.at(now + 1000, 97.0), now + 1000, on=False)[0]["why"] == "stop"
    assert b.tick(m.s, m.at(now + 2000, 105.0), now + 2000, on=False) == [] and r["stop"] > 101.0      # +3% 를 넘으면 손절선이 본전으로
    assert b.tick(m.s, m.at(now + 3000, 101.1), now + 3000, on=False)[0]["why"] == "even"


def test_trail_variant_follows_the_peak(cfg, tmp_path):
    m, b, now, r = _open(cfg, tmp_path, "trail")
    b.tick(m.s, m.at(now + 1000, 110.0), now + 1000, on=False)
    assert r["stop"] == pytest.approx(109.99 * .97)
    assert b.tick(m.s, m.at(now + 2000, 106.0), now + 2000, on=False)[0]["why"] == "trail"


def test_stale_price_never_exits_and_open_rows_survive_restart(cfg, tmp_path):
    m, b, now, r = _open(cfg, tmp_path)
    rows = m.at(now + 1000, 90.0)
    rows[SYM]["stale"] = True
    assert b.tick(m.s, rows, now + 1000, on=False) == []
    b2 = _book(cfg, tmp_path)
    assert list(b2.open) == [r["id"]] and not b2._free("real", SYM, now + 1000)


def test_ledger_and_switch(cfg):
    """장부 연결: 진입 · 비교 기록 · 자리 부족 · 장부가 먼저 닫은 건 · 켬/끔. 주문 모듈은 부르지 않는다."""
    agent = Agent(cfg, provider=object())
    app = create_app(agent, start_agent=False)
    early, paper, c = app.state.early, app.state.paper, cfg.live.paper.early
    m = Market(cfg, agent.state)
    now, todo = _enter(m, early)
    app.state.early_apply(todo, now)
    t = paper.live()[0]
    assert t["batch"] == "early" and t["leverage"] == 5 and t["margin_usdt"] == pytest.approx(10_000 * c.margin_pct / 100) and t["status"] == "open"
    assert t["fill_price"] == pytest.approx(101.71 * 1.0005) and t["stop"] == pytest.approx(t["fill_price"] * .97)
    assert sorted(r["kind"] for r in early.open.values()) == ["real", "trail"]
    app.state.early_apply(todo, now)                                                     # 이미 있는 종목 → 못 들어간 신호로 계산만
    assert sorted(r["kind"] for r in early.open.values()) == ["full", "real", "trail"]
    real = next(r for r in early.open.values() if r["kind"] == "real")
    app.state.early_apply([{"do": "exit", "row": real, "price": 103 * (1 - c.slip_pct / 100), "why": "flow"}], now + 90_000)
    d = paper.trade(t["id"])
    assert d["status"] == "closed" and d["exit_reason"] == "flow" and d["legs"][-1]["price"] == pytest.approx(103 * .9995)
    assert d["realized_usdt"] / (d["qty"] * d["fill_price"]) * 100 == pytest.approx(real["pnl_pct"], abs=1e-3)      # 장부와 비교 기록의 손익률이 같다
    t2 = paper.place({"symbol": "BBBUSDT", "side": "long", "entry": 10, "stop": 9.7, "tp1": 20, "slip_pct": c.slip_pct}, 10.0)
    r2 = early.add("real", todo[0]["sig"] | {"symbol": "BBBUSDT"}, 10.0, now, t2["id"])
    paper.step({"BBBUSDT": 9.6})
    app.state.early_sync(now)
    assert r2["reason"] == "stop" and r2["exit_price"] == pytest.approx(9.6 * .9995)
    with TestClient(app) as cl:
        v = cl.get("/api/paper/early", params={"since_ms": 0}).json()
        assert v["enabled"] is False and v["stats"]["r1"]["real"]["n"] == 2 and v["stats"]["r1"]["close"] == {"n": 0}
        assert cl.put("/api/paper/early", json={"enabled": True}).json()["enabled"] is True and early.enabled


def test_settings_match_defaults(cfg):
    """설정 파일과 코드 기본값이 어긋나지 않는다(설정을 빠뜨려도 같은 규칙)."""
    from app.common.config import EarlyCfg
    assert cfg.live.paper.early == EarlyCfg()
