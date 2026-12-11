"""저장/품질검사 테스트 (모의 데이터)."""
from __future__ import annotations

import polars as pl

from app.collectors.bybit_public import normalize_kline
from app.quality.validate import validate_funding, validate_grid
from app.storage.parquet_store import ParquetStore
from conftest import H, T0, mock_kline_rows


def _kl(start, n, ingested=1):
    return normalize_kline("X", mock_kline_rows(start, n), H, 10**15, ingested)


def test_upsert_dedup_and_idempotent(cfg):
    st = ParquetStore(cfg)
    assert st.upsert("kline", "X", _kl(T0, 10)) == 10
    assert st.upsert("kline", "X", _kl(T0 + 5 * H, 10, ingested=2)) == 15  # 5개 겹침
    assert st.upsert("kline", "X", _kl(T0 + 5 * H, 10, ingested=2)) == 15  # 재실행 멱등
    df = st.read("kline", "X")
    assert df["open_time"].n_unique() == df.height == 15
    assert st.ts_range("kline", "X") == (T0, T0 + 14 * H)
    assert not list(st.path("kline", "X").parent.glob("*.tmp"))


def test_duckdb_query_reads_store(cfg):
    st = ParquetStore(cfg)
    st.upsert("kline", "X", _kl(T0, 3))
    out = st.duckdb_query("SELECT count(*) AS n FROM {kline}")
    assert out["n"][0] == 3


def test_validate_grid_detects_gap_dup_and_ohlc():
    df = pl.concat([_kl(T0, 3), _kl(T0 + 5 * H, 3), _kl(T0, 1)])  # T0+3H,T0+4H 결측, T0 중복
    bad = df.with_columns(pl.when(pl.col("open_time") == T0 + 6 * H).then(0.5).otherwise(pl.col("high")).alias("high"))
    r = validate_grid(bad, "X", "kline", "open_time", H, T0, T0 + 8 * H, as_of_ms=10**15)
    assert r.duplicates == 1
    assert r.gaps == [(T0 + 3 * H, T0 + 4 * H), (T0 + 8 * H, T0 + 8 * H)]
    assert r.missing == 3 and r.expected == 9
    assert r.ohlc_violations == 1


def test_validate_grid_flags_unconfirmed_rows():
    r = validate_grid(_kl(T0, 3), "X", "kline", "open_time", H, T0, T0 + 2 * H, as_of_ms=T0 + 2 * H)
    assert r.unconfirmed == 1  # 마지막 봉 close_time=T0+3H > as_of
    assert r.hard_errors() == 1


def test_validate_funding_intervals_and_gaps():
    ts = [T0, T0 + 8 * H, T0 + 16 * H, T0 + 20 * H, T0 + 60 * H]  # 4h 전환 후 40h 공백
    df = pl.DataFrame({"symbol": ["X"] * 5, "ts": ts, "funding_rate": [0.0001] * 5,
                       "available_at": ts, "ingested_at": [0] * 5})
    r = validate_funding(df, "X", [H, 2 * H, 4 * H, 8 * H], as_of_ms=10**15, expect_start=T0, expect_end=T0 + 60 * H)
    assert r.irregular_intervals == 1 and len(r.gaps) == 1 and r.duplicates == 0
