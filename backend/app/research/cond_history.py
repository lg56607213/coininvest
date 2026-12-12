"""사용자조건의 과거 실측 (DEV_PLAN_v1 §3.4 방식): "과거에 이 조건이 성립한 뒤 horizon_h 시간 동안 실제로 어땠나".

모델 예측이 아니라 저장된 과거 기록의 집계다. 화면의 상승확률·하락확률은 이 집계(표본 수와 함께)만 쓴다.

- 매시 정각(1시간봉 마감 시각)에 그 시각까지 확정·공개된 자료만으로 조건을 다시 판정한다(as-of).
  봉은 마감 시각, 미결제약정·펀딩은 저장된 available_at 이 판정 시각 이하인 값만 쓴다. 결과(이후 등락)만 미래를 본다.
- 조건이 "새로 성립한" 시각만 센다(직전 시각에는 성립하지 않음). 같은 흐름을 여러 번 세지 않기 위해서다.
- 결측: 빠진 봉은 빈 칸으로 두고(0·보간 없음), 계산 창 안에 빈 칸이 있으면 그 시각은 판정에서 뺀다.
- 실시간 화면과 다른 점(결과에 notes 로 적는다): 5분 단위 항목은 과거 자료가 없어 뺀다. 실시간 순위 상위 N개가 아니라
  조건에 맞은 모든 종목을 센다. 펀딩비는 정산된 값(실시간은 예정값)이다.
- 거래 비용 미반영, 상장폐지 종목 없음(생존편향), 같은 시각 여러 종목이 함께 움직여 표본이 독립이 아니다.

실행: python -m app.research.cond_history u2
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

import numpy as np
import polars as pl

from app.common.config import AppConfig, UserCondition, load_config
from app.common.indicators import add_indicators, warmup_bars
from app.live import conditions as uc
from app.research import m5
from app.storage.asof import filter_asof
from app.storage.parquet_store import ParquetStore

log = logging.getLogger(__name__)
H = 3_600_000
NO_HISTORY = {"chg_5m": "5분 등락", "rvol_5m_recent": "5분 거래대금 배수", "liq_5m": "5분 청산"}   # 과거 자료가 없는 항목


def spec_hash(cfg: AppConfig, c: UserCondition) -> str:
    """조건 내용(이름·설명·표시 개수 제외)과 계산 기준이 같으면 같은 값."""
    body = c.model_dump(exclude={"name", "desc", "top"})
    t = cfg.research.ta
    if uc.is_m5(c):
        body["m5_horizon_min"] = cfg.user_conditions.m5_horizon_min
    else:
        body.pop("interval")                    # 1시간봉 조건은 주기 항목이 생기기 전과 같은 값을 유지한다
    extra = {"h": t.horizon_h, "big": t.big_move_pct, "ta": t.model_dump(), "flow": cfg.user_conditions.ta_flow_bars,
             "base": cfg.live.baseline.model_dump(), "v": 1}
    return hashlib.sha1(json.dumps([body, extra], sort_keys=True, default=str).encode()).hexdigest()[:16]


def unsupported(c: UserCondition) -> str | None:
    """과거 대조를 할 수 없는 조건이면 이유."""
    if c.kind != "custom" or uc.is_m5(c):       # 5분봉 기준 조건은 저장된 5분봉으로 모든 항목을 계산한다
        return None
    bad = [NO_HISTORY[r.field] for r in c.rules if r.field in NO_HISTORY]
    return f"5분 단위 항목({', '.join(dict.fromkeys(bad))})은 과거 자료가 없어 과거 실측을 계산할 수 없습니다" if bad else None


def _same_hour_median(to: np.ndarray, days: int, min_n: int) -> np.ndarray:
    """각 시각의 '직전 days일, 같은 시간대' 거래대금 중앙값. 표본이 min_n 미만이면 NaN."""
    n = len(to)
    stack = np.full((days, n), np.nan)
    for k in range(1, days + 1):
        if 24 * k < n:
            stack[k - 1, 24 * k:] = to[:n - 24 * k]
    cnt = np.sum(~np.isnan(stack), axis=0)
    with np.errstate(all="ignore"):
        med = np.nanmedian(stack, axis=0)
    med[cnt < min_n] = np.nan
    return med


def features(cfg: AppConfig, store: ParquetStore, symbol: str, c: UserCondition, as_of: int) -> pl.DataFrame | None:
    """한 종목의 매시 판정용 관측값. 행 = 1시간봉(빈 시각 포함한 고른 격자), 판정 시각 = 봉 마감(open_time + 1시간)."""
    t, b, u = cfg.research.ta, cfg.live.baseline, cfg.user_conditions
    k = store.read("kline", symbol)
    if k is None or k.height == 0:
        return None
    k = filter_asof(k, as_of).select("open_time", "open", "high", "low", "close", "turnover").unique("open_time").sort("open_time")
    if k.height < t.horizon_h + 48:
        return None
    grid = pl.DataFrame({"open_time": pl.int_range(k["open_time"][0], k["open_time"][-1] + H, H, eager=True)})
    d = grid.join(k, on="open_time", how="left").with_columns(at=pl.col("open_time") + H)
    oi = store.read("open_interest", symbol)
    if oi is not None and oi.height:
        oi = filter_asof(oi, as_of).select("available_at", oi="open_interest").unique("available_at").sort("available_at")
        d = d.join_asof(oi, left_on="at", right_on="available_at", strategy="backward", tolerance=H - 1)
    else:
        d = d.with_columns(oi=pl.lit(None, dtype=pl.Float64))
    fu = store.read("funding", symbol)
    if fu is not None and fu.height:
        fu = (filter_asof(fu, as_of).select("available_at", funding="funding_rate").unique("available_at").sort("available_at")
              .with_columns(dt=pl.from_epoch("available_at", time_unit="ms")))
        hi = fu.rolling(index_column="dt", period=f"{b.funding_days}d").agg(
            funding_high=pl.col("funding").quantile(b.funding_high_q, "linear"))
        fu = fu.with_columns(funding_high=hi["funding_high"]).drop("dt")
        d = d.join_asof(fu, left_on="at", right_on="available_at", strategy="backward", tolerance=24 * H)
    else:
        d = d.with_columns(funding=pl.lit(None, dtype=pl.Float64), funding_high=pl.lit(None, dtype=pl.Float64))
    cl, op, to = pl.col("close"), pl.col("open"), pl.col("turnover")
    d = d.with_columns(
        chg_1h=(cl / cl.shift(1) - 1) * 100,
        chg_24h=(cl / cl.shift(24) - 1) * 100,
        turnover_24h=to.rolling_sum(24),
        rvol_1h_recent=to / to.rolling_median(b.recent_hours).shift(1),
        oi_chg_1h=(pl.col("oi") / pl.col("oi").shift(1) - 1) * 100,
        funding_pct=pl.col("funding") * 100,
        fwd=(cl.shift(-t.horizon_h) / cl - 1) * 100,
    )
    used = {r.field for r in c.rules} if c.kind == "custom" else set()
    if "rvol_1h" in used:
        arr = d["turnover"].to_numpy().astype(float)
        base = _same_hour_median(arr, b.turnover_days, b.turnover_min_samples)
        d = d.with_columns(_b=pl.Series(base).fill_nan(None)).with_columns(
            rvol_1h=to / pl.coalesce("_b", to.rolling_median(b.turnover_days * 24, min_samples=24).shift(1))).drop("_b")
    if c.kind == "gradual":
        n, h = c.bars, c.bars // 2
        up = (cl > op).cast(pl.Int32)
        oi_up = (pl.col("oi") > pl.col("oi").shift(1)).cast(pl.Int32)
        d = d.with_columns(
            g_rise=(cl / op.shift(n - 1) - 1) * 100,
            g_max_bar=((cl / op - 1) * 100).rolling_max(n),
            g_up_bars=up.rolling_sum(n),
            g_higher_low=pl.col("low").rolling_min(n - h) > pl.col("low").rolling_min(h).shift(n - h),
            g_turnover=to.rolling_sum(n - h) / to.rolling_sum(h).shift(n - h),
            g_oi=(pl.col("oi") / pl.col("oi").shift(n) - 1) * 100,
            g_oi_hours=oi_up.rolling_sum(n),
        )
    if used & set(uc.TA_FIELDS):
        fb, fh = u.ta_flow_bars, u.ta_flow_bars // 2
        warm = warmup_bars(t)
        d = add_indicators(d, t).with_row_index("_i").with_columns(
            rsi=pl.col("rsi").fill_nan(None),
            bb_pctb=pl.when(pl.col("bb_up") > pl.col("bb_lo")).then((cl - pl.col("bb_lo")) / (pl.col("bb_up") - pl.col("bb_lo"))),
            bb_width_pct=pl.when(pl.col("bb_up") > pl.col("bb_lo")).then((pl.col("bb_up") - pl.col("bb_lo")) / pl.col("bb_mid") * 100),
            ma_fast_gap_pct=(cl / pl.col("ma_f") - 1) * 100,
            ma_slow_gap_pct=(cl / pl.col("ma_s") - 1) * 100,
            ma_long_gap_pct=(cl / pl.col("ma_l") - 1) * 100,
            ma_align=pl.when(pl.any_horizontal(pl.col("ma_f", "ma_s", "ma_l").is_null())).then(None)
            .when((cl > pl.col("ma_f")) & (pl.col("ma_f") > pl.col("ma_s")) & (pl.col("ma_s") > pl.col("ma_l"))).then(1)
            .when((cl < pl.col("ma_f")) & (pl.col("ma_f") < pl.col("ma_s")) & (pl.col("ma_s") < pl.col("ma_l"))).then(-1).otherwise(0),
            macd_hist_pct=pl.col("macd_hist") / cl * 100,
            high_gap_pct=(cl / pl.col("high").rolling_max(t.donchian_h).shift(1) - 1) * 100,
            flow_rise_pct=(cl / op.shift(fb - 1) - 1) * 100,
            flow_up_bars=(cl > op).cast(pl.Int32).rolling_sum(fb),
            flow_turnover_ratio=to.rolling_sum(fb - fh) / to.rolling_sum(fh).shift(fb - fh),
        )
        # 지수평균 지표가 시작값의 영향을 벗어나기 전 구간은 판정에서 뺀다
        d = d.with_columns([pl.when(pl.col("_i") >= warm).then(pl.col(x)).otherwise(None).alias(x) for x in uc.TA_FIELDS]).drop("_i")
    return d


def features_m5(cfg: AppConfig, store: ParquetStore, symbol: str, c: UserCondition, as_of: int) -> pl.DataFrame | None:
    """5분봉 기준 조건의 판정용 관측값. 행 = 5분봉(빈 시각 포함한 고른 격자), 판정 시각 = 봉 마감, fwd = m5_horizon_min 분 뒤 등락."""
    t, hb = cfg.research.ta, cfg.user_conditions.m5_horizon_min * 60_000 // m5.M5
    k = store.read("kline_5m", symbol)
    if k is None or k.height == 0:
        return None
    k = filter_asof(k, as_of)
    if k.height < m5.min_bars(t) + hb:
        return None
    d = m5.grid(k)
    fu = store.read("funding", symbol)
    if fu is not None and fu.height:
        fu = filter_asof(fu, as_of).select("available_at", funding="funding_rate").unique("available_at").sort("available_at")
        d = d.join_asof(fu, left_on="at", right_on="available_at", strategy="backward", tolerance=24 * H)
    else:
        d = d.with_columns(funding=pl.lit(None, dtype=pl.Float64))
    cl = pl.col("close")
    return m5.add_features(d, t).with_columns(funding_pct=pl.col("funding") * 100, fwd=(cl.shift(-hb) / cl - 1) * 100)


def match_expr(c: UserCondition) -> pl.Expr:
    """조건 성립 여부. 값이 없는 시각은 null(성립으로 치지 않는다)."""
    m = pl.col("turnover_24h") >= c.min_turnover_24h_usdt
    cool = pl.col("funding") < pl.col("funding_high")
    if c.kind == "surge":          # 5분 상승은 과거 자료가 없어 뺀다(notes 에 적는다)
        return m & (pl.col("chg_1h") > 0) & (pl.col("oi_chg_1h") > 0) & cool
    if c.kind == "gradual":
        return (m & cool & pl.col("chg_24h").is_between(c.chg_24h_min, c.chg_24h_max) & (pl.col("chg_1h") >= c.chg_1h_min)
                & (pl.col("rvol_1h_recent") < c.rvol_recent_max)
                & pl.col("g_rise").is_between(c.rise_min_pct, c.rise_max_pct) & (pl.col("g_max_bar") < c.max_bar_pct)
                & (pl.col("g_up_bars") >= c.min_up_bars) & pl.col("g_higher_low") & (pl.col("g_turnover") > 1)
                & (pl.col("g_oi") > 0) & (pl.col("g_oi_hours") >= c.min_oi_up_hours))
    for r in c.rules:
        m = m & ((pl.col(r.field) >= r.value) if r.op == ">=" else (pl.col(r.field) <= r.value))
    return m


def symbol_events(d: pl.DataFrame, c: UserCondition) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(조건이 새로 성립한 시각의 결과, 조건 없는 전체 시각의 결과). 결과를 알 수 없는 시각은 뺀다."""
    d = d.with_columns(_m=match_expr(c).fill_null(False))
    d = d.with_columns(_on=pl.col("_m") & ~pl.col("_m").shift(1).fill_null(False))
    ok = d.filter(pl.col("fwd").is_not_null() & pl.col("fwd").is_finite())
    return (ok.filter(pl.col("_on")).select("open_time", "fwd"),
            ok.filter(pl.col("turnover_24h") >= c.min_turnover_24h_usdt).select("open_time", "fwd"))


def _stat(f: np.ndarray, big: float) -> dict:
    n = int(f.size)
    if n == 0:
        return {"n": 0, "up": 0, "down": 0, "up_pct": None, "down_pct": None, "mean_pct": None, "median_pct": None,
                "big_up_pct": None, "big_down_pct": None}
    up, dn = int((f > 0).sum()), int((f < 0).sum())
    return {"n": n, "up": up, "down": dn, "up_pct": round(100 * up / n, 1), "down_pct": round(100 * dn / n, 1),
            "mean_pct": round(float(f.mean()), 2), "median_pct": round(float(np.median(f)), 2),
            "big_up_pct": round(100 * float((f >= big).mean()), 1), "big_down_pct": round(100 * float((f <= -big).mean()), 1)}


def compute(cfg: AppConfig, c: UserCondition, store: ParquetStore | None = None, as_of: int | None = None,
            symbols: list[str] | None = None) -> dict:
    t = cfg.research.ta
    five = uc.is_m5(c)
    hmin = cfg.user_conditions.m5_horizon_min if five else t.horizon_h * 60
    out: dict = {"id": c.id, "hash": spec_hash(cfg, c), "generated_at_ms": int(time.time() * 1000), "horizon_h": hmin / 60,
                 "horizon_text": f"{hmin // 60}시간" if hmin % 60 == 0 else f"{hmin}분", "interval": c.interval,
                 "big_move_pct": t.big_move_pct, "prior_n": t.prob_prior_n, "min_n": t.prob_min_n, "supported": True, "notes": []}
    why = unsupported(c)
    if why:
        return out | {"supported": False, "reason": why}
    store = store or ParquetStore(cfg)
    as_of = as_of or out["generated_at_ms"]
    t0 = time.time()
    ev_f: list[np.ndarray] = []
    ev_t: list[np.ndarray] = []
    by_symbol: dict[str, dict] = {}
    base_n = base_up = base_dn = used = 0
    lo = hi = None
    for s in symbols or store.symbols("kline_5m" if five else "kline"):
        d = (features_m5 if five else features)(cfg, store, s, c, as_of)
        if d is None:
            continue
        ev, base = symbol_events(d, c)
        used += 1
        bf = base["fwd"].to_numpy()
        base_n, base_up, base_dn = base_n + bf.size, base_up + int((bf > 0).sum()), base_dn + int((bf < 0).sum())
        if base.height:
            a, z = int(base["open_time"][0]), int(base["open_time"][-1])
            lo, hi = (a if lo is None else min(lo, a)), (z if hi is None else max(hi, z))
        if ev.height:
            f = ev["fwd"].to_numpy()
            ev_f.append(f)
            ev_t.append(ev["open_time"].to_numpy())
            by_symbol[s] = {"n": int(f.size), "up": int((f > 0).sum()), "down": int((f < 0).sum())}
    f = np.concatenate(ev_f) if ev_f else np.array([])
    ts = np.concatenate(ev_t) if ev_t else np.array([])
    # 5분봉은 저장 기간이 짧아 1시간봉용 기준일(split_ms)보다 뒤에 몰린다 → 저장 기간의 가운데로 나눈다
    split = (lo + hi) // 2 if five and lo is not None else t.split_ms
    first, second = f[ts < split], f[ts >= split]
    notes = ["5분봉이 마감될 때마다 그때까지 공개된 자료만으로 조건을 다시 판정했습니다. 저장된 5분봉 기간만큼만 셉니다." if five else
             "매시 정각(1시간봉 마감)에 그때까지 공개된 자료만으로 조건을 다시 판정했습니다.",
             "조건이 새로 성립한 시각만 셉니다. 실시간 화면의 순위 상위만이 아니라 조건에 맞은 모든 종목을 셉니다.",
             "거래 비용 미반영 · 지금 상장된 종목만 포함(생존편향) · 같은 시각 여러 종목이 함께 움직여 표본이 서로 독립이 아닙니다."]
    if c.kind == "surge":
        notes.insert(0, "5분 상승 항목은 과거 자료가 없어 빼고 계산했습니다. 실제 조건보다 느슨한 근사입니다.")
    if c.kind != "custom" or any(r.field == "funding_pct" for r in c.rules):
        notes.append("펀딩비는 정산된 값을 썼습니다(실시간 화면은 다음 정산 예정값).")
    if five:
        notes.append("결과를 보는 시간이 짧아 평균 등락이 작습니다. 수수료·미끄러짐을 빼면 남는 폭이 더 줄어듭니다.")
    return out | {"all": _stat(f, t.big_move_pct) | {"n_symbols": len(by_symbol),
                                                    "first": {"n": int(first.size), "up_pct": _stat(first, t.big_move_pct)["up_pct"]},
                                                    "second": {"n": int(second.size), "up_pct": _stat(second, t.big_move_pct)["up_pct"]}},
                  "baseline": {"n": base_n, "up_pct": round(100 * base_up / base_n, 1) if base_n else None,
                               "down_pct": round(100 * base_dn / base_n, 1) if base_n else None},
                  "by_symbol": by_symbol, "symbols": used, "span_ms": [lo, hi], "split_ms": split,
                  "elapsed_sec": round(time.time() - t0, 1), "notes": notes}


def symbol_prob(hist: dict | None, symbol: str) -> dict | None:
    """§3.4: 종목 표본이 적으면 전체 쪽으로 당긴 상승·하락 비율. 전체 표본이 없으면 None."""
    a = (hist or {}).get("all")
    if not a or not a["n"]:
        return None
    s = hist["by_symbol"].get(symbol) or {"n": 0, "up": 0, "down": 0}
    m = hist["prior_n"]
    return {"up_pct": round(100 * (s["up"] + m * a["up"] / a["n"]) / (s["n"] + m), 1),
            "down_pct": round(100 * (s["down"] + m * a["down"] / a["n"]) / (s["n"] + m), 1),
            "n_sym": s["n"], "up_sym": s["up"], "down_sym": s["down"], "n_all": a["n"], "thin": s["n"] < hist["min_n"]}


class HistoryService:
    """조건별 과거 실측을 파일에 두고, 없거나 낡았으면 스레드에서 다시 계산한다(한 번에 하나)."""

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self.dir: Path = cfg.resolve(cfg.storage.data_dir) / cfg.user_conditions.history_dir
        self._lock = threading.Lock()
        self._busy: dict[str, str] = {}             # 계산 중인 조건 id → hash
        self._errors: dict[str, tuple[str, str]] = {}   # id → (hash, 오류)
        self._gate = threading.Semaphore(1)

    def _path(self, cid: str) -> Path:
        return self.dir / f"{cid}.json"

    def load(self, c: UserCondition) -> dict | None:
        """저장된 결과(조건 내용이 같을 때만)."""
        try:
            d = json.loads(self._path(c.id).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return d if d.get("hash") == spec_hash(self.cfg, c) else None

    def get(self, c: UserCondition, start: bool = True) -> dict:
        """{"status": ready|computing|unsupported|error, "data": …}. 없거나 낡았으면 계산을 시작한다(낡은 결과는 그동안 보여 준다)."""
        why = unsupported(c)
        if why:
            return {"status": "unsupported", "reason": why, "data": None}
        d, h = self.load(c), spec_hash(self.cfg, c)
        fresh = bool(d) and time.time() * 1000 - d["generated_at_ms"] < self.cfg.user_conditions.history_ttl_hours * H
        with self._lock:
            busy = self._busy.get(c.id) == h
            err = self._errors.get(c.id)
            if not fresh and not busy and start and not (err and err[0] == h):
                self._busy[c.id] = h
                threading.Thread(target=self._run, args=(c, h), name=f"cond-history-{c.id}", daemon=True).start()
                busy = True
        if err and err[0] == h and not d:
            return {"status": "error", "reason": err[1], "data": None}
        return {"status": "ready" if d else "computing", "refreshing": busy and bool(d), "data": d}

    def _run(self, c: UserCondition, h: str) -> None:
        with self._gate:
            try:
                d = compute(self.cfg, c)
                self.dir.mkdir(parents=True, exist_ok=True)
                tmp = self._path(c.id).with_suffix(".tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self._path(c.id))
                with self._lock:
                    self._errors.pop(c.id, None)
                log.info("cond history %s: n=%s symbols=%s %.1fs", c.id, d["all"]["n"], d["symbols"], d["elapsed_sec"])
            except Exception as e:                 # 숨기지 않고 화면에 사유를 보여 준다
                log.exception("cond history %s failed", c.id)
                with self._lock:
                    self._errors[c.id] = (h, f"과거 실측 계산 실패({type(e).__name__}: {e})")
            finally:
                with self._lock:
                    self._busy.pop(c.id, None)


def main() -> None:
    ap = argparse.ArgumentParser(description="사용자조건의 과거 실측(조건 성립 뒤 실제 등락) 계산")
    ap.add_argument("id")
    ap.add_argument("--config", default=None)
    a = ap.parse_args()
    cfg = load_config(a.config) if a.config else load_config()
    store = uc.ConditionStore(cfg)
    try:
        c = store.get(a.id)
    finally:
        store.close()
    d = compute(cfg, c)
    d.pop("by_symbol", None)
    print(json.dumps(d, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
