"""코인 상세 '기법 분석'. 봉은 모두 모의(mock) 데이터다."""
from __future__ import annotations

import math
import re

import numpy as np
import polars as pl
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.collectors.bybit_public import KLINE_SCHEMA, OI_SCHEMA
from app.live.analysis import analyze, impulse_rules, swings
from app.live.klines import KlineService
from app.live.state import H1

from conftest import T0
from test_live_agent import SYM, _agent, ticker

NOW = T0 + 10 * 60_000


def series(n, f):
    rows = []
    for i in range(n):
        c, p = f(i), f(i - 1)
        rows.append({"symbol": SYM, "open_time": T0 - (n - i) * H1, "close_time": T0 - (n - i - 1) * H1,
                     "open": p, "high": max(c, p) * 1.002, "low": min(c, p) * 0.998, "close": c, "volume": 10.0,
                     "turnover": 1000.0 + 5 * i, "available_at": T0 - (n - i - 1) * H1, "ingested_at": 0})
    return pl.DataFrame(rows, schema=KLINE_SCHEMA)


def run(cfg, f, n=450, oi=None, row=None, rest=True):
    a = _agent(cfg)
    if not rest:
        a.provider = None                      # 거래소 보충 없이 저장분만
    a.store.upsert("kline", SYM, series(n, f))
    if oi:
        a.store.upsert("open_interest", SYM, pl.DataFrame(
            [{"symbol": SYM, "ts": t, "open_interest": v, "available_at": t, "ingested_at": 0} for t, v in oi], schema=OI_SCHEMA))
    svc = KlineService(a)
    k = svc.get(SYM, "60", cfg.live.analysis.bars, now=NOW)
    return analyze(k, svc.oi_map(SYM, k["bars"][0][0]), row, cfg.research.ta, cfg.live.analysis)


def by_key(res):
    return {s["key"]: s for s in res["sections"]}


def test_swings_and_impulse_rules():
    px = [100, 110, 120, 112, 108, 118, 135, 150, 141, 138, 149, 160, 158]      # 저→고→저→고→저→고(진행)
    hi, lo = np.array(px, float), np.array(px, float)
    p = swings(hi, lo, 5)
    assert [(x["kind"], x["price"]) for x in p] == [("L", 100), ("H", 120), ("L", 108), ("H", 150), ("L", 138), ("H", 160)]
    assert p[-1].get("provisional") and not p[0].get("provisional")              # 마지막 점은 아직 진행 중
    r = impulse_rules(p)
    assert r["direction"] == "상승" and r["met"] == 3
    bad = [dict(x) for x in p]
    bad[4]["price"] = 115                                                        # 4파가 1파 끝(120)과 겹침
    assert impulse_rules(bad)["met"] == 2 and impulse_rules(p[:5]) is None       # 전환점 부족이면 판정하지 않음
    assert swings(np.array([100.0, 101, 102]), np.array([100.0, 101, 102]), 5) == []


def test_uptrend_reads_as_uptrend(cfg):
    oi = [(T0 - k * H1, 5000.0 - 10 * k) for k in range(0, 14)]                  # 매시간 늘어난 미결제약정
    res = run(cfg, lambda i: 100 * 1.004 ** i, oi=oi, row={"chg_1h": 0.4, "oi_chg_1h": 0.2, "rvol_1h": 1.3, "funding": 0.0001})
    s = by_key(res)
    assert res["error"] is None and list(s) == ["flow", "ma", "bb", "rsi", "macd", "stoch", "ichimoku", "vp", "channel", "wave", "fib"]
    assert s["ma"]["state"].startswith("정배열") and s["ma"]["tone"] == "up"
    assert s["rsi"]["state"].startswith("과매수") and s["channel"]["state"].endswith("최고가 돌파")
    assert "현재가 아래" in s["vp"]["facts"][1] and "100%가 현재가 아래" in s["vp"]["facts"][1]
    assert s["flow"]["tone"] == "up" and any("미결제약정 12시간 +" in f for f in s["flow"]["facts"])
    assert "새 매수 포지션" in s["flow"]["reading"]
    assert res["as_of_ms"] == T0 and res["bars"] == cfg.live.analysis.bars


def test_downtrend_and_missing_inputs(cfg):
    s = by_key(run(cfg, lambda i: 100 * 0.996 ** i))                             # OI·실시간 행 없음
    assert s["ma"]["state"].startswith("역배열") and s["rsi"]["state"].startswith("과매도")
    assert "0%가 현재가 아래" in s["vp"]["facts"][1] and s["channel"]["state"].endswith("최저가 이탈")
    assert any("판단 불가" in f for f in s["flow"]["facts"])                      # 없는 값은 추정하지 않음


def test_short_history_is_not_guessed(cfg):
    short = by_key(run(cfg, lambda i: 100 + math.sin(i / 5), n=30, rest=False))
    assert short["ma"]["state"] == "판단 불가" and short["vp"]["state"] == "판단 불가"
    assert short["bb"]["state"] != "판단 불가"                                    # 20봉이면 볼린저는 계산됨


def test_wave_section_on_zigzag(cfg):
    res = run(cfg, lambda i: 100 + i * 0.25 + 12 * math.sin(i / 8))               # 오르면서 출렁임
    w = by_key(res)["wave"]
    assert by_key(res)["vp"]["state"] == "최대 매물대 위"
    assert w["state"] == "고점·저점이 함께 높아지는 구조" and len(w["pivots"]) >= 3
    assert any("5파" in f for f in w["facts"]) and "사람마다 다르게" in w["reading"]
    assert all(p["ts"] % H1 == 0 for p in w["pivots"])


def test_no_trade_instruction_or_probability_words(cfg):
    for f in (lambda i: 100 * 1.004 ** i, lambda i: 100 * 0.996 ** i, lambda i: 100 + 12 * math.sin(i / 8)):
        res = run(cfg, f, row={"chg_1h": -0.5, "oi_chg_1h": -0.3})
        text = " ".join(s["state"] + s["reading"] + " ".join(s["facts"]) for s in res["sections"])
        assert not re.search(r"매수하|매도하|사세요|파세요|확률|오를 것|내릴 것", text), text
    assert "예측이 아닙니다" in res["caveat"]


def test_api_analysis_and_stale(cfg):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    c = TestClient(create_app(a, start_agent=False))
    d = c.get(f"/api/symbol/{SYM}/analysis").json()
    assert d["symbol"] == SYM and len(d["sections"]) == 11
    assert c.get("/api/symbol/NOPEUSDT/analysis").status_code == 404
    a.rows[SYM] = {"symbol": SYM, "stale": True}
    d = c.get(f"/api/symbol/{SYM}/analysis").json()
    assert d["sections"] == [] and "분석 불가" in d["error"]                      # 지연 종목은 분석하지 않음
