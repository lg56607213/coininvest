"""사용자조건의 과거 실측(app.research.cond_history): 누수 없음, 실시간 판정과 같은 계산, §3.4 비율, API. 모의 데이터만 쓴다."""
from __future__ import annotations

import numpy as np
import polars as pl
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live import conditions as uc
from app.research import cond_history as ch
from app.storage.parquet_store import ParquetStore

from conftest import T0
from test_auth import _auth
from test_live_agent import SYM, _agent

H = 3_600_000


def _fill(cfg, sym: str, n: int = 700, seed: int = 1, start: int = T0 - 800 * H) -> ParquetStore:
    """오르내리는 가격·미결제약정·펀딩 n시간치를 저장한다."""
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0008, 0.012, n)))
    op = np.r_[close[0], close[:-1]]
    ts = start + np.arange(n) * H
    store = ParquetStore(cfg)
    store.upsert("kline", sym, pl.DataFrame({
        "symbol": sym, "open_time": ts, "close_time": ts + H - 1, "open": op, "high": np.maximum(op, close) * 1.002,
        "low": np.minimum(op, close) * 0.998, "close": close, "volume": 1000.0, "turnover": rng.uniform(2e5, 6e5, n),
        "available_at": ts + H - 1, "ingested_at": ts + H}))
    oi = 1e6 * np.exp(np.cumsum(rng.normal(0.001, 0.01, n)))
    store.upsert("open_interest", sym, pl.DataFrame({"symbol": sym, "ts": ts, "open_interest": oi, "single_open_interest": oi / 2,
                                                     "available_at": ts + H, "ingested_at": ts + H}))
    fts = ts[::8]
    store.upsert("funding", sym, pl.DataFrame({"symbol": sym, "ts": fts, "funding_rate": rng.normal(1e-4, 5e-5, len(fts)),
                                               "available_at": fts, "ingested_at": fts}))
    return store


def _u2(cfg, **kw):
    return cfg.user_conditions.get("u2").model_copy(update={"min_turnover_24h_usdt": 1000.0} | kw)


def test_features_match_live_gradual_metrics(cfg):
    """과거 판정에 쓰는 값이 실시간 판정(gradual_metrics)과 같은 계산이어야 한다."""
    store, c = _fill(cfg, SYM), _u2(cfg)
    d = ch.features(cfg, store, SYM, c, T0)
    k = store.read("kline", SYM).sort("open_time")
    oi = store.read("open_interest", SYM).sort("ts")
    for i in (300, 455, 640):
        row = d.row(i, named=True)
        bars = k.slice(i - c.bars + 1, c.bars).select("open", "low", "close", "turnover").to_dicts()
        ois = oi.slice(i - c.bars, c.bars + 1)["open_interest"].to_list()        # 판정 시각에 공개된 마지막 값 = ts 가 그 봉 시작인 값
        m = uc.gradual_metrics(bars, ois, c)
        assert round(row["g_rise"], 2) == m["rise_pct"] and round(row["g_max_bar"], 2) == m["max_bar_pct"]
        assert row["g_up_bars"] == m["up_bars"] and row["g_higher_low"] == m["higher_low"] and row["g_oi_hours"] == m["oi_up_hours"]
        assert round(row["g_turnover"], 2) == m["turnover_ratio"] and round(row["g_oi"], 2) == m["oi_pct"]


def test_no_lookahead_and_gaps_are_not_filled(cfg):
    store, c = _fill(cfg, SYM), _u2(cfg, rise_min_pct=0.5, min_up_bars=5, min_oi_up_hours=5)
    full = ch.features(cfg, store, SYM, c, T0)
    cut = int(full["open_time"][500])
    part = ch.features(cfg, store, SYM, c, cut + H)            # 500번째 봉 마감 시각까지 공개된 자료만
    assert part.height == 501
    cols = ["chg_1h", "chg_24h", "turnover_24h", "rvol_1h_recent", "oi_chg_1h", "funding", "funding_high", "g_rise", "g_oi", "g_oi_hours"]
    assert full.head(501).select(cols).equals(part.select(cols))          # 뒤에 온 자료가 앞 시각의 값을 바꾸지 않는다
    assert part["fwd"][-1] is None and part["fwd"][500 - cfg.research.ta.horizon_h] is not None
    # 봉 하나를 빼면 그 봉이 든 계산 창은 전부 빈 값(0이나 앞뒤 값으로 메우지 않는다)
    k = store.read("kline", SYM).sort("open_time")
    gone = int(k["open_time"][400])
    holed = k.filter(pl.col("open_time") != gone)

    class One:                                                           # 한 종목만 빠진 봉으로 바꿔 읽히는 저장소
        def read(self, ds, sym):
            return holed if ds == "kline" else store.read(ds, sym)
    g = ch.features(cfg, One(), SYM, c, T0)
    assert g.height == full.height and g["close"][400] is None
    assert g["turnover_24h"][400] is None and g["turnover_24h"][423] is None and g["turnover_24h"][424] is not None
    assert g["g_rise"][400 + c.bars - 1] is None and g["fwd"][400 - cfg.research.ta.horizon_h] is None


def test_compute_counts_onsets_and_shrinks_symbol_prob(cfg):
    store = _fill(cfg, SYM, seed=1)
    _fill(cfg, "BBBUSDT", seed=2)
    c = _u2(cfg, rise_min_pct=0.5, min_up_bars=5, min_oi_up_hours=5, chg_24h_min=-50)
    r = ch.compute(cfg, c, store, as_of=T0)
    a = r["all"]
    assert r["supported"] and r["symbols"] == 2 and a["n"] > 0 and a["n"] == sum(s["n"] for s in r["by_symbol"].values())
    assert a["up"] + a["down"] <= a["n"] and r["baseline"]["n"] > a["n"] and r["span_ms"][0] < r["span_ms"][1] <= T0
    # 새로 성립한 시각만: 같은 종목의 사례가 연속한 두 시각에 있을 수 없다
    d = ch.features(cfg, store, SYM, c, T0)
    ev, _ = ch.symbol_events(d, c)
    assert ev.height == r["by_symbol"][SYM]["n"] and (ev["open_time"].diff().drop_nulls() > H).all()
    # §3.4: (k + m·p_all) / (n + m)
    s, m = r["by_symbol"][SYM], r["prior_n"]
    p = ch.symbol_prob(r, SYM)
    assert p["up_pct"] == round(100 * (s["up"] + m * a["up"] / a["n"]) / (s["n"] + m), 1) and p["n_sym"] == s["n"] and p["n_all"] == a["n"]
    none = ch.symbol_prob(r, "NEWUSDT")                                   # 표본 0 → 전체 값 그대로, 표본 부족 표시
    assert none["up_pct"] == round(100 * a["up"] / a["n"], 1) and none["n_sym"] == 0 and none["thin"] is True
    assert ch.symbol_prob({"all": {"n": 0}}, SYM) is None                 # 전체 표본이 없으면 비율을 만들지 않는다
    assert any("5분" in n for n in ch.compute(cfg, cfg.user_conditions.get("u1"), store, as_of=T0)["notes"])


def test_custom_condition_with_indicators_and_unsupported(cfg):
    store = _fill(cfg, SYM)
    mk = lambda rules: uc.validate(uc.UserCondition.model_validate(
        {"id": "x", "name": "시험", "kind": "custom", "top": 5, "min_turnover_24h_usdt": 1000, "rules": rules, "rank_by": rules[0]["field"]}))
    c = mk([{"field": "rsi", "op": "<=", "value": 45}, {"field": "ma_align", "op": "<=", "value": 0}])
    d = ch.features(cfg, store, SYM, c, T0)
    k = store.read("kline", SYM).sort("open_time").select("open_time", "open", "high", "low", "close", "turnover")
    for i in (420, 600):                                                  # 지표 값이 실시간 계산(ta_values)과 같다
        tv = uc.ta_values(k.head(i + 1), cfg.research.ta, cfg.user_conditions.ta_flow_bars)
        row = d.row(i, named=True)
        for key in ("rsi", "bb_pctb", "ma_fast_gap_pct", "ma_align", "macd_hist_pct", "high_gap_pct", "flow_rise_pct", "flow_up_bars", "flow_turnover_ratio"):
            assert tv[key] is not None and abs(row[key] - tv[key]) < 0.006, key
    assert ch.compute(cfg, c, store, as_of=T0)["all"]["n"] > 0
    bad = mk([{"field": "chg_5m", "op": ">=", "value": 1}])
    r = ch.compute(cfg, bad, store, as_of=T0)
    assert r["supported"] is False and "5분" in r["reason"] and "all" not in r


def test_history_api_explains_and_locks(cfg):
    a = _agent(cfg)
    _fill(cfg, SYM)
    c = TestClient(create_app(a, start_agent=False))
    lst = {x["id"]: x for x in c.get("/api/conditions").json()}
    assert "계단" in lst["u2"]["explain"]["story"] and "g_oi_hours" in lst["u2"]["explain"]["meaning"]
    assert all(v["what"] and v["why"] for v in lst["u1"]["explain"]["meaning"].values())
    import time
    for _ in range(100):
        r = c.get(f"/api/conditions/u2/history?symbols={SYM},NOPEUSDT").json()
        if r["status"] != "computing":
            break
        time.sleep(0.1)
    assert r["status"] == "ready" and "by_symbol" not in r["data"] and r["data"]["horizon_h"] == cfg.research.ta.horizon_h
    assert set(r["probs"]) == {SYM} and len(r["data"]["notes"]) >= 3
    assert c.get("/api/conditions/nope/history").status_code == 404
    locked = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg)))
    assert locked.get("/api/conditions/u2/history").status_code == 401
