"""기법별 과거 실측 빈도 계산 테스트. 데이터는 전부 모의(합성 가격)다."""
from __future__ import annotations

import math

import numpy as np
import polars as pl

from app.research.ta_frequency import SIGNALS, compute_symbol, run, summarize, volume_profile_poc

H = 3_600_000
T0 = 1_760_000_000_000 - (1_760_000_000_000 % H)


def synth(n: int = 1500, seed: int = 7, drop: tuple[int, int] | None = None) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    ret = rng.normal(0, 0.01, n) + 0.004 * np.sin(np.arange(n) / 40)  # 추세가 번갈아 나오게
    close = 100 * np.exp(np.cumsum(ret))
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.004, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.004, n))
    turnover = rng.uniform(5e5, 1.5e6, n)
    turnover[rng.choice(n, 30, replace=False)] *= 20  # 거래대금 급증 봉
    t = T0 + np.arange(n, dtype=np.int64) * H
    df = pl.DataFrame({"symbol": "MOCKUSDT", "open_time": t, "open": open_, "high": high, "low": low,
                       "close": close, "volume": turnover / close, "turnover": turnover})
    if drop:
        df = df.filter(~pl.col("open_time").is_between(T0 + drop[0] * H, T0 + drop[1] * H))
    return df


def test_signals_use_only_past_data(cfg):
    """신호 열은 그 봉까지의 데이터만으로 결정된다: 뒤를 잘라도 앞의 신호 값이 같다(누수 없음)."""
    c = cfg.research.ta
    full = compute_symbol(synth(), c)
    cut = 1100
    part = compute_symbol(synth().head(cut), c)
    keys = [s[0] for s in SIGNALS]
    assert full.head(cut).select(keys).equals(part.select(keys))
    assert sum(int(full[k].sum()) for k in keys) > 50  # 신호가 실제로 나옴


def test_every_signal_fires_on_synthetic_series(cfg):
    out = compute_symbol(synth(3000), cfg.research.ta)
    for key, *_ in SIGNALS:
        assert out[key].sum() > 0, key  # 상수 비교 버그(RSI 0건) 재발 방지


def test_forward_return_and_gap_exclusion(cfg):
    c = cfg.research.ta
    df = synth(1500, drop=(900, 905))
    out = compute_symbol(df, c).filter(pl.col("usable"))
    t = out["open_time"]
    gap_lo, gap_hi = T0 + 900 * H, T0 + 905 * H
    # 결과 창(뒤 24h)이나 지표 창(앞 lookback)이 빈 구간에 걸치는 시점은 쓰지 않는다
    assert not ((t >= gap_lo - c.horizon_h * H) & (t <= gap_hi + 200 * H)).any()
    src = df.sort("open_time")
    row = out.row(0, named=True)
    c0 = src.filter(pl.col("open_time") == row["open_time"])["close"][0]
    c1 = src.filter(pl.col("open_time") == row["open_time"] + c.horizon_h * H)["close"][0]
    assert math.isclose(row["fwd"], (c1 / c0 - 1) * 100, rel_tol=1e-9)


def test_volume_profile_poc_finds_heaviest_price():
    n = 200
    close = np.full(n, 100.0)
    close[::2] = 120.0
    turnover = np.where(close == 120.0, 10.0, 1.0)  # 120 근처에 거래대금이 몰림
    poc = volume_profile_poc(close, close, close, turnover, window=50, bin_pct=1.0)
    assert np.isnan(poc[:49]).all()
    assert abs(poc[-1] - 120.0) / 120.0 < 0.01


def test_summarize_counts(cfg):
    c = cfg.research.ta
    ev = pl.DataFrame({"symbol": ["A", "A", "B", "B"],
                       "open_time": [c.split_ms - H, c.split_ms - H, c.split_ms, c.split_ms + H],
                       "fwd": [6.0, -1.0, 2.0, -7.0]})
    s = summarize("x", "m", "s", "-", ev, c)
    assert (s.n, s.n_symbols, s.up_pct, s.down_pct) == (4, 2, 50.0, 50.0)
    assert (s.big_up_pct, s.big_down_pct) == (25.0, 25.0)
    assert (s.up_pct_first, s.up_pct_second, s.n_first, s.n_second) == (50.0, 50.0, 2, 2)


def test_run_on_store(cfg):
    from app.storage.parquet_store import ParquetStore
    store = ParquetStore(cfg)
    df = synth(1200).with_columns(close_time=pl.col("open_time") + H - 1,
                                  available_at=pl.col("open_time") + H, ingested_at=pl.col("open_time") + H)
    store.upsert("kline", "MOCKUSDT", df)
    res = run(cfg)
    assert res["symbols"] == 1 and res["stats"][0]["key"] == "baseline" and res["stats"][0]["n"] > 500
    for s in res["stats"]:
        if s["n"]:
            assert s["up_pct"] + s["down_pct"] <= 100.0
