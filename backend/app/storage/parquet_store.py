"""종목별 Parquet 저장소 (단일 writer 전제).

경로: {data_dir}/raw/{exchange}/{category}/{dataset}/symbol={SYMBOL}/data.parquet
1시간봉 2년 ≈ 17,520행/종목으로 작아서 종목 단위 1파일로 둔다(월 분할은 5분봉 도입 시).
쓰기는 임시 파일 작성 후 원자적 교체(os.replace)로 반쯤 쓰인 파일을 남기지 않는다.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import duckdb
import polars as pl

from app.common.config import AppConfig

KEYS = {"kline": ["symbol", "open_time"], "open_interest": ["symbol", "ts"], "funding": ["symbol", "ts"],
        "kline_5m": ["symbol", "open_time"]}  # kline_5m: 실시간 에이전트가 쌓는 5분 확정봉(kline과 같은 열)
TS_COL = {"kline": "open_time", "open_interest": "ts", "funding": "ts", "kline_5m": "open_time"}


class ParquetStore:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.root = cfg.resolve(cfg.storage.data_dir) / cfg.storage.raw_subdir / cfg.exchange / cfg.category

    def path(self, dataset: str, symbol: str) -> Path:
        return self.root / dataset / f"symbol={symbol}" / "data.parquet"

    def read(self, dataset: str, symbol: str) -> pl.DataFrame | None:
        p = self.path(dataset, symbol)
        return pl.read_parquet(p) if p.exists() else None

    def upsert(self, dataset: str, symbol: str, df: pl.DataFrame) -> int:
        """기존 데이터와 병합, 키 중복은 최신 수집분 유지. 저장 후 총 행 수 반환."""
        old = self.read(dataset, symbol)
        merged = df if old is None else pl.concat([old, df.select(old.columns)])
        merged = (merged.sort("ingested_at")
                  .unique(subset=KEYS[dataset], keep="last")
                  .sort(TS_COL[dataset]))
        if merged.height == 0:
            return 0
        p = self.path(dataset, symbol)
        p.parent.mkdir(parents=True, exist_ok=True)
        # 임시 파일은 프로세스·스레드마다 따로 둔다: 보충 작업(m5_backfill)과 에이전트가 같은 종목을 동시에 쓰면 서로의 임시 파일을 치워 실패했다
        tmp = p.with_suffix(f".parquet.{os.getpid()}.{threading.get_ident()}.tmp")
        merged.write_parquet(tmp, compression=self.cfg.storage.parquet_compression)
        os.replace(tmp, p)
        return merged.height

    def ts_range(self, dataset: str, symbol: str) -> tuple[int, int] | None:
        df = self.read(dataset, symbol)
        if df is None or df.height == 0:
            return None
        c = TS_COL[dataset]
        return int(df[c].min()), int(df[c].max())

    def symbols(self, dataset: str) -> list[str]:
        d = self.root / dataset
        if not d.exists():
            return []
        return sorted(p.name.split("=", 1)[1] for p in d.glob("symbol=*") if (p / "data.parquet").exists())

    def duckdb_query(self, sql_template: str) -> pl.DataFrame:
        """{kline}/{open_interest}/{funding} 자리표시자를 parquet glob 으로 치환해 DuckDB로 조회."""
        globs = {ds: (self.root / ds / "symbol=*" / "data.parquet").as_posix() for ds in KEYS}
        sql = sql_template.format(**{k: f"read_parquet('{v}', hive_partitioning=false)" for k, v in globs.items()})
        with duckdb.connect() as con:
            return con.sql(sql).pl()
