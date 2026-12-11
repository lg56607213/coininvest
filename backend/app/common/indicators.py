"""차트·연구·실시간 화면이 함께 쓰는 지표 정의. 정의는 여기 한 곳에만 둔다(DEV_PLAN_v1 §3.2).

모든 지표는 후행 창만 쓴다(i번째 값은 0..i번째 봉으로만 계산). 기준값은 configs/default.yaml 의 research.ta.
"""
from __future__ import annotations

import polars as pl

from app.common.config import TaResearchCfg

INDICATOR_COLS = ["ma_f", "ma_s", "ma_l", "bb_mid", "bb_up", "bb_lo", "rsi", "macd", "macd_sig", "macd_hist"]


def add_indicators(df: pl.DataFrame, c: TaResearchCfg) -> pl.DataFrame:
    """open_time 오름차순 봉(close 열 필요)에 지표 열을 붙인다. 창이 차지 않은 이동평균·볼린저는 null."""
    cl = pl.col("close")
    delta = cl.diff()
    gain = delta.clip(lower_bound=0)
    loss = (-delta).clip(lower_bound=0)
    a = 1.0 / c.rsi_len
    macd = cl.ewm_mean(span=c.macd_fast, adjust=False) - cl.ewm_mean(span=c.macd_slow, adjust=False)
    return df.with_columns(
        ma_f=cl.rolling_mean(c.ma_fast),
        ma_s=cl.rolling_mean(c.ma_slow),
        ma_l=cl.rolling_mean(c.ma_long),
        bb_mid=cl.rolling_mean(c.bb_len),
        bb_sd=cl.rolling_std(c.bb_len, ddof=0),
        rsi=100 - 100 / (1 + gain.ewm_mean(alpha=a, adjust=False) / loss.ewm_mean(alpha=a, adjust=False)),
        macd=macd,
    ).with_columns(
        bb_up=pl.col("bb_mid") + c.bb_k * pl.col("bb_sd"),
        bb_lo=pl.col("bb_mid") - c.bb_k * pl.col("bb_sd"),
        macd_sig=pl.col("macd").ewm_mean(span=c.macd_signal, adjust=False),
    ).with_columns(macd_hist=pl.col("macd") - pl.col("macd_sig"))


def warmup_bars(c: TaResearchCfg) -> int:
    """지수평균 지표(RSI·MACD)가 시작값의 영향을 벗어나고 장기 이평 창이 차는 데 필요한 앞쪽 봉 수."""
    return max(c.ma_long, c.macd_slow * 4, c.rsi_len * 4)


def chart_indicators(df: pl.DataFrame, c: TaResearchCfg) -> dict[str, list[float | None]]:
    """화면용: 지표 열을 목록으로. 표본이 모자란 앞 구간은 None(추정해서 채우지 않는다)."""
    d = add_indicators(df, c).with_row_index("_i")
    need = {"rsi": c.rsi_len, "macd": c.macd_slow - 1, "macd_sig": c.macd_slow + c.macd_signal - 2,
            "macd_hist": c.macd_slow + c.macd_signal - 2}
    out: dict[str, list[float | None]] = {}
    for k in INDICATOR_COLS:
        col = pl.col(k).fill_nan(None)
        if k in need:
            col = pl.when(pl.col("_i") >= need[k]).then(col).otherwise(None)
        out[k] = d.select(col.alias(k))[k].to_list()
    return out
