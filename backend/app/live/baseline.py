"""실시간 신호의 '평소 수준' 기준선. 저장된 과거 확정 데이터만 as-of 로 쓴다(P-2).

- 1시간 거래대금: 최근 N일, 같은 UTC 시간대 봉의 중앙값 (표본이 적으면 전체 시간대 중앙값)
- 펀딩비: 최근 N일 분포의 하위·상위 분위수
결측 구간은 행이 없으므로 중앙값·분위수 계산에서 자연히 빠진다(0으로 채우지 않음).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import polars as pl

from app.common.config import AppConfig
from app.common.timeutil import DAY_MS
from app.storage.asof import assert_no_lookahead
from app.storage.parquet_store import ParquetStore

log = logging.getLogger("live.baseline")
H1 = 3_600_000


@dataclass
class SymbolBaseline:
    symbol: str
    as_of: int
    turnover_by_hour: dict[int, float] = field(default_factory=dict)
    turnover_all: float | None = None
    turnover_recent: float | None = None   # 직전 recent_hours 확정봉 중앙값
    funding_low: float | None = None
    funding_high: float | None = None
    funding_n: int = 0

    def turnover_1h(self, hour_utc: int) -> float | None:
        v = self.turnover_by_hour.get(hour_utc)
        return v if v else (self.turnover_all or None)


def _query(store: ParquetStore, sql: str) -> pl.DataFrame | None:
    try:
        return store.duckdb_query(sql)
    except Exception as e:  # 데이터가 아직 없을 때
        log.warning("baseline query failed: %s", e)
        return None


def compute_baselines(cfg: AppConfig, store: ParquetStore, as_of: int) -> dict[str, SymbolBaseline]:
    b = cfg.live.baseline
    k_lo = as_of - b.turnover_days * DAY_MS
    f_lo = as_of - b.funding_days * DAY_MS
    out: dict[str, SymbolBaseline] = {}

    def get(sym: str) -> SymbolBaseline:
        return out.setdefault(sym, SymbolBaseline(sym, as_of))

    # as-of 관문: available_at <= as_of 인 확정 행만 쓰고, 결과에 쓴 행의 max(available_at)을 검사한다
    rows = _query(store, f"""
        SELECT symbol, CAST((open_time // {H1}) % 24 AS INTEGER) AS hour,
               median(turnover) AS med, count(*) AS n, max(available_at) AS max_avail
        FROM {{kline}}
        WHERE available_at <= {as_of} AND open_time >= {k_lo}
        GROUP BY 1, 2""")
    if rows is not None and rows.height:
        assert_no_lookahead(rows.rename({"max_avail": "available_at"}), as_of)
        for r in rows.iter_rows(named=True):
            if r["n"] >= b.turnover_min_samples and r["med"] is not None:
                get(r["symbol"]).turnover_by_hour[int(r["hour"])] = float(r["med"])
    allm = _query(store, f"""
        SELECT symbol, median(turnover) AS med FROM {{kline}}
        WHERE available_at <= {as_of} AND open_time >= {k_lo} GROUP BY 1""")
    if allm is not None:
        for r in allm.iter_rows(named=True):
            if r["med"] is not None:
                get(r["symbol"]).turnover_all = float(r["med"])
    r_lo = as_of - b.recent_hours * H1
    rec = _query(store, f"""
        SELECT symbol, median(turnover) AS med FROM {{kline}}
        WHERE available_at <= {as_of} AND open_time >= {r_lo} GROUP BY 1""")
    if rec is not None:
        for r in rec.iter_rows(named=True):
            if r["med"] is not None:
                get(r["symbol"]).turnover_recent = float(r["med"])
    fq = _query(store, f"""
        SELECT symbol, quantile_cont(funding_rate, {b.funding_low_q}) AS lo,
               quantile_cont(funding_rate, {b.funding_high_q}) AS hi, count(*) AS n,
               max(available_at) AS max_avail
        FROM {{funding}}
        WHERE available_at <= {as_of} AND ts >= {f_lo} GROUP BY 1""")
    if fq is not None and fq.height:
        assert_no_lookahead(fq.rename({"max_avail": "available_at"}), as_of)
        for r in fq.iter_rows(named=True):
            s = get(r["symbol"])
            s.funding_low, s.funding_high, s.funding_n = r["lo"], r["hi"], int(r["n"])
    return out
