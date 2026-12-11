"""단계 A: 캔들 차트 데이터(/api/klines)와 지표. 여기의 봉·메시지는 모두 모의(mock) 데이터다."""
from __future__ import annotations

import math

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.collectors.bybit_public import KLINE_SCHEMA, OI_SCHEMA
from app.common.indicators import INDICATOR_COLS, chart_indicators, warmup_bars
from app.live.klines import KlineService
from app.live.state import H1, M5

from conftest import T0
from test_live_agent import SYM, FakeProvider, _agent, kline

NOW = T0 + 10 * 60_000          # 정시 10분 뒤: 진행 중 1시간봉 시작 = T0


def bars(start, n, step=H1, f=lambda i: 100.0 + i):
    return pl.DataFrame([{"symbol": SYM, "open_time": start + i * step, "close_time": start + (i + 1) * step,
                          "open": f(i), "high": f(i) + 2, "low": f(i) - 1, "close": f(i) + 1, "volume": 10.0,
                          "turnover": 1000.0 + i, "available_at": start + (i + 1) * step, "ingested_at": 0}
                         for i in range(n)], schema=KLINE_SCHEMA)


def small_ta(cfg):
    return cfg.research.ta.model_copy(update={"ma_fast": 3, "ma_slow": 4, "ma_long": 5, "bb_len": 3, "bb_k": 2.0,
                                              "rsi_len": 3, "macd_fast": 2, "macd_slow": 3, "macd_signal": 2})


# ---- 지표 정의 (고정 표본, 손계산 대조) ---------------------------------------------
def test_indicators_match_hand_calculation(cfg):
    c = small_ta(cfg)
    df = pl.DataFrame({"close": [1.0, 2.0, 3.0, 5.0, 4.0, 6.0]})
    ind = chart_indicators(df, c)
    assert ind["ma_f"] == [None, None, 2.0, pytest.approx(10 / 3), 4.0, 5.0]        # 3봉 평균, 창이 안 차면 없음
    assert ind["ma_l"][:4] == [None] * 4 and ind["ma_l"][4] == 3.0
    sd = math.sqrt(2 / 3)                                                           # [1,2,3] 모표준편차
    assert ind["bb_up"][2] == pytest.approx(2 + 2 * sd) and ind["bb_lo"][2] == pytest.approx(2 - 2 * sd)
    assert ind["rsi"][:3] == [None] * 3                                             # 표본 부족 구간은 없음
    # Wilder RSI(3): 평균 상승·하락을 alpha=1/3 지수평균으로 직접 계산
    ag = al = 0.0
    closes = df["close"].to_list()
    exp = []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = ag + (max(d, 0) - ag) / 3 if i > 1 else max(d, 0)
        al = al + (max(-d, 0) - al) / 3 if i > 1 else max(-d, 0)
        exp.append(100.0 if al == 0 else 100 - 100 / (1 + ag / al))
    # polars ewm(adjust=False)는 첫 값(diff 없음=null)을 건너뛰고 시작한다
    assert ind["rsi"][5] == pytest.approx(exp[4], rel=1e-9)
    assert ind["macd_hist"][5] == pytest.approx(ind["macd"][5] - ind["macd_sig"][5])
    assert all(len(ind[k]) == 6 for k in INDICATOR_COLS)


def test_indicators_have_no_lookahead(cfg):
    c = small_ta(cfg)
    closes = [100 + math.sin(i / 3) * 5 + i * 0.1 for i in range(80)]
    full = chart_indicators(pl.DataFrame({"close": closes}), c)
    for cut in (10, 37, 79):
        part = chart_indicators(pl.DataFrame({"close": closes[:cut]}), c)
        for k in INDICATOR_COLS:                    # 뒤에 봉이 더 있어도 앞 값은 그대로
            assert part[k] == pytest.approx(full[k][:cut], nan_ok=True), k


# ---- 캔들 서비스 -------------------------------------------------------------------
def test_1h_candles_from_store_with_live_bar_updating(cfg):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, bars(T0 - 600 * H1, 600))                  # 마지막 확정봉 = T0 - 1h
    a.state.apply(kline("60", T0, 500.0, close=105.0), NOW)
    svc = KlineService(a)
    d = svc.get(SYM, "60", 300, now=NOW)
    assert len(d["bars"]) == 300 and d["bars"][-1][0] == T0 - H1 and d["gaps"] == 0
    assert [b[0] for b in d["bars"]] == list(range(T0 - 300 * H1, T0, H1))
    assert d["live"][0] == T0 and d["live"][4] == 105.0                      # 진행 중 봉
    assert all(len(v) == 301 for v in d["ind"].values())                     # 확정봉 300 + 진행 중 1
    assert d["ind"]["ma_l"][0] is not None                                   # 앞쪽 준비 구간 덕분에 장기 이평도 처음부터 있음
    assert d["sources"]["rest"] == 0 and a.provider.calls == []              # 저장분으로 충분하면 거래소를 부르지 않음
    a.state.apply(kline("60", T0, 800.0, close=107.5), NOW + 5_000)          # 같은 봉이 움직임
    d2 = svc.get(SYM, "60", 2, now=NOW + 5_000)
    assert d2["live"] == [T0, 100.0, 101.0, 99.0, 107.5, 800.0] and len(d2["bars"]) == 2
    assert d2["ind"]["ma_f"][-1] != d["ind"]["ma_f"][-1]                     # 지표도 진행 중 봉을 따라 바뀜
    assert d2["ind"]["ma_f"][0] == pytest.approx(d["ind"]["ma_f"][-3])       # 확정봉 값은 그대로


def test_new_hour_confirms_previous_live_bar(cfg):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, bars(T0 - 300 * H1, 300))
    a.state.apply(kline("60", T0, 900.0, confirm=True, close=111.0), T0 + H1)        # T0 봉 확정(아직 REST 저장 전)
    a.state.apply(kline("60", T0 + H1, 10.0, close=112.0), T0 + H1 + 2_000)
    d = KlineService(a).get(SYM, "60", 5, now=T0 + H1 + 2_000)
    assert d["bars"][-1][0] == T0 and d["bars"][-1][4] == 111.0 and d["sources"]["ws"] == 1
    assert d["live"][0] == T0 + H1 and d["live"][4] == 112.0


def test_5m_candles_fill_missing_from_rest_once(cfg):
    a = _agent(cfg)
    last = T0 + 5 * M5                                                        # now 기준 마지막 확정 5분봉
    now = last + M5 + 20_000
    a.store.upsert("kline_5m", SYM, bars(last - 9 * M5, 10, step=M5))         # 에이전트가 모은 최근 10개뿐
    a.state.apply(kline("5", last + M5, 77.0, close=103.0), now)
    svc = KlineService(a)
    d = svc.get(SYM, "5", 50, now=now)
    assert len(d["bars"]) == 50 and d["gaps"] == 0 and d["live"][0] == last + M5 and d["live"][4] == 103.0
    assert d["sources"]["store"] == 10 and d["sources"]["rest"] > 0
    n_calls = len(a.provider.calls)
    assert n_calls == 1
    svc.get(SYM, "5", 50, now=now + 1_000)
    assert len(a.provider.calls) == n_calls                                   # 받은 과거 구간은 다시 묻지 않음


def test_missing_bars_are_reported_not_filled(cfg):
    a = _agent(cfg)
    a.provider = None                                                         # 거래소 조회 불가
    df = bars(T0 - 100 * H1, 100)
    hole = [T0 - 40 * H1, T0 - 39 * H1]
    a.store.upsert("kline", SYM, df.filter(~pl.col("open_time").is_in(hole)))
    d = KlineService(a).get(SYM, "60", 60, now=NOW)
    times = [b[0] for b in d["bars"]]
    assert not set(hole) & set(times) and d["gaps"] == 2                      # 빠진 봉은 만들지 않고 개수만 알림
    assert d["notes"] and d["live"] is None                                   # 진행 중 봉을 못 받았으면 없음


def test_rest_only_interval_caches_forming_bar(cfg):
    class P(FakeProvider):
        forming = 0

        def kline_forming(self, symbol, interval, interval_ms):
            P.forming += 1
            return {"open_time": T0, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "turnover": 9.0}

    a = _agent(cfg)
    a.provider = P()
    svc = KlineService(a)
    iv = cfg.live.chart.intervals["15"]
    d = svc.get(SYM, "15", 20, now=T0 + 60_000)
    assert len(d["bars"]) == 20 and d["bars"][-1][0] == T0 - iv and d["live"] == [T0, 1.0, 2.0, 0.5, 1.5, 9.0]
    svc.get(SYM, "15", 20, now=T0 + 61_000)
    assert P.forming == 1                                                     # live_ttl_sec 안에서는 다시 묻지 않음
    svc.get(SYM, "15", 20, now=T0 + 60_000 + int(cfg.live.chart.live_ttl_sec * 1000) + 1)
    assert P.forming == 2


def test_oi_and_funding_only_at_real_sample_times(cfg):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, bars(T0 - 300 * H1, 300))
    oi = pl.DataFrame([{"symbol": SYM, "ts": T0 - k * H1, "open_interest": 1000.0 + k, "available_at": T0, "ingested_at": 0}
                       for k in (1, 2, 4)], schema=OI_SCHEMA)
    a.store.upsert("open_interest", SYM, oi)
    d = KlineService(a).get(SYM, "60", 6, now=NOW)
    assert [t for t, _ in d["oi"]] == [T0 - 4 * H1, T0 - 2 * H1, T0 - H1]    # 없는 시각(3시간 전)은 비워 둠
    assert d["funding"] == []


# ---- API ---------------------------------------------------------------------------
def test_api_klines_1h_and_5m(cfg):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, bars(T0 - 300 * H1, 300))
    client = TestClient(create_app(a, start_agent=False))
    snap = client.get("/api/snapshot").json()["chart"]
    assert {"5", "60"} <= set(snap["intervals"]) and snap["default_interval"] == "60"
    for iv in ("60", "5"):
        r = client.get("/api/klines", params={"symbol": SYM.lower(), "interval": iv, "limit": 30})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["symbol"] == SYM and d["interval"] == iv and len(d["bars"]) > 0
        assert all(len(b) == 6 for b in d["bars"]) and set(INDICATOR_COLS) <= set(d["ind"])
    assert client.get("/api/klines", params={"symbol": "NOPEUSDT"}).status_code == 404
    assert client.get("/api/klines", params={"symbol": SYM, "interval": "7"}).status_code == 422
    assert client.get("/api/klines", params={"symbol": SYM, "limit": 0}).status_code == 422
    big = client.get("/api/klines", params={"symbol": SYM, "limit": 999999}).json()
    assert len(big["bars"]) <= cfg.live.chart.max_limit


def test_warmup_covers_long_average(cfg):
    assert warmup_bars(cfg.research.ta) >= cfg.research.ta.ma_long
