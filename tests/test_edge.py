"""추가 관측(app.live.edge)과 시장가 체결 수집(app.live.tradeflow). 여기의 봉·체결은 전부 모의 값이다."""
from __future__ import annotations

import pytest

from app.live.advice import SYSTEM, AdviceBook, position_context, swing_facts
from app.live.edge import (baseline, btc_facts, extra_facts, first_touch, oi_facts, oi_lines, profile_facts, reach_prob, reach_table,
                           retest_stats, state_after, taker_facts, taker_lines)
from app.live.state import MarketState
from app.live.tradeflow import TradeFlow

M1, M5 = 60_000, 300_000
T0 = 1_780_000_200_000 - (1_780_000_200_000 % M5)


def _bars(closes, vols=None, start=T0):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append([start + i * M5, prev, max(prev, c) * 1.001, min(prev, c) * 0.999, c, (vols[i] if vols else 1000.0)])
        prev = c
    return out


def _trade(ts, side, qty, price, **kw):
    return {"T": ts, "S": side, "v": str(qty), "p": str(price)} | kw


def test_trade_flow_collects_taker_sides_and_marks_gaps(tmp_path):
    tf = TradeFlow(keep_min=60)
    tf.reconnect(["AAAUSDT"], 0, T0)                                      # 처음 연결: 지금부터 수집
    tf.add("AAAUSDT", [_trade(T0 + 1000, "Buy", 2, 100), _trade(T0 + M1 + 5, "Sell", 1, 100), _trade(T0 + 9, "Buy", 9, 100, BT=True),
                       {"T": "x"}], T0 + 2 * M5)
    assert tf.bars("AAAUSDT", [T0, T0 + M5, T0 - M5]) == [(200.0, 100.0), (0.0, 0.0), None]      # 수집 전 봉은 None, 조용한 봉은 0
    assert tf.bars("BBBUSDT", [T0]) == [None] and tf.trades == 2          # 장외 대량 체결·깨진 체결은 세지 않는다
    tf.reconnect(["AAAUSDT"], T0 + M5 + 10_000, T0 + M5 + 40_000)         # 30초 끊김 → 그 봉은 판단 불가
    assert tf.bars("AAAUSDT", [T0, T0 + M5]) == [(200.0, 100.0), None]
    path = tmp_path / "s" / "tf.sqlite"
    snap = tf.snapshot(T0 + 2 * M5)
    TradeFlow.write(path, snap)
    tf.saved(snap)
    again = TradeFlow(keep_min=60)
    again.load(path, T0 + 3 * M5)
    again.reconnect(["AAAUSDT", "NEWUSDT"], 0, T0 + 3 * M5)               # 재시작: 저장 뒤 ~ 다시 연결까지가 빈 구간
    again.add("AAAUSDT", [_trade(T0 + 4 * M5, "Sell", 1, 50)], T0 + 6 * M5)
    assert again.bars("AAAUSDT", [T0, T0 + 2 * M5, T0 + 4 * M5]) == [(200.0, 100.0), None, (0.0, 50.0)]
    assert again.first["NEWUSDT"] == T0 + 3 * M5
    old = TradeFlow(keep_min=60)
    old.load(path, T0 + 100 * M5)                                         # 너무 오래된 저장분은 버린다
    assert old.b == {} and old.saved_ms == 0


def test_public_trade_message_goes_to_flow_without_touching_rows(cfg):
    st = MarketState(cfg.live)
    msg = {"topic": "publicTrade.AAAUSDT", "ts": T0, "data": [_trade(T0, "Sell", 3, 10)]}
    assert st.apply(msg, T0) is None and st.trades.b["AAAUSDT"][T0 // M1 * M1] == [0.0, 30.0] and st.unknown_msgs == 0
    assert "publicTrade" in cfg.live.topics


def test_taker_facts_tell_distribution_from_sellers_drying_up(cfg):
    c = cfg.live.advice
    w = c.taker_win_bars
    flat = _bars([100.0] * 40)
    dist = taker_facts(flat, [(500.0, 500.0)] * (40 - w) + [(700.0, 300.0)] * w, c)
    assert dist["state"] == "distribution" and dist["net_pct"] == 40.0 and "받아 넘기는" in taker_lines(dist, 100.0, c)[0]
    dry = taker_facts(flat, [(500.0, 1000.0)] * (40 - w) + [(500.0, 300.0)] * w, c)
    assert dry["dry"] == "sell_dry" and dry["sell_ratio"] == 0.3 and "지지가 만들어지는" in taker_lines(dry, 100.0, c)[1]
    soak = taker_facts(flat, [(500.0, 500.0)] * (40 - w) + [(300.0, 700.0)] * w, c)
    assert soak["state"] == "absorption"
    up = _bars([100.0] * 34 + [100.5, 101.0, 101.5, 102.0, 102.5, 103.0])
    assert taker_facts(up, [(500.0, 500.0)] * 40, c)["state"] == "weak_up"            # 올랐는데 시장가 매수가 따라오지 않음
    assert taker_facts(up, [(500.0, 500.0)] * 34 + [(800.0, 200.0)] * 6, c)["state"] == "buy_drive"
    assert taker_facts(up, [(500.0, 500.0)] * 34 + [(200.0, 800.0)] * 6, c)["state"] == "absorption"
    none = taker_facts(flat, [None] * 38 + [(1.0, 1.0)] * 2, c)
    assert none["state"] is None and none["covered"] == 2 and "판단할 수 없습니다" in taker_lines(none, 100.0, c)[0]
    closes = [100.0] * 30 + [99.9] + [100.0] * 9                                       # 31번째 봉: 매수가 몰렸는데 음봉
    tf = [(500.0, 500.0)] * 30 + [(3000.0, 1000.0)] + [(500.0, 500.0)] * 9
    spots = taker_facts(_bars(closes), tf, c)["spots"]
    assert [s["kind"] for s in spots] == ["dump"] and spots[0]["buy_share"] == 75 and spots[0]["price"] == pytest.approx(100.1)
    gone = taker_facts(_bars(closes[:31] + [100.5] * 9), tf, c)["spots"]                # 그 뒤 종가로 넘어섰으면 뺀다
    assert gone == []


def test_open_interest_profile_and_bitcoin_facts(cfg):
    c = cfg.live.advice
    up = _bars([100.0] * 20 + [100.4, 100.8, 101.2, 101.6, 102.0, 102.4])
    pts = lambda a, b: [(T0 + i * M5, a + (b - a) * i / 7) for i in range(8)]
    f = oi_facts(pts(1000, 950), up, c)
    assert f["state"] == "up_down" and "숏 정리로 오른" in oi_lines(f, c)[0]
    assert oi_facts(pts(1000, 1050), up, c)["state"] == "up_up" and oi_facts(None, up, c)["state"] is None
    assert "판단할 수 없습니다" in oi_lines(oi_facts([(T0, 1.0)], up, c), c)[0]
    heavy = _bars([100.0] * 20 + [105.0] * 20 + [110.0] * 10, [100.0] * 20 + [5000.0] * 20 + [100.0] * 10)
    p = profile_facts(heavy, 110.0, c)
    assert p["ok"] and p["poc_lo"] <= 105.0 <= p["poc_hi"] and p["poc_dist"] < 0 and 104.0 < p["vwap"] < 106.0
    assert profile_facts(heavy[:5], 110.0, c)["ok"] is False
    sym = _bars([100.0 + i * 0.2 for i in range(80)])
    btc = _bars([50_000.0 - i * 10 for i in range(80)])
    b = btc_facts(sym, btc, btc[-1][4], c)
    assert b["ok"] and b["wins"][0]["diff"] > 0 and b["wins"][0]["bars"] == c.btc_win_bars[0]
    assert btc_facts(sym, None, None, c)["ok"] is False


def test_empirical_counts_come_from_history_only(cfg):
    c = cfg.live.advice
    wave = [100, 101, 102, 103, 104, 105, 104, 103, 102, 101]
    hist = _bars([float(x) for x in wave * 40])
    hit, n = reach_prob(hist, 1.0, 12)
    assert n == len(hist) - 12 and 0 < hit <= n and reach_prob(hist, 50.0, 12)[0] == 0
    rt = reach_table(hist, c)
    assert rt["ok"] and len(rt["down"]) == len(c.emp_reach_mults) and rt["down"][0][1] >= rt["down"][-1][1]
    ft = first_touch(hist, 1.0, 50.0, 12)
    assert ft["down"] == 0 and ft["up"] > 0 and ft["up"] + ft["none"] == ft["n"]       # 닿을 수 없는 손절 폭은 한 번도 세지 않는다
    rs = retest_stats(hist, c)
    assert rs["top"]["n"] > 0 and rs["top"]["held"] == rs["top"]["n"]                  # 같은 고점에서 매번 되밀리는 모의 파동
    assert state_after(hist, c)["state"] is not None
    b = baseline(hist, "long", 102.0, {"entry_suggest": {"price": 101.0}, "take_profit_1": {"price": 103.0}, "stop_loss": {"price": 99.0}}, c)
    assert b and b["tp_pct"] + b["sl_pct"] + b["none_pct"] in (99, 100, 101) and "조건 없이 센 기준선" in b["text"] and b["entry_dist_pct"] < 0
    assert baseline(hist, "long", 102.0, {"entry_suggest": {"price": 0}, "take_profit_1": {"price": 101.0}, "stop_loss": {"price": 99.0}}, c) is None
    assert baseline(hist[:50], "long", 102.0, {}, c) is None and reach_table(hist[:50], c)["ok"] is False


def test_extra_lines_reach_the_model_context(cfg, tmp_path):
    c = cfg.live.advice
    bars = _bars([100.0] * 40)
    tf = [(500.0, 500.0)] * 34 + [(700.0, 300.0)] * 6
    full = extra_facts("AAAUSDT", bars, 100.0, tf, _bars([50_000.0] * 40), 50_000.0, None, None, c)
    text = "\n".join(full["lines"])
    assert "체결 방향(실제 시장가 주문" in text and "미결제약정" in text and "비트코인과의 비교" in text and "실측" in text
    lite = "\n".join(extra_facts("BTCUSDT", bars, 100.0, None, None, None, None, None, c, full=False)["lines"])
    assert "미결제약정" not in lite and "비트코인과의 비교" not in lite and "실측" not in lite and "아직 판단할 수 없습니다" in lite
    book = AdviceBook(tmp_path / "e.sqlite")
    pos = book.add("AAAUSDT", "long", 100.0, False, "", T0)
    ctx = position_context(book.get(pos["id"]), 100.0, swing_facts(bars, "long", c), bars, bars[:3], c, None, None, full["lines"])
    assert "[추가 관측 — 실제 체결·미결제약정·비트코인·매물대·실측]" in ctx and "- 체결 방향" in ctx
    assert "매수 물량을 받아 넘기는 모습" in SYSTEM and "매도세가 줄며 저가를 지키는 모습" in SYSTEM and "닿은 비율" in SYSTEM
