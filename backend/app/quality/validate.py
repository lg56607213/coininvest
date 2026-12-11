"""수집 데이터 정합성 검사. 결측은 0으로 채우지 않고 '결측'으로 보고만 한다."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import polars as pl


@dataclass
class QualityResult:
    symbol: str
    dataset: str
    rows: int = 0
    first_ts: int | None = None
    last_ts: int | None = None
    expected: int | None = None
    missing: int = 0
    duplicates: int = 0
    unconfirmed: int = 0
    ohlc_violations: int = 0
    nonpositive_price: int = 0
    negative_volume: int = 0
    zero_volume_bars: int = 0
    turnover_spikes: int = 0
    misaligned_ts: int = 0
    irregular_intervals: int = 0
    gaps: list[tuple[int, int]] = field(default_factory=list)  # (gap_start, gap_end) 양끝 포함

    @property
    def missing_ratio(self) -> float:
        return (self.missing / self.expected) if self.expected else 0.0

    def hard_errors(self) -> int:
        return (self.duplicates + self.unconfirmed + self.ohlc_violations
                + self.nonpositive_price + self.negative_volume + self.misaligned_ts)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["missing_ratio"] = round(self.missing_ratio, 6)
        d["gaps"] = self.gaps[:20]
        d["gap_count"] = len(self.gaps)
        return d


def _grid_gaps(ts: list[int], start: int, end: int, step: int) -> list[tuple[int, int]]:
    """정렬된 ts 기준 [start, end] 격자에서 빠진 구간."""
    gaps = []
    expected = start
    for t in ts:
        if t < start or t > end:
            continue
        if t > expected:
            gaps.append((expected, t - step))
        expected = max(expected, t + step)
    if expected <= end:
        gaps.append((expected, end))
    return gaps


def validate_grid(df: pl.DataFrame, symbol: str, dataset: str, ts_col: str, step_ms: int,
                  expect_start: int, expect_end: int, as_of_ms: int) -> QualityResult:
    """고정 간격(kline, OI) 시계열 검사. expect_* 는 격자에 정렬된 양끝 포함 범위."""
    r = QualityResult(symbol=symbol, dataset=dataset, rows=df.height)
    r.expected = max(0, (expect_end - expect_start) // step_ms + 1)
    if df.height == 0:
        r.missing = r.expected
        if r.expected:
            r.gaps = [(expect_start, expect_end)]
        return r
    r.duplicates = df.height - df.unique(subset=["symbol", ts_col]).height
    s = df.sort(ts_col)
    ts = s[ts_col].to_list()
    r.first_ts, r.last_ts = ts[0], ts[-1]
    r.misaligned_ts = s.filter(pl.col(ts_col) % step_ms != 0).height
    r.unconfirmed = s.filter(pl.col("available_at") > as_of_ms).height
    uniq = sorted(set(ts))
    r.gaps = _grid_gaps(uniq, expect_start, expect_end, step_ms)
    r.missing = sum((b - a) // step_ms + 1 for a, b in r.gaps)
    if dataset == "kline":
        r.ohlc_violations = s.filter(
            (pl.col("high") < pl.max_horizontal("open", "close", "low"))
            | (pl.col("low") > pl.min_horizontal("open", "close", "high"))).height
        r.nonpositive_price = s.filter(
            (pl.col("open") <= 0) | (pl.col("high") <= 0) | (pl.col("low") <= 0) | (pl.col("close") <= 0)).height
        r.negative_volume = s.filter((pl.col("volume") < 0) | (pl.col("turnover") < 0)).height
        r.zero_volume_bars = s.filter(pl.col("volume") == 0).height
    elif dataset == "open_interest":
        r.negative_volume = s.filter(pl.col("open_interest") < 0).height
    return r


def flag_turnover_spikes(df: pl.DataFrame, ratio: float) -> int:
    if df.height == 0:
        return 0
    med = df.filter(pl.col("turnover") > 0)["turnover"].median()
    if not med:
        return 0
    return df.filter(pl.col("turnover") > med * ratio).height


def validate_funding(df: pl.DataFrame, symbol: str, allowed_ms: list[int], as_of_ms: int,
                     expect_start: int, expect_end: int) -> QualityResult:
    """펀딩은 주기가 종목·시기별로 달라 격자 대신 간격 검사. 허용 주기 밖 간격을 불규칙으로,
    최대 허용 주기보다 긴 간격을 결측 구간으로 본다."""
    r = QualityResult(symbol=symbol, dataset="funding", rows=df.height)
    if df.height == 0:
        return r
    r.duplicates = df.height - df.unique(subset=["symbol", "ts"]).height
    s = df.sort("ts").unique(subset=["symbol", "ts"], keep="last").sort("ts")
    ts = s["ts"].to_list()
    r.first_ts, r.last_ts = ts[0], ts[-1]
    r.unconfirmed = s.filter(pl.col("available_at") > as_of_ms).height
    max_iv = max(allowed_ms)
    # 정산 시각은 정시(시간 경계)여야 한다
    r.misaligned_ts = s.filter(pl.col("ts") % min(allowed_ms) != 0).height
    for a, b in zip(ts, ts[1:]):
        d = b - a
        if d not in allowed_ms:
            r.irregular_intervals += 1
        if d > max_iv:
            r.gaps.append((a + max_iv, b - 1))
    if ts[0] - expect_start > max_iv:
        r.gaps.insert(0, (expect_start, ts[0] - 1))
    if expect_end - ts[-1] > max_iv:
        r.gaps.append((ts[-1] + 1, expect_end))
    r.missing = len(r.gaps)  # 펀딩은 '결측 구간 수'로 보고
    return r
