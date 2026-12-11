"""시점 기준(as-of) 데이터 접근. 미래 데이터 누수 방지의 단일 관문.

모든 저장 행은 available_at(UTC ms) 을 가진다.
  kline:          available_at = close_time (확정 시각)
  open_interest:  available_at = ts + availability_lag_ms (보수적)
  funding:        available_at = ts + availability_lag_ms
특징 계산은 반드시 load_asof() 결과만 사용한다.
"""
from __future__ import annotations

import polars as pl


class LookaheadError(AssertionError):
    pass


def filter_asof(df: pl.DataFrame, as_of_ms: int) -> pl.DataFrame:
    """as_of 시점에 이미 확정·공개된 행만 남긴다."""
    return df.filter(pl.col("available_at") <= as_of_ms)


def assert_no_lookahead(df: pl.DataFrame, as_of_ms: int) -> None:
    """특징 입력 데이터의 max(available_at) <= prediction_at 검사."""
    if df.height == 0:
        return
    mx = df["available_at"].max()
    if mx is not None and mx > as_of_ms:
        bad = df.filter(pl.col("available_at") > as_of_ms).height
        raise LookaheadError(f"{bad} rows available after as_of={as_of_ms} (max={mx})")


def join_asof_features(base: pl.DataFrame, other: pl.DataFrame, prefix: str,
                       value_cols: list[str]) -> pl.DataFrame:
    """base(기준 시각 열 'as_of') 각 행에 대해 other 중 available_at <= as_of 인 최신 값을 붙인다."""
    # by 그룹이 있으면 polars가 정렬 검사를 못 하므로 (symbol, available_at)로 명시 정렬한다
    right = (other.select(["symbol", "available_at", *value_cols])
             .rename({c: f"{prefix}{c}" for c in value_cols})
             .sort(["symbol", "available_at"]))
    return base.sort(["symbol", "as_of"]).join_asof(right, left_on="as_of", right_on="available_at",
                                        by="symbol", strategy="backward",
                                        suffix=f"_{prefix}", check_sortedness=False).drop("available_at", strict=False)
