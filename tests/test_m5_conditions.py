"""5분봉 기준 조건(interval="5"): 항목 계산(app.research.m5), 실시간 판정과 과거 실측의 일치, 누수·결측, 보충 작업, API. 모의 데이터만 쓴다."""
from __future__ import annotations

import threading

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.common.config import UserCondition
from app.jobs import m5_backfill
from app.live import conditions as uc
from app.research import cond_history as ch
from app.research import m5
from app.storage.parquet_store import ParquetStore

from conftest import T0
from test_live_agent import SYM, FakeProvider, _agent
from test_push import Sent, _svc

M5 = m5.M5
N = 900


def _bars(n: int = N, seed: int = 1, end: int = T0 - M5) -> pl.DataFrame:
    """오르내리는 5분봉 n개(마지막 봉 시작 = end)."""
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0001, 0.004, n)))
    op = np.r_[close[0], close[:-1]]
    ts = end - (n - 1 - np.arange(n)) * M5
    return pl.DataFrame({"symbol": SYM, "open_time": ts, "close_time": ts + M5 - 1, "open": op, "high": np.maximum(op, close) * 1.001,
                         "low": np.minimum(op, close) * 0.999, "close": close, "volume": 1000.0, "turnover": rng.uniform(5e4, 2e5, n),
                         "available_at": ts + M5 - 1, "ingested_at": ts + M5})


def _cond(rules, **kw) -> UserCondition:
    return UserCondition.model_validate({"id": "u9", "name": "오분", "kind": "custom", "interval": "5", "top": 5,
                                         "min_turnover_24h_usdt": 1_000_000,
                                         "rules": [{"field": f, "op": o, "value": v} for f, o, v in rules]} | kw)


def test_features_use_only_past_bars_and_match_hand_calculation(cfg):
    t, k = cfg.research.ta, _bars()
    full = m5.add_features(m5.grid(k), t)
    i = N - 40                                                       # 뒤에 봉이 더 있어도 그 시각의 값은 같아야 한다(누수 없음)
    cut = m5.last_values(k.head(i + 1), t)
    row = full.row(i, named=True)
    for f in m5.FEATURES:
        assert cut[f] == pytest.approx(row[f], rel=1e-9, abs=1e-4), f
    c, to, lo = k["close"].to_numpy(), k["turnover"].to_numpy(), k["low"].to_numpy()
    assert cut["chg_15m"] == pytest.approx((c[i] / c[i - 3] - 1) * 100, abs=1e-4)
    assert cut["chg_4h"] == pytest.approx((c[i] / c[i - 48] - 1) * 100, abs=1e-4)
    assert cut["turnover_24h"] == pytest.approx(to[i - 287:i + 1].sum(), rel=1e-9)
    assert cut["low_gap_pct"] == pytest.approx((c[i] / lo[i - 288:i].min() - 1) * 100, abs=1e-4)      # 지금 봉은 빼고 직전 24시간
    assert cut["rvol_1h_recent"] == pytest.approx(to[i - 11:i + 1].sum() / (np.median(to[i - 299:i - 11]) * 12), abs=1e-4)
    assert m5.min_bars(t) == 489 and all(v is not None for v in cut.values())


def test_missing_bars_and_short_history_give_none_not_zero(cfg):
    t, k = cfg.research.ta, _bars()
    short = m5.last_values(k.tail(200), t)                            # 24시간이 안 되는 이력
    assert short["chg_24h"] is None and short["turnover_24h"] is None and short["low_gap_pct"] is None and short["rsi"] is None
    assert short["chg_5m"] is not None
    holed = m5.last_values(k.filter(pl.col("open_time") != k["open_time"][N - 2]), t)      # 직전 봉이 빠짐
    assert holed["chg_5m"] is None and holed["turnover_24h"] is None and holed["flow_up_bars"] is None
    assert m5.last_values(k.head(0), t)["chg_5m"] is None
    assert m5.grid(k.filter(pl.col("open_time") != k["open_time"][5])).height == N         # 빠진 시각은 빈 행으로 둔다


def test_validation_and_description(cfg):
    c = uc.validate(_cond([("chg_15m", ">=", 1), ("low_gap_pct", "<=", 0.3)]))
    assert uc.describe(c).startswith("5분봉 기준 — 15분 등락 ≥ 1%") and uc.needs_ta(c)
    assert "low_gap_pct" in uc.explain(c)["meaning"] and "5분봉이 마감될 때마다" in uc.explain(c)["story"]
    with pytest.raises(ValueError, match="5분봉 기준에서 쓸 수 없는"):
        uc.validate(_cond([("oi_chg_1h", ">=", 1)]))
    with pytest.raises(ValueError, match="모르는 항목"):
        uc.validate(_cond([("nope", ">=", 1)]))
    with pytest.raises(ValueError, match="직접 조합"):
        uc.validate(UserCondition.model_validate(cfg.user_conditions.get("u1").model_dump() | {"interval": "5"}))
    with pytest.raises(ValueError):                                   # 1시간봉 조건에는 5분봉 전용 항목을 쓸 수 없다
        uc.validate(_cond([("chg_15m", ">=", 1)], interval="60"))
    assert UserCondition.model_validate(cfg.user_conditions.get("u1").model_dump()).interval == "60"


def test_live_scan_matches_history_features(cfg):
    store = ParquetStore(cfg)
    k = _bars()
    store.upsert("kline_5m", SYM, k)
    ta = uc.store_ta(cfg, now=lambda: T0 + 30_000)
    live = ta(SYM, "5")
    c = _cond([("rsi", ">=", 0), ("chg_4h", ">=", -100), ("funding_pct", "<=", 1)], rank_by="chg_4h")
    d = ch.features_m5(cfg, store, SYM, c, T0 + 30_000)
    last = d.row(-1, named=True)
    for f in m5.FEATURES:                                             # 실시간 판정과 과거 실측이 같은 값을 쓴다
        assert live[f] == pytest.approx(last[f], abs=1e-4), f
    row = {"symbol": SYM, "price": 100.0, "stale": False, "eligible": True, "turnover_24h": 5e7, "funding": 0.0001}
    picks = uc.custom_scan([row], c, ta)
    assert [p["symbol"] for p in picks] == [SYM] and picks[0]["metrics"]["chg_4h"] == live["chg_4h"] and picks[0]["metrics"]["funding_pct"] == 0.01
    assert uc.custom_scan([row | {"funding": None}], c, ta) == []      # 실시간 값이 없으면 판단 불가로 뺀다
    assert uc.custom_scan([row], _cond([("rsi", ">=", 101 - 1), ("chg_4h", ">=", 99)]), ta) == []
    ck = uc.check(c, row, None, ta)
    assert ck["ok"] is True and [i["key"] for i in ck["items"]] == ["turnover_24h", "rsi", "chg_4h", "funding_pct"]
    # 마지막 확정봉이 오래됐으면 판단 불가
    assert uc.store_ta(cfg, now=lambda: T0 + 10 * M5)(SYM, "5") is None
    assert uc.check(c, row, None, uc.store_ta(cfg, now=lambda: T0 + 10 * M5))["ok"] is None
    # 아직 저장 전인 WS 확정봉을 이어 붙인다
    nxt = (T0, 100.0, 101.0, 99.0, 100.5, 9e4)
    assert uc.store_ta(cfg, now=lambda: T0 + M5 + 1000, extra_bars_5m=lambda s: [nxt])(SYM, "5")["chg_5m"] == pytest.approx(
        (100.5 / k["close"][-1] - 1) * 100, abs=1e-4)


def test_history_counts_onsets_with_one_hour_outcome(cfg):
    store = ParquetStore(cfg)
    store.upsert("kline_5m", SYM, _bars())
    store.upsert("kline_5m", "BBBUSDT", _bars(seed=2).with_columns(symbol=pl.lit("BBBUSDT")))
    c = _cond([("chg_15m", ">=", 0.5)], min_turnover_24h_usdt=0)
    r = ch.compute(cfg, c, store, as_of=T0 + 30_000)
    assert r["supported"] and r["horizon_text"] == "1시간" and r["horizon_h"] == 1 and r["interval"] == "5" and r["symbols"] == 2
    d = ch.features_m5(cfg, store, SYM, c, T0 + 30_000)
    m = (d["chg_15m"].fill_null(-1).to_numpy() >= 0.5) & d["turnover_24h"].is_not_null().to_numpy()      # 24시간 거래대금을 모르는 시각은 성립으로 치지 않는다
    cl = d["close"].to_numpy()
    onset = [i for i in range(1, len(m) - 12) if m[i] and not m[i - 1]]
    assert r["by_symbol"][SYM]["n"] == len(onset) > 5
    assert r["by_symbol"][SYM]["up"] == sum(cl[i + 12] > cl[i] for i in onset)                # 12봉(1시간) 뒤 종가
    assert r["all"]["n"] == sum(v["n"] for v in r["by_symbol"].values()) and r["baseline"]["n"] > r["all"]["n"]
    lo, hi = r["span_ms"]
    assert r["split_ms"] == (lo + hi) // 2 and r["all"]["first"]["n"] + r["all"]["second"]["n"] == r["all"]["n"]      # 저장 기간의 가운데로 앞·뒤를 나눈다
    assert r["all"]["first"]["n"] > 0 and r["all"]["second"]["n"] > 0
    assert "5분봉이 마감될 때마다" in r["notes"][0] and ch.unsupported(_cond([("chg_5m", ">=", 1)])) is None
    assert ch.spec_hash(cfg, c) != ch.spec_hash(cfg, c.model_copy(update={"interval": "60"}))
    assert ch.features_m5(cfg, store, "NOPEUSDT", c, T0) is None
    store.upsert("kline_5m", "CCCUSDT", _bars(n=300).with_columns(symbol=pl.lit("CCCUSDT")))
    assert ch.features_m5(cfg, store, "CCCUSDT", c, T0) is None       # 이력이 모자라면 세지 않는다


def test_backfill_fetches_only_the_older_missing_part(cfg):
    store, p = ParquetStore(cfg), FakeProvider()
    now = T0 + 60_000
    last = T0 - M5
    assert m5_backfill.backfill_symbol(p, store, SYM, 1, now) == 289 and p.calls == [(SYM, last - 288 * M5, last)]
    assert m5_backfill.backfill_symbol(p, store, SYM, 1, now) == 0 and len(p.calls) == 1          # 이미 있으면 다시 받지 않는다
    assert m5_backfill.backfill_symbol(p, store, SYM, 2, now) == 288 and p.calls[1] == (SYM, last - 576 * M5, last - 289 * M5)
    df = store.read("kline_5m", SYM)
    hole = [last - 100 * M5, last - 99 * M5, last - 40 * M5]              # 중간에 빠진 봉(재시작 등)
    df.filter(~pl.col("open_time").is_in(hole)).write_parquet(store.path("kline_5m", SYM))
    assert m5_backfill.missing_spans(store, SYM, last - 576 * M5, last) == [(hole[0], hole[1]), (hole[2], hole[2])]
    assert m5_backfill.backfill_symbol(p, store, SYM, 2, now) == 3 and p.calls[-2:] == [(SYM, hole[0], hole[1]), (SYM, hole[2], hole[2])]
    df = store.read("kline_5m", SYM)
    assert df.height == 577 and df["open_time"].n_unique() == 577 and bool((df["open_time"].sort().diff().drop_nulls() == M5).all())

    class Boom(FakeProvider):
        def kline_interval(self, symbol, *a):
            if symbol == "BADUSDT":
                raise RuntimeError("x")
            return super().kline_interval(symbol, *a)
    lines = []
    r = m5_backfill.run(cfg, 0.1, ["BADUSDT", "CCCUSDT"], provider=Boom(), out=lines.append)
    assert r["errors"] == [("BADUSDT", "RuntimeError: x")] and r["bars"] > 0 and "실패 1" in lines[-1]      # 실패를 숨기지 않는다


def test_api_fields_preview_and_save_m5_condition(cfg):
    a = _agent(cfg)
    a.store.upsert("kline_5m", SYM, _bars(end=m5_backfill.floor_to(uc.now_ms(), M5) - M5))
    a.rows[SYM] = {"symbol": SYM, "price": 100.0, "stale": False, "eligible": True, "turnover_24h": 5e7, "funding": 0.0001,
                   "triggered": []}
    c = TestClient(create_app(a, start_agent=False))
    f = c.get("/api/conditions/fields").json()
    keys = [x["key"] for x in f["fields_5m"]]
    assert {"chg_15m", "chg_4h", "low_gap_pct", "funding_pct"} <= set(keys) and "oi_chg_1h" not in keys and "5분봉" in f["note_5m"]
    spec = {"kind": "custom", "interval": "5", "top": 5, "min_turnover_24h_usdt": 1_000_000,
            "rules": [{"field": "rsi", "op": ">=", "value": 0}, {"field": "chg_4h", "op": ">=", "value": -100}], "rank_by": "chg_4h"}
    r = c.post("/api/conditions/preview", json=spec).json()
    assert [p["symbol"] for p in r["picks"]] == [SYM] and r["summary"].startswith("5분봉 기준 — ") and r["picks"][0]["why"][1]["ok"] is True
    assert c.post("/api/conditions/preview", json=spec | {"rules": [{"field": "oi_chg_1h", "op": ">=", "value": 1}]}).status_code == 422
    saved = c.post("/api/conditions", json=spec).json()
    assert saved["interval"] == "5" and saved["desc"].startswith("5분봉 기준 — ")
    cid = saved["id"]
    assert c.put(f"/api/conditions/{cid}", json={"interval": "60", "top": 3}).json()["interval"] == "5"       # 주기는 바꿀 수 없다
    assert [p["symbol"] for p in c.post(f"/api/conditions/{cid}/run").json()["picks"]] == [SYM]


def _burst(after_turnover: float, after_close: float, bars_after: int = 8) -> pl.DataFrame:
    """조용하다가 15분에 6% 오른 뒤 bars_after 개가 지난 5분봉."""
    n = N
    close = np.full(n, 100.0) + np.tile([0.0, 0.05], n // 2)
    to = np.full(n, 1e5)
    s = n - bars_after - 3
    close[s:s + 3] = [102.0, 104.0, 106.0]
    to[s:s + 3] = 1e6
    close[s + 3:], to[s + 3:] = after_close, after_turnover
    op = np.r_[close[0], close[:-1]]
    return _bars().with_columns(open=pl.Series(op), close=pl.Series(close), high=pl.Series(np.maximum(op, close)),
                                low=pl.Series(np.minimum(op, close)), turnover=pl.Series(to))


HOLD = [("burst_age_min", ">=", 30), ("burst_15m_pct", ">=", 4), ("burst_low_gap_pct", "<=", 15), ("hold_turnover_pct", ">=", 90), ("hold_rise_pct", ">=", 95)]


def test_hold_after_burst_waits_30_minutes_and_drops_faded_moves(cfg):
    t = cfg.research.ta

    def hit(k):
        v = m5.last_values(k, t)
        return all(v[f] is not None and uc._cmp(v[f], o, x) for f, o, x in HOLD), v
    ok, v = hit(_burst(1.2e6, 107.0))
    assert ok and v["burst_age_min"] == 40 and v["burst_15m_pct"] == pytest.approx((106 / 100.05 - 1) * 100, abs=0.06)
    assert v["hold_turnover_pct"] == pytest.approx(120, abs=0.01) and v["hold_rise_pct"] > 100
    assert not hit(_burst(2e5, 107.0))[0]                            # 거래대금이 식음
    assert not hit(_burst(1.2e6, 103.0))[0]                          # 오른 폭을 내줌
    assert not hit(_burst(1.2e6, 106.0, bars_after=5))[0]            # 아직 25분: 30분이 지나야 한다
    assert hit(_burst(1.2e6, 106.0, bars_after=6))[0]
    assert not hit(_burst(1.2e6, 106.0, bars_after=25))[0]           # 2시간이 지나면 빠진다
    k = _burst(1.2e6, 107.0)
    hole = m5.last_values(k.filter(pl.col("open_time") != k["open_time"][N - 4]), t)
    assert hole["hold_turnover_pct"] is None and not hit(k.filter(pl.col("open_time") != k["open_time"][N - 4]))[0]      # 빠진 봉이 있으면 판단 불가


def test_hold_range_excludes_the_burst_itself(cfg):
    v = m5.last_values(_burst(1.2e6, 107.0), cfg.research.ta)
    assert v["range_7d_pct"] < 1                                     # 첫 신호로 생긴 변동폭은 넣지 않는다


def test_hold_alert_fires_once_while_the_same_move_lasts(cfg, tmp_path, monkeypatch):
    a, svc, sent = _agent(cfg), _svc(cfg, tmp_path, Sent()), []
    create_app(a, start_agent=False, push=svc)
    monkeypatch.setattr(svc, "send", lambda p, **kw: sent.append(p["title"]))
    pick = {"symbol": SYM, "price": 1.0, "metrics": {"burst_age_min": 35.0}}
    d = {"cond": _cond(HOLD), "picks": [pick], "error": None, "notify_empty": False, "ts": T0, "uid": 0}

    def fire(x):
        next(h for h in a.cond_hooks if h.__name__ == "push_cond")([x])
        for th in threading.enumerate():
            if th is not threading.current_thread() and th.daemon:
                th.join(0.5)
    fire(d | {"new": [SYM]})
    fire(d | {"new": []})                                            # 같은 종목이 계속 맞는 동안에는 다시 울리지 않는다
    assert sent == ["오분 · 1종목 조회"]
    fire(d | {"cond": _cond([("chg_5m", ">=", 1)]), "new": []})      # 다른 조건은 예전 그대로
    assert len(sent) == 2


def test_hold_condition_brief_and_alert_only_for_new_symbols(cfg):
    c = uc.validate(_cond(HOLD, rank_by="hold_turnover_pct"))
    assert uc.is_hold(c) and not uc.is_hold(_cond([("chg_5m", ">=", 1)]))
    brief = uc.pick_brief(c, {"metrics": {"burst_age_min": 40.0, "burst_15m_pct": 6.0, "hold_turnover_pct": 120.0, "hold_rise_pct": 117.0}})
    assert brief == "첫 신호 뒤 40분, 15분 +6.0%, 거래대금 유지 120%, 상승분 유지 117%"
    assert set(uc.explain(c)["meaning"]) >= {f for f, _, _ in HOLD}


def test_ta_is_computed_once_until_bars_change(cfg, monkeypatch):
    """확정봉이 그대로면 지표를 다시 계산하지 않는다. 새 봉이 붙거나 저장본이 바뀌면 다시 계산하고, 오래되면 판단 불가로 돌린다."""
    store = ParquetStore(cfg)
    k = _bars()
    store.upsert("kline_5m", SYM, k.head(N - 1))
    calls, real, more, clock = [], m5.last_values, [], [T0 - M5 + 30_000]
    monkeypatch.setattr(m5, "last_values", lambda d, t: calls.append(1) or real(d, t))
    ta = uc.store_ta(cfg, now=lambda: clock[0], extra_bars_5m=lambda s: list(more))
    first = ta(SYM, "5")
    first["rsi"] = -1                                                 # 받은 쪽에서 고쳐도 기억한 값은 그대로다
    assert ta(SYM, "5")["rsi"] != -1 and len(calls) == 1
    store.upsert("kline_5m", SYM, k)                                  # 저장본이 바뀜
    clock[0] = T0 + 30_000
    assert ta(SYM, "5") == real(k, cfg.research.ta) and len(calls) == 2
    more.append((T0, 100.0, 101.0, 99.0, 100.5, 9e4))                 # 저장 전인 새 봉이 붙음
    clock[0] = T0 + M5 + 1000
    assert ta(SYM, "5")["chg_5m"] == pytest.approx((100.5 / k["close"][-1] - 1) * 100, abs=1e-4) and len(calls) == 3
    clock[0] = T0 + 10 * M5
    assert ta(SYM, "5") is None and len(calls) == 3
