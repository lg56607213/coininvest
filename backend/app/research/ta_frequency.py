"""기술적 분석 기법별 과거 실측 빈도.

각 기법의 신호(조건이 처음 성립한 1시간봉)가 나온 뒤 horizon_h 시간 동안 실제로 가격이
올랐는지/내렸는지를 2년치 전 종목에서 센다. 확률 모델이 아니라 과거 기록의 집계다(P-8).

- 지표는 그 봉까지의 과거 데이터만 쓴다(후행 창). 결과(forward return)만 미래를 본다.
- 결측: 지표 창 안에 빠진 봉이 있거나 정확히 horizon_h 뒤 봉이 없으면 그 시점은 제외한다(0·보간 없음).
- 거래 비용·슬리피지는 반영하지 않는다. 상장폐지 종목이 없어 생존편향이 있다.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

import numpy as np
import polars as pl

from app.common.config import AppConfig, TaResearchCfg, load_config
from app.storage.parquet_store import ParquetStore

H_MS = 3_600_000

# (키, 기법, 신호, 통념상 기대 방향)
SIGNALS: list[tuple[str, str, str, str]] = [
    ("ma_golden", "이동평균", "골든크로스 (단기선이 장기선 위로)", "상승"),
    ("ma_dead", "이동평균", "데드크로스 (단기선이 장기선 아래로)", "하락"),
    ("ma_long_up", "이동평균", "장기 이평선 상향 돌파", "상승"),
    ("ma_long_down", "이동평균", "장기 이평선 하향 이탈", "하락"),
    ("bb_upper", "볼린저밴드", "상단 밴드 돌파", "상승(추세) / 하락(과열)"),
    ("bb_lower", "볼린저밴드", "하단 밴드 이탈", "하락(추세) / 상승(반등)"),
    ("rsi_over", "RSI", "과매수 진입 (70 위로)", "하락(과열)"),
    ("rsi_under", "RSI", "과매도 진입 (30 아래로)", "상승(반등)"),
    ("macd_up", "MACD", "시그널선 상향 교차", "상승"),
    ("macd_down", "MACD", "시그널선 하향 교차", "하락"),
    ("vp_up", "매물대", "7일 최대 매물대(POC) 위로 돌파", "상승"),
    ("vp_down", "매물대", "7일 최대 매물대(POC) 아래로 이탈", "하락"),
    ("don_up", "가격 채널", "7일 최고가 돌파", "상승"),
    ("don_down", "가격 채널", "7일 최저가 이탈", "하락"),
    ("rvol_up", "거래대금", "거래대금 급증 + 양봉", "상승"),
    ("rvol_down", "거래대금", "거래대금 급증 + 음봉", "하락"),
]


def volume_profile_poc(high: np.ndarray, low: np.ndarray, close: np.ndarray, turnover: np.ndarray,
                       window: int, bin_pct: float, max_cells: int = 150_000_000) -> np.ndarray:
    """봉 t까지 직전 window개 봉의 거래대금 가격분포에서 가장 큰 구간(POC)의 가격. 창이 차기 전은 NaN.

    대표가(고·저·종 평균)를 로그 가격 구간에 넣고 거래대금으로 가중한다. 구간 눈금은 데이터와 무관한
    고정 격자(log(price)/step)라서 미래 가격이 과거 시점의 구간 경계를 바꾸지 않는다(누수 없음).
    계산량이 max_cells를 넘으면 전부 NaN을 돌려준다(그 종목은 매물대 신호 없음).
    """
    t_len = len(close)
    out = np.full(t_len, np.nan)
    if t_len < window:
        return out
    tp = (high + low + close) / 3.0
    ok = np.isfinite(tp) & (tp > 0) & np.isfinite(turnover)
    if not ok.any():
        return out
    step = math.log1p(bin_pct / 100.0)
    grid = np.floor(np.log(np.where(ok, tp, 1.0)) / step).astype(np.int64)  # 절대 격자 번호
    g0 = int(grid[ok].min())                     # 배열 위치 보정일 뿐, 구간 경계는 바뀌지 않음
    n_bins = int(grid[ok].max()) - g0 + 1
    if t_len * n_bins > max_cells:
        return out
    b = np.where(ok, grid - g0, 0)
    w = np.where(ok, turnover, 0.0)
    cum = np.zeros((t_len + 1, n_bins), dtype=np.float64)
    cum[np.arange(1, t_len + 1), b] = w
    np.cumsum(cum, axis=0, out=cum)
    win = cum[window:] - cum[:-window]          # 행 i → 봉 i..i+window-1
    # 동률이면 가격이 낮은 구간(argmax 첫 번째). 위치 보정과 무관하게 같은 구간이 뽑힌다
    poc = np.argmax(win, axis=1)
    out[window - 1:] = np.exp((poc + g0 + 0.5) * step)
    return out


def _cross_up(x: str, y: str) -> pl.Expr:
    """x가 이번 봉에 y 위로 올라섬(직전 봉은 y 이하). 열 이름만 받는다(상수는 shift하면 null이 된다)."""
    return (pl.col(x) > pl.col(y)) & (pl.col(x).shift(1) <= pl.col(y).shift(1))


def compute_symbol(df: pl.DataFrame, c: TaResearchCfg) -> pl.DataFrame:
    """한 종목의 지표·신호·결과 열. 지표는 후행 창만 쓴다."""
    df = df.sort("open_time")
    cl = pl.col("close")
    delta = cl.diff()
    gain = delta.clip(lower_bound=0)
    loss = (-delta).clip(lower_bound=0)
    a = 1.0 / c.rsi_len
    macd = cl.ewm_mean(span=c.macd_fast, adjust=False) - cl.ewm_mean(span=c.macd_slow, adjust=False)
    lookback = max(c.ma_long, c.vp_window_h, c.donchian_h + 1, c.rvol_window_h + 1, c.macd_slow * 4)
    d = df.with_columns(
        ma_f=cl.rolling_mean(c.ma_fast),
        ma_s=cl.rolling_mean(c.ma_slow),
        ma_l=cl.rolling_mean(c.ma_long),
        bb_mid=cl.rolling_mean(c.bb_len),
        bb_sd=cl.rolling_std(c.bb_len, ddof=0),
        rsi=100 - 100 / (1 + gain.ewm_mean(alpha=a, adjust=False) / loss.ewm_mean(alpha=a, adjust=False)),
        macd=macd,
        don_hi=pl.col("high").rolling_max(c.donchian_h).shift(1),
        don_lo=pl.col("low").rolling_min(c.donchian_h).shift(1),
        rvol=pl.col("turnover") / pl.col("turnover").rolling_median(c.rvol_window_h).shift(1),
        to_24h=pl.col("turnover").rolling_sum(24),
        hist_ok=(pl.col("open_time") - pl.col("open_time").shift(lookback)) == lookback * H_MS,
        fwd=(cl.shift(-c.horizon_h) / cl - 1) * 100,
        fwd_ok=(pl.col("open_time").shift(-c.horizon_h) - pl.col("open_time")) == c.horizon_h * H_MS,
    ).with_columns(
        bb_up=pl.col("bb_mid") + c.bb_k * pl.col("bb_sd"),
        bb_lo=pl.col("bb_mid") - c.bb_k * pl.col("bb_sd"),
        macd_sig=pl.col("macd").ewm_mean(span=c.macd_signal, adjust=False),
    )
    poc = volume_profile_poc(d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy(),
                             d["turnover"].to_numpy(), c.vp_window_h, c.vp_bin_pct)
    d = d.with_columns(poc=pl.Series(poc).fill_nan(None))
    rv = (pl.col("rvol") >= c.rvol_mult).fill_null(False)
    rv_onset = rv & ~rv.shift(1).fill_null(False)
    d = d.with_columns(
        ma_golden=_cross_up("ma_f", "ma_s"),
        ma_dead=_cross_up("ma_s", "ma_f"),
        ma_long_up=_cross_up("close", "ma_l"),
        ma_long_down=_cross_up("ma_l", "close"),
        bb_upper=_cross_up("close", "bb_up"),
        bb_lower=_cross_up("bb_lo", "close"),
        rsi_over=(pl.col("rsi") > c.rsi_high) & (pl.col("rsi").shift(1) <= c.rsi_high),
        rsi_under=(pl.col("rsi") < c.rsi_low) & (pl.col("rsi").shift(1) >= c.rsi_low),
        macd_up=_cross_up("macd", "macd_sig"),
        macd_down=_cross_up("macd_sig", "macd"),
        vp_up=_cross_up("close", "poc"),
        vp_down=_cross_up("poc", "close"),
        don_up=_cross_up("close", "don_hi"),
        don_down=_cross_up("don_lo", "close"),
        rvol_up=rv_onset & (pl.col("close") > pl.col("open")),
        rvol_down=rv_onset & (pl.col("close") < pl.col("open")),
        usable=pl.col("hist_ok").fill_null(False) & pl.col("fwd_ok").fill_null(False)
        & pl.col("fwd").is_not_null() & (pl.col("to_24h") >= c.min_turnover_24h_usdt).fill_null(False),
    )
    keys = [s[0] for s in SIGNALS]
    return d.select(["symbol", "open_time", "fwd", "usable", *[pl.col(k).fill_null(False) for k in keys]])


@dataclass
class Stat:
    key: str
    method: str
    signal: str
    belief: str
    n: int
    n_symbols: int
    up_pct: float | None
    down_pct: float | None
    mean_pct: float | None
    median_pct: float | None
    big_up_pct: float | None
    big_down_pct: float | None
    up_pct_first: float | None
    up_pct_second: float | None
    n_first: int
    n_second: int


def _share(mask: pl.Series) -> float | None:
    return round(100.0 * float(mask.mean()), 1) if mask.len() else None


def summarize(key: str, method: str, signal: str, belief: str, ev: pl.DataFrame,
              c: TaResearchCfg) -> Stat:
    if ev.height == 0:
        return Stat(key, method, signal, belief, 0, 0, None, None, None, None, None, None, None, None, 0, 0)
    f = ev["fwd"]
    first = ev.filter(pl.col("open_time") < c.split_ms)["fwd"]
    second = ev.filter(pl.col("open_time") >= c.split_ms)["fwd"]
    return Stat(
        key, method, signal, belief, ev.height, ev["symbol"].n_unique(),
        _share(f > 0), _share(f < 0), round(float(f.mean()), 2), round(float(f.median()), 2),
        _share(f >= c.big_move_pct), _share(f <= -c.big_move_pct),
        _share(first > 0), _share(second > 0), first.len(), second.len(),
    )


def run(cfg: AppConfig, symbols: list[str] | None = None) -> dict:
    c = cfg.research.ta
    store = ParquetStore(cfg)
    syms = symbols or store.symbols("kline")
    t0 = time.time()
    parts: list[pl.DataFrame] = []
    skipped: list[str] = []
    for s in syms:
        df = store.read("kline", s)
        if df is None or df.height < c.ma_long + c.horizon_h + 10:
            skipped.append(s)
            continue
        parts.append(compute_symbol(df, c).filter(pl.col("usable")))
    allv = pl.concat(parts) if parts else pl.DataFrame(schema={"symbol": pl.String, "open_time": pl.Int64,
                                                               "fwd": pl.Float64})
    stats = [asdict(summarize("baseline", "기준", "조건 없음 (전체 시점)", "-",
                              allv.select("symbol", "open_time", "fwd"), c))]
    for key, method, signal, belief in SIGNALS:
        ev = allv.filter(pl.col(key)).select("symbol", "open_time", "fwd") if allv.height else allv
        stats.append(asdict(summarize(key, method, signal, belief, ev, c)))
    span = [int(allv["open_time"].min()), int(allv["open_time"].max())] if allv.height else [None, None]
    return {"generated_at_ms": int(time.time() * 1000), "horizon_h": c.horizon_h,
            "big_move_pct": c.big_move_pct, "symbols": len(syms) - len(skipped), "skipped": skipped,
            "span_ms": span, "split_ms": c.split_ms, "elapsed_sec": round(time.time() - t0, 1),
            "config": c.model_dump(), "stats": stats}


def _d(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def to_markdown(res: dict) -> str:
    def f(v, suf=""):
        return "-" if v is None else f"{v}{suf}"
    h, big = res["horizon_h"], res["big_move_pct"]
    lines = [
        f"# 기술적 분석 기법별 과거 실측 빈도 ({h}시간 뒤)",
        "",
        f"- 데이터: Bybit USDT 무기한 {res['symbols']}종목 1시간봉, {_d(res['span_ms'][0])} ~ {_d(res['span_ms'][1])} UTC",
        f"- 결과: 신호 봉 종가 → {h}시간 뒤 종가 변화율. 거래 비용 미반영, 상장폐지 종목 없음(생존편향)",
        "- **확률·예측이 아니라 과거 기록의 집계**입니다. 같은 시각 여러 종목이 함께 움직인 경우가 섞여 있어 표본이 서로 독립이 아닙니다.",
        f"- 앞/뒤 1년 상승 비율: 경계 {_d(res['split_ms'])}. 두 값이 크게 다르면 시기에 따라 결과가 바뀐다는 뜻입니다.",
        "",
        f"| 기법 | 신호 | 통념 | 표본 | 종목 | 상승 비율 | 하락 비율 | 평균 % | 중앙값 % | +{big}% 이상 | -{big}% 이하 | 앞 1년 상승 | 뒤 1년 상승 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in res["stats"]:
        lines.append(
            f"| {s['method']} | {s['signal']} | {s['belief']} | {s['n']:,} | {s['n_symbols']} | "
            f"{f(s['up_pct'], '%')} | {f(s['down_pct'], '%')} | {f(s['mean_pct'])} | {f(s['median_pct'])} | "
            f"{f(s['big_up_pct'], '%')} | {f(s['big_down_pct'], '%')} | {f(s['up_pct_first'], '%')} | "
            f"{f(s['up_pct_second'], '%')} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="기술적 분석 기법별 과거 실측 빈도")
    ap.add_argument("--symbols", nargs="*")
    args = ap.parse_args()
    cfg = load_config()
    res = run(cfg, args.symbols)
    rep = cfg.resolve(cfg.storage.reports_dir)
    rep.mkdir(parents=True, exist_ok=True)
    md = to_markdown(res)
    (rep / "ta_frequency_latest.md").write_text(md, encoding="utf-8")
    (rep / "ta_frequency_latest.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(md)
    print(f"elapsed {res['elapsed_sec']}s, skipped {len(res['skipped'])}")


if __name__ == "__main__":
    main()
