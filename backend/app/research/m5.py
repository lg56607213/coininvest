"""5분봉 기준 조건 항목(2026-12-12 지시: 단기 트레이딩 중심, 5분봉 기준). 실시간 판정과 과거 실측이 같은 계산을 쓴다.

입력은 빈 시각을 포함한 고른 5분 격자(open_time·open·high·low·close·turnover, 빠진 봉은 null)이고, 빠진 봉이 창에 걸리면
그 값은 null(판단 불가)이 된다 — 0이나 보간값으로 채우지 않는다. 지표 기준값(이평·RSI·볼린저·MACD)은 research.ta 를 5분봉에 그대로 적용한다.
"""
from __future__ import annotations

import math

import polars as pl

from app.common.config import TaResearchCfg
from app.common.indicators import add_indicators, warmup_bars

M5 = 300_000
HOUR = 12            # 1시간 = 5분봉 12개
DAY = 288            # 24시간 = 5분봉 288개
COLS = ["open_time", "open", "high", "low", "close", "turnover"]
FEATURES = ["chg_5m", "chg_15m", "chg_1h", "chg_4h", "chg_24h", "turnover_24h", "rvol_5m_recent", "rvol_1h_recent", "rsi", "bb_pctb",
            "bb_width_pct", "ma_fast_gap_pct", "ma_slow_gap_pct", "ma_long_gap_pct", "ma_align", "macd_hist_pct", "high_gap_pct",
            "low_gap_pct", "flow_rise_pct", "flow_up_bars", "flow_turnover_ratio",
            "burst_15m_pct", "burst_age_min", "burst_low_gap_pct", "hold_turnover_pct", "hold_rise_pct", "range_7d_pct"]
BURST = 3            # 급등 첫 신호를 보는 폭: 15분 = 5분봉 3개
HOLD_MIN = 6         # 첫 신호 뒤 적어도 30분이 지나야 본다
HOLD_MAX = 24        # 첫 신호 뒤 2시간까지만 본다


def min_bars(t: TaResearchCfg) -> int:
    """모든 항목이 값을 가지려면 필요한 연속 5분봉 수(지표 준비 구간 + 24시간 + 1)."""
    return warmup_bars(t) + DAY + 1


def grid(k: pl.DataFrame) -> pl.DataFrame:
    """빠진 시각을 null 행으로 둔 고른 5분 격자. at = 봉 마감 시각(판정 시각)."""
    k = k.select(COLS).unique("open_time").sort("open_time")
    g = pl.DataFrame({"open_time": pl.int_range(k["open_time"][0], k["open_time"][-1] + M5, M5, eager=True)})
    return g.join(k, on="open_time", how="left").with_columns(at=pl.col("open_time") + M5)


def add_features(d: pl.DataFrame, t: TaResearchCfg) -> pl.DataFrame:
    """격자에 FEATURES 열을 붙인다. 지수평균 지표가 시작값 영향을 벗어나기 전 구간은 null."""
    cl, op, to = pl.col("close"), pl.col("open"), pl.col("turnover")
    half = HOUR // 2
    d = add_indicators(d, t).with_row_index("_i").with_columns(
        chg_5m=(cl / cl.shift(1) - 1) * 100, chg_15m=(cl / cl.shift(3) - 1) * 100, chg_1h=(cl / cl.shift(HOUR) - 1) * 100,
        chg_4h=(cl / cl.shift(4 * HOUR) - 1) * 100, chg_24h=(cl / cl.shift(DAY) - 1) * 100,
        turnover_24h=to.rolling_sum(DAY),
        rvol_5m_recent=to / to.rolling_median(DAY).shift(1),
        rvol_1h_recent=to.rolling_sum(HOUR) / (to.rolling_median(DAY).shift(HOUR) * HOUR),
        rsi=pl.col("rsi").fill_nan(None),
        bb_pctb=pl.when(pl.col("bb_up") > pl.col("bb_lo")).then((cl - pl.col("bb_lo")) / (pl.col("bb_up") - pl.col("bb_lo"))),
        bb_width_pct=pl.when(pl.col("bb_up") > pl.col("bb_lo")).then((pl.col("bb_up") - pl.col("bb_lo")) / pl.col("bb_mid") * 100),
        ma_fast_gap_pct=(cl / pl.col("ma_f") - 1) * 100, ma_slow_gap_pct=(cl / pl.col("ma_s") - 1) * 100,
        ma_long_gap_pct=(cl / pl.col("ma_l") - 1) * 100,
        ma_align=pl.when(pl.any_horizontal(pl.col("ma_f", "ma_s", "ma_l").is_null()) | cl.is_null()).then(None)
        .when((cl > pl.col("ma_f")) & (pl.col("ma_f") > pl.col("ma_s")) & (pl.col("ma_s") > pl.col("ma_l"))).then(1)
        .when((cl < pl.col("ma_f")) & (pl.col("ma_f") < pl.col("ma_s")) & (pl.col("ma_s") < pl.col("ma_l"))).then(-1).otherwise(0),
        macd_hist_pct=pl.col("macd_hist") / cl * 100,
        high_gap_pct=(cl / pl.col("high").rolling_max(DAY).shift(1) - 1) * 100,
        low_gap_pct=(cl / pl.col("low").rolling_min(DAY).shift(1) - 1) * 100,
        flow_rise_pct=(cl / op.shift(HOUR - 1) - 1) * 100,
        flow_up_bars=(cl > op).cast(pl.Int32).rolling_sum(HOUR),
        flow_turnover_ratio=to.rolling_sum(HOUR - half) / to.rolling_sum(half).shift(HOUR - half),
    )
    warm = warmup_bars(t)
    ta = ["rsi", "bb_pctb", "bb_width_pct", "ma_fast_gap_pct", "ma_slow_gap_pct", "ma_long_gap_pct", "ma_align", "macd_hist_pct"]
    d = d.with_columns([pl.when(pl.col("_i") >= warm).then(pl.col(x)).otherwise(None).alias(x) for x in ta]).drop("_i")
    return add_hold(d)


def add_hold(d: pl.DataFrame) -> pl.DataFrame:
    """급등 첫 신호가 난 뒤에도 힘이 남아 있는지(2026-12-26 지시: "30분 이후 검색되도록, 불이 바로 꺼지지 않는지").

    30분~2시간 전에 끝난 15분 구간 가운데 가장 많이 오른 구간을 '첫 신호'로 잡고, 그 뒤 지금까지를 견준다.
    보는 구간에 빠진 봉이 있으면 null(판단 불가)."""
    cl, to = pl.col("close"), pl.col("turnover")
    lags = range(HOLD_MIN, HOLD_MAX + 1)
    d = d.with_columns([(cl.shift(k) / cl.shift(k + BURST) - 1).alias(f"_q{k}") for k in range(HOLD_MIN - 1, HOLD_MAX + 1)])
    d = d.with_columns(_ok=pl.all_horizontal([pl.col(f"_q{k}").is_not_null() for k in lags]))
    # 한 봉 뒤로 옮긴 15분이 더 많이 올랐으면 아직 오르는 도중을 자른 것이므로 첫 신호로 치지 않는다(30분이 덜 지난 급등이 섞이지 않게)
    d = d.with_columns([pl.when(pl.col(f"_q{k}") >= pl.col(f"_q{k - 1}")).then(pl.col(f"_q{k}")).alias(f"_r{k}") for k in lags])
    d = d.with_columns(_r=pl.max_horizontal([f"_r{k}" for k in lags]))
    d = d.with_columns(_k=pl.when(pl.col("_ok")).then(pl.coalesce([pl.when(pl.col(f"_r{k}") == pl.col("_r")).then(pl.lit(k)) for k in lags])))

    def at_k(f) -> pl.Expr:                          # 첫 신호가 난 자리(_k 봉 전)에 맞는 값
        return pl.coalesce([pl.when(pl.col("_k") == k).then(f(k)) for k in lags])

    d = d.with_columns(
        _base=at_k(lambda k: cl.shift(k + BURST)), _top=at_k(lambda k: pl.col("high").rolling_max(BURST).shift(k)),
        _bt=at_k(lambda k: to.rolling_mean(BURST).shift(k)), _ht=at_k(lambda k: to.rolling_mean(k)),
        burst_low_gap_pct=at_k(lambda k: (cl.shift(k) / pl.col("low").rolling_min(DAY).shift(k) - 1) * 100),
        _rng=(pl.col("high").rolling_max(DAY) / pl.col("low").rolling_min(DAY) - 1) * 100,
    )
    return d.with_columns(
        burst_15m_pct=pl.when(pl.col("_ok")).then(pl.col("_r") * 100),
        burst_age_min=pl.col("_k") * (M5 // 60_000),
        hold_turnover_pct=pl.when(pl.col("_bt") > 0).then(pl.col("_ht") / pl.col("_bt") * 100),
        hold_rise_pct=pl.when(pl.col("_top") > pl.col("_base")).then((cl - pl.col("_base")) / (pl.col("_top") - pl.col("_base")) * 100),
        # 첫 신호 자체는 빼고 그 앞 7일. 상장한 지 7일이 안 됐으면 있는 만큼(24시간 이상)만 본다
        range_7d_pct=pl.col("_rng").rolling_max(7 * DAY, min_samples=1).shift(HOLD_MAX + BURST),
    ).drop([c for c in d.columns if c.startswith("_")])


def last_values(k: pl.DataFrame, t: TaResearchCfg) -> dict:
    """확정 5분봉(오래된 → 최신)의 마지막 봉 기준 항목 값. 값이 없거나 유한하지 않으면 None."""
    if k.height == 0:
        return {f: None for f in FEATURES}
    row = add_features(grid(k), t).row(-1, named=True)
    out = {}
    for f in FEATURES:
        v = row.get(f)
        out[f] = round(float(v), 4) if v is not None and math.isfinite(v) else None
    return out
