"""사용자조건: 사용자가 이름 붙여 저장한 종목 찾기 기준을 실행·기록·사후 대조한다.

- run: 실시간 에이전트 스냅샷(+ 점진형은 Bybit 공개 1시간봉·OI 이력)으로 지금 조건에 맞는 종목을 관측값 순위로 보여 준다.
- 뽑힌 종목(scan)과 사용자가 실제 진입한 종목(entry)은 events.sqlite 의 picks 표에 남긴다.
- review: 기록된 종목이 그 뒤 N시간 실제로 어떻게 움직였는지(과거 실측)만 보여 준다.

순위·결과는 관측값과 실측 빈도이며 확률·예측이 아니다. 매매 지시 문구를 쓰지 않는다.
실행: python -m app.live.conditions list | run u1 | entry u2 CAPUSDT 0.107 | review
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
from pathlib import Path
from typing import Callable, Iterable

from app.common.config import AppConfig, UserCondition, load_config
from app.common.timeutil import now_ms

H1 = 3_600_000

# ---------------------------------------------------------------- 조건 판정 (순수 함수)


def _has(x: dict, keys: Iterable[str]) -> bool:
    return all(x.get(k) is not None for k in keys)


def _usable(x: dict, c: UserCondition) -> bool:
    return (not x.get("stale") and bool(x.get("eligible"))
            and x.get("turnover_24h") is not None and x["turnover_24h"] >= c.min_turnover_24h_usdt)


SURGE_KEYS = ("chg_5m", "chg_1h", "rvol_1h_recent", "rvol_5m_recent", "oi_chg_1h", "funding", "funding_high")


def surge_scan(rows: list[dict], c: UserCondition) -> list[dict]:
    """급등 매수세: 5분·1시간 동시 상승 + OI 1시간 증가 + 펀딩 과열선 미만. 순위 = 상승폭·거래대금 배수·OI 증가의 로그 합."""
    out = []
    for x in rows:
        if not _usable(x, c) or not _has(x, SURGE_KEYS):
            continue
        if not (x["chg_5m"] > 0 and x["chg_1h"] > 0 and x["oi_chg_1h"] > 0) or x["funding"] >= x["funding_high"]:
            continue
        rank_key = (math.log1p(x["chg_1h"]) + math.log1p(x["chg_5m"]) + math.log1p(x["oi_chg_1h"])
                    + math.log(max(x["rvol_1h_recent"], 0.01)) + math.log(max(x["rvol_5m_recent"], 0.01)))
        out.append({"symbol": x["symbol"], "price": x["price"], "rank_key": round(rank_key, 3), "metrics": {
            k: x.get(k) for k in ("chg_5m", "chg_1h", "chg_24h", "rvol_1h_recent", "rvol_5m_recent",
                                  "oi_chg_1h", "funding", "funding_high", "turnover_24h", "liq_5m")}})
    out.sort(key=lambda r: -r["rank_key"])
    return out


def gradual_prefilter(rows: list[dict], c: UserCondition) -> list[dict]:
    keys = ("chg_24h", "chg_1h", "rvol_1h_recent", "funding", "funding_high")
    return [x for x in rows if _usable(x, c) and _has(x, keys)
            and c.chg_24h_min <= x["chg_24h"] <= c.chg_24h_max and x["chg_1h"] >= c.chg_1h_min
            and x["rvol_1h_recent"] < c.rvol_recent_max and x["funding"] < x["funding_high"]]


def gradual_metrics(bars: list[dict], ois: list[float], c: UserCondition) -> dict | None:
    """확정 1시간봉(오래된→최신, open/low/close/turnover)과 OI 표본(bars+1개)으로 점진 매수세 판정.
    표본이 모자라면 None(판단 불가). 조건 통과 여부는 'ok'."""
    n = c.bars
    if len(bars) < n or len(ois) < n + 1 or ois[-n - 1] <= 0:
        return None
    b = bars[-n:]
    o = [r["open"] for r in b]; lo = [r["low"] for r in b]; cl = [r["close"] for r in b]; to = [r["turnover"] for r in b]
    oi = ois[-n - 1:]
    h = n // 2
    m = {
        "rise_pct": round((cl[-1] / o[0] - 1) * 100, 2),
        "max_bar_pct": round(max((cl[i] / o[i] - 1) * 100 for i in range(n)), 2),
        "up_bars": sum(cl[i] > o[i] for i in range(n)),
        "higher_low": min(lo[h:]) > min(lo[:h]),
        "turnover_ratio": round(sum(to[h:]) / sum(to[:h]), 2) if sum(to[:h]) > 0 else None,
        "oi_pct": round((oi[-1] / oi[0] - 1) * 100, 2),
        "oi_up_hours": sum(oi[i] > oi[i - 1] for i in range(1, len(oi))),
    }
    m["ok"] = (c.rise_min_pct <= m["rise_pct"] <= c.rise_max_pct and m["max_bar_pct"] < c.max_bar_pct
               and m["up_bars"] >= c.min_up_bars and m["higher_low"]
               and m["turnover_ratio"] is not None and m["turnover_ratio"] > 1
               and m["oi_pct"] > 0 and m["oi_up_hours"] >= c.min_oi_up_hours)
    return m


Fetch = Callable[[str], "tuple[list[dict], list[float]] | None"]


def gradual_scan(rows: list[dict], c: UserCondition, fetch: Fetch) -> list[dict]:
    """점진 매수세. 순위 = 양봉 수 + OI 증가 시간 수, 같으면 상승폭/최대봉(고르게 오른 정도)."""
    out = []
    for x in gradual_prefilter(rows, c):
        got = fetch(x["symbol"])
        if not got:
            continue
        m = gradual_metrics(got[0], got[1], c)
        if not m or not m["ok"]:
            continue
        evenness = m["rise_pct"] / max(m["max_bar_pct"], 0.5)
        out.append({"symbol": x["symbol"], "price": x["price"],
                    "rank_key": round(m["up_bars"] + m["oi_up_hours"] + evenness / 100, 3),
                    "metrics": m | {k: x.get(k) for k in ("chg_1h", "chg_24h", "rvol_1h_recent",
                                                          "funding", "funding_high", "turnover_24h")}})
    out.sort(key=lambda r: -r["rank_key"])
    return out


# ---------------------------------------------------------------- 직접 조합 조건 (kind=custom)

# 항목 키 → (이름, 단위, 값 하한, 값 상한). 실시간 행(app.live.signals.Metrics)의 관측값만 쓴다.
FIELDS: dict[str, tuple[str, str, float, float]] = {
    "chg_5m": ("5분 등락", "%", -100, 1000),
    "chg_1h": ("1시간 등락", "%", -100, 1000),
    "chg_24h": ("24시간 등락", "%", -100, 10000),
    "rvol_1h": ("1시간 거래대금 ÷ 평소(14일)", "배", 0, 10000),
    "rvol_1h_recent": ("1시간 거래대금 ÷ 최근 24시간", "배", 0, 10000),
    "rvol_5m_recent": ("5분 거래대금 ÷ 최근 24시간", "배", 0, 10000),
    "oi_chg_1h": ("미결제약정 1시간 변화", "%", -100, 1000),
    "funding_pct": ("펀딩비", "%", -5, 5),
    "turnover_24h": ("24시간 거래대금", "USDT", 0, 1e13),
    "liq_5m": ("5분 청산", "USDT", 0, 1e12),
}
# 지표 항목: 확정 1시간봉으로 계산한다(진행 중 봉은 쓰지 않는다). 지표 정의·기준값은 app.common.indicators / research.ta
TA_FIELDS: dict[str, tuple[str, str, float, float]] = {
    "rsi": ("RSI (1시간)", "", 0, 100),
    "bb_pctb": ("볼린저 위치 %b (0=하단 · 1=상단)", "", -5, 5),
    "bb_width_pct": ("볼린저 밴드 폭", "%", 0, 1000),
    "ma_fast_gap_pct": ("종가가 단기 이평보다", "%", -100, 1000),
    "ma_slow_gap_pct": ("종가가 중기 이평보다", "%", -100, 1000),
    "ma_long_gap_pct": ("종가가 장기 이평보다", "%", -100, 1000),
    "ma_align": ("이평 배열 (정배열 1 · 역배열 -1 · 그 외 0)", "", -1, 1),
    "macd_hist_pct": ("MACD 막대 (종가 대비)", "%", -100, 100),
    "high_gap_pct": ("최근 최고가 대비 종가 (0 이상 = 돌파)", "%", -100, 1000),
    "flow_rise_pct": ("최근 흐름 구간 등락", "%", -100, 1000),
    "flow_up_bars": ("최근 흐름 구간 양봉 수", "개", 0, 72),
    "flow_turnover_ratio": ("거래대금 추세 (뒤 절반 ÷ 앞 절반)", "배", 0, 10000),
}
FIELDS |= TA_FIELDS
Ta = Callable[[str], "dict | None"]


def ta_values(bars, t, flow_bars: int) -> dict:
    """확정 1시간봉(polars: open_time·open·high·low·close·turnover)에서 지표 항목 값. 표본이 모자란 항목은 None."""
    from app.common.indicators import add_indicators
    out: dict = {k: None for k in TA_FIELDS}
    d = add_indicators(bars.sort("open_time"), t)
    n = d.height
    if n == 0:
        return out
    last = d.row(n - 1, named=True)

    def v(key: str) -> float | None:
        x = last.get(key)
        return x if x is not None and math.isfinite(x) else None

    cl = v("close")
    if cl is None or cl <= 0:
        return out
    if n >= t.rsi_len * 4 and v("rsi") is not None:
        out["rsi"] = round(v("rsi"), 2)
    up, lo, mid = v("bb_up"), v("bb_lo"), v("bb_mid")
    if None not in (up, lo, mid) and up > lo and mid > 0:
        out["bb_pctb"] = round((cl - lo) / (up - lo), 3)
        out["bb_width_pct"] = round((up - lo) / mid * 100, 2)
    mas = [v("ma_f"), v("ma_s"), v("ma_l")]
    for key, m in zip(("ma_fast_gap_pct", "ma_slow_gap_pct", "ma_long_gap_pct"), mas):
        if m:
            out[key] = round((cl / m - 1) * 100, 2)
    if None not in mas:
        out["ma_align"] = 1 if cl > mas[0] > mas[1] > mas[2] else -1 if cl < mas[0] < mas[1] < mas[2] else 0
    if n >= t.macd_slow * 4 and v("macd_hist") is not None:
        out["macd_hist_pct"] = round(v("macd_hist") / cl * 100, 4)
    if n > t.donchian_h:
        prev_high = d["high"][n - 1 - t.donchian_h:n - 1].max()
        if prev_high:
            out["high_gap_pct"] = round((cl / prev_high - 1) * 100, 2)
    if n >= flow_bars:
        f = d.tail(flow_bars)
        o, c, to = f["open"].to_list(), f["close"].to_list(), f["turnover"].to_list()
        h = flow_bars // 2
        if o[0] > 0:
            out["flow_rise_pct"] = round((c[-1] / o[0] - 1) * 100, 2)
        out["flow_up_bars"] = sum(c[i] > o[i] for i in range(flow_bars))
        if sum(to[:h]) > 0:
            out["flow_turnover_ratio"] = round(sum(to[h:]) / sum(to[:h]), 2)
    return out


def needs_ta(c: UserCondition) -> bool:
    return c.kind == "custom" and any(k in TA_FIELDS for k in [r.field for r in c.rules] + [c.rank_by])


# 점진 매수세 방식에서 고칠 수 있는 값: 키 → (이름, 하한, 상한)
GRADUAL_PARAMS: dict[str, tuple[str, float, float]] = {
    "bars": ("보는 시간(확정 1시간봉 수)", 4, 72),
    "rise_min_pct": ("그 시간 상승폭 최소 %", 0, 500),
    "rise_max_pct": ("그 시간 상승폭 최대 %", 0, 1000),
    "max_bar_pct": ("한 봉 최대 상승 % (이 이상이면 제외)", 0.1, 500),
    "min_up_bars": ("양봉 최소 개수", 0, 72),
    "min_oi_up_hours": ("미결제약정이 늘어난 시간 최소", 0, 72),
    "chg_24h_min": ("24시간 등락 최소 %", -100, 10000),
    "chg_24h_max": ("24시간 등락 최대 %", -100, 10000),
    "chg_1h_min": ("1시간 등락 최소 %", -100, 1000),
    "rvol_recent_max": ("1시간 거래대금 ÷ 최근 24시간 최대 배", 0, 10000),
}
METRIC_LABELS = {k: v[0] for k, v in FIELDS.items()} | {
    "funding": "펀딩비(비율)", "funding_high": "펀딩 과열선(비율)", "rise_pct": "기간 상승폭 %", "max_bar_pct": "한 봉 최대 상승 %",
    "up_bars": "양봉 수", "higher_low": "저점 높아짐", "turnover_ratio": "뒤 절반 ÷ 앞 절반 거래대금",
    "oi_pct": "기간 미결제약정 변화 %", "oi_up_hours": "미결제약정 늘어난 시간", "ok": "조건 충족"}


def field_value(x: dict, key: str, ta: dict | None = None) -> float | None:
    if key in TA_FIELDS:
        return (ta or {}).get(key)
    if key == "funding_pct":
        return None if x.get("funding") is None else x["funding"] * 100
    return x.get(key)


def _num(v: float) -> str:
    """화면용 숫자: 큰 값은 천 단위 쉼표, 작은 값은 유효숫자 4자리."""
    return f"{v:,.0f}" if abs(v) >= 100_000 else format(v, ".4g")


def _cmp(v: float, op: str, value: float) -> bool:
    return v >= value if op == ">=" else v <= value


def validate(c: UserCondition) -> UserCondition:
    """모르는 항목·범위 밖 값·빈 조건을 거절한다(ValueError). 화면에서 온 조건은 반드시 이 함수를 거친다."""
    if c.kind == "custom":
        if not c.rules:
            raise ValueError("조건 항목을 하나 이상 넣으세요")
        for r in c.rules:
            if r.field not in FIELDS:
                raise ValueError(f"모르는 항목: {r.field}")
            name, _, lo, hi = FIELDS[r.field]
            if not (math.isfinite(r.value) and lo <= r.value <= hi):
                raise ValueError(f"{name} 값은 {lo:g} ~ {hi:g} 사이여야 합니다")
        if c.rank_by is not None and c.rank_by not in FIELDS:
            raise ValueError(f"모르는 순위 기준: {c.rank_by}")
    elif c.kind == "gradual":
        for k, (name, lo, hi) in GRADUAL_PARAMS.items():
            v = getattr(c, k)
            if v is None or not math.isfinite(v) or not lo <= v <= hi:
                raise ValueError(f"{name} 값은 {lo:g} ~ {hi:g} 사이여야 합니다")
        if c.rise_min_pct > c.rise_max_pct or c.chg_24h_min > c.chg_24h_max:
            raise ValueError("최소값이 최대값보다 큽니다")
        if c.min_up_bars > c.bars or c.min_oi_up_hours > c.bars:
            raise ValueError("양봉 수·미결제약정 증가 시간은 보는 시간보다 클 수 없습니다")
    return c


def rule_label(r) -> str:
    return f"{FIELDS[r.field][0]} {'≥' if r.op == '>=' else '≤'} {r.value:g}{FIELDS[r.field][1]}"


def describe(c: UserCondition) -> str:
    """조건을 한 줄로 풀어 쓴다(이름 옆 설명이 비었을 때 쓴다)."""
    if c.kind == "custom":
        return " · ".join(rule_label(r) for r in c.rules)
    if c.kind == "gradual":
        return (f"점진 매수세 — {c.bars}시간 동안 {c.rise_min_pct:g}~{c.rise_max_pct:g}% 상승, 양봉 {c.min_up_bars}개 이상, "
                f"미결제약정 {c.min_oi_up_hours}시간 이상 증가, 한 봉 {c.max_bar_pct:g}% 미만")
    return "급등 매수세 — 5분·1시간 동시 상승 + 미결제약정 증가 + 펀딩 과열선 미만"


def custom_scan(rows: list[dict], c: UserCondition, ta: Ta | None = None, ta_max: int = 200) -> list[dict]:
    """직접 조합: 모든 항목을 동시에 만족하는 종목. 값이 없는 종목은 판단 불가로 빼고, 순위 = rank_by 관측값.

    지표 항목(TA_FIELDS)이 있으면 실시간 항목을 통과한 종목 중 24시간 거래대금 상위 ta_max 개만 지표를 계산한다."""
    rank = c.rank_by or c.rules[0].field
    live = [r for r in c.rules if r.field not in TA_FIELDS]
    tech = [r for r in c.rules if r.field in TA_FIELDS]
    keys = list(dict.fromkeys([r.field for r in c.rules] + [rank]))
    use_ta = any(k in TA_FIELDS for k in keys)
    cands = []
    for x in rows:
        if not _usable(x, c):
            continue
        vals = {r.field: field_value(x, r.field) for r in live}
        if any(v is None for v in vals.values()) or not all(_cmp(vals[r.field], r.op, r.value) for r in live):
            continue
        cands.append(x)
    if use_ta:
        if ta is None:
            return []
        cands = sorted(cands, key=lambda x: -x["turnover_24h"])[:ta_max]
    out = []
    for x in cands:
        tv = ta(x["symbol"]) if use_ta else None
        if use_ta and tv is None:
            continue
        vals = {k: field_value(x, k, tv) for k in keys}
        if any(v is None for v in vals.values()) or not all(_cmp(vals[r.field], r.op, r.value) for r in tech):
            continue
        out.append({"symbol": x["symbol"], "price": x["price"], "rank_key": round(vals[rank], 4),
                    "metrics": {k: round(v, 4) for k, v in vals.items()} | {"turnover_24h": x.get("turnover_24h")}})
    out.sort(key=lambda r: -r["rank_key"] if c.rank_desc else r["rank_key"])
    return out


# ---------------------------------------------------------------- 추적 종목 대조: 지금도 그 조건에 맞는가


def check(c: UserCondition, row: dict | None, fetch: Fetch | None = None, ta: Ta | None = None) -> dict:
    """한 종목이 조건의 각 항목(=그 종목을 고른 근거)을 지금 만족하는지.
    ok: 전부 만족 True / 하나라도 벗어나면 False / 판단 불가 None. 항목 이름(label)은 조건 안에서 겹치지 않는다."""
    out: dict = {"id": c.id, "name": c.name, "ok": None, "items": [], "note": None}
    if not row or row.get("stale"):
        out["note"] = "데이터 지연 — 조건 대조 불가"
        return out
    items: list[dict] = out["items"]

    def it(label: str, ok: bool | None, detail: str) -> None:
        items.append({"label": label, "ok": ok, "detail": detail})

    tv = ta(row["symbol"]) if ta and needs_ta(c) else None

    def num(key: str) -> float | None:
        return field_value(row, key, tv)

    def rule(key: str, op: str, value: float, label: str | None = None) -> None:
        v, (name, unit, _, _) = num(key), FIELDS[key]
        sym = "≥" if op == ">=" else "≤"
        u = f" {unit}" if len(unit) > 1 else unit
        it(label or name, None if v is None else _cmp(v, op, value),
           f"{'-' if v is None else _num(v)}{u} (기준 {sym} {_num(value)}{u})")

    rule("turnover_24h", ">=", c.min_turnover_24h_usdt, "24시간 거래대금 하한")
    f, fh = row.get("funding"), row.get("funding_high")
    if c.kind in ("surge", "gradual"):
        it("펀딩비가 과열선 아래", None if f is None or fh is None else f < fh,
           "-" if f is None or fh is None else f"{f * 100:.4f}% (과열선 {fh * 100:.4f}%)")
    if c.kind == "surge":
        for key, name in (("chg_5m", "5분 상승"), ("chg_1h", "1시간 상승"), ("oi_chg_1h", "미결제약정 1시간 증가")):
            v = num(key)
            it(name, None if v is None else v > 0, "-" if v is None else f"{v:+.2f}%")
    elif c.kind == "custom":
        for r in c.rules:
            rule(r.field, r.op, r.value, rule_label(r))
    else:
        rule("chg_24h", ">=", c.chg_24h_min, "24시간 등락 하한")
        rule("chg_24h", "<=", c.chg_24h_max, "24시간 등락 상한")
        rule("chg_1h", ">=", c.chg_1h_min)
        rule("rvol_1h_recent", "<=", c.rvol_recent_max, "거래대금 폭발 아님")
        got = fetch(row["symbol"]) if fetch else None
        m = gradual_metrics(got[0], got[1], c) if got else None
        if m is None:
            it(f"최근 {c.bars}시간 흐름", None, "1시간봉·미결제약정 이력을 받지 못해 판단 불가")
        else:
            it(f"{c.bars}시간 상승폭", c.rise_min_pct <= m["rise_pct"] <= c.rise_max_pct,
               f"{m['rise_pct']:+.2f}% (기준 {c.rise_min_pct:g}~{c.rise_max_pct:g}%)")
            it("한 방 급등 없음", m["max_bar_pct"] < c.max_bar_pct, f"한 봉 최대 {m['max_bar_pct']:+.2f}% (기준 {c.max_bar_pct:g}% 미만)")
            it("양봉 수", m["up_bars"] >= c.min_up_bars, f"{m['up_bars']}개 / {c.bars}개 (기준 {c.min_up_bars}개 이상)")
            it("저점이 높아짐", bool(m["higher_low"]), "뒤 절반 저점이 앞 절반 저점보다 " + ("높음" if m["higher_low"] else "낮음"))
            tr = m["turnover_ratio"]
            it("거래대금이 늘어남", None if tr is None else tr > 1, "-" if tr is None else f"뒤 절반이 앞 절반의 {tr:g}배 (기준 1배 초과)")
            it("미결제약정 증가", m["oi_pct"] > 0, f"{c.bars}시간 {m['oi_pct']:+.2f}%")
            it("미결제약정이 늘어난 시간", m["oi_up_hours"] >= c.min_oi_up_hours,
               f"{m['oi_up_hours']}시간 (기준 {c.min_oi_up_hours}시간 이상)")
    oks = [i["ok"] for i in items]
    out["ok"] = False if False in oks else None if None in oks else True
    if out["ok"] is None:
        out["note"] = "일부 항목의 데이터가 없어 판단 불가"
    return out


# ---------------------------------------------------------------- 조건 저장소


class ConditionStore:
    """조건 목록. events.sqlite 의 conditions 표에 두고, 설정 파일의 조건(u1·u2)은 처음 한 번 복사해 넣는다.
    숨긴 조건은 목록에서만 빠지고 기록은 남는다(삭제하지 않는다)."""

    def __init__(self, cfg: AppConfig, path: Path | None = None):
        path = path or cfg.resolve(cfg.live.events_db)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS conditions (
            id TEXT PRIMARY KEY, spec TEXT NOT NULL, created_ms INTEGER NOT NULL,
            updated_ms INTEGER NOT NULL, hidden_ms INTEGER)""")
        have = {r[0] for r in self.db.execute("SELECT id FROM conditions")}
        for c in cfg.user_conditions.items:
            if c.id not in have:
                self._put(c, now_ms(), insert=True)
        self.db.commit()

    def _put(self, c: UserCondition, ts: int, insert: bool) -> None:
        spec = c.model_dump_json()
        if insert:
            self.db.execute("INSERT INTO conditions (id, spec, created_ms, updated_ms) VALUES (?,?,?,?)", (c.id, spec, ts, ts))
        else:
            self.db.execute("UPDATE conditions SET spec = ?, updated_ms = ? WHERE id = ?", (spec, ts, c.id))
        self.db.commit()

    def items(self, include_hidden: bool = False) -> list[UserCondition]:
        q = "SELECT spec FROM conditions" + ("" if include_hidden else " WHERE hidden_ms IS NULL") + " ORDER BY created_ms, id"
        return [UserCondition.model_validate_json(r[0]) for r in self.db.execute(q)]

    def get(self, cid: str, include_hidden: bool = True) -> UserCondition:
        """숨긴 조건도 찾는다(그 조건으로 찾아 추적 중인 종목의 대조에 필요)."""
        for c in self.items(include_hidden):
            if c.id == cid:
                return c
        raise KeyError(cid)

    def next_id(self) -> tuple[str, str]:
        nums = [int(r[0][1:]) for r in self.db.execute("SELECT id FROM conditions") if r[0][:1] == "u" and r[0][1:].isdigit()]
        n = max(nums, default=0) + 1
        return f"u{n}", f"사용자조건{n}"

    def add(self, spec: dict) -> UserCondition:
        cid, name = self.next_id()
        c = validate(UserCondition.model_validate(spec | {"id": cid, "name": (spec.get("name") or "").strip() or name}))
        if not c.desc.strip():
            c = c.model_copy(update={"desc": describe(c)})
        self._put(c, now_ms(), insert=True)
        return c

    def update(self, cid: str, spec: dict) -> UserCondition:
        old = self.get(cid, include_hidden=False)
        c = validate(UserCondition.model_validate(old.model_dump() | spec | {"id": cid, "kind": old.kind}))
        self._put(c, now_ms(), insert=False)
        return c

    def hide(self, cid: str) -> None:
        self.get(cid, include_hidden=False)
        self.db.execute("UPDATE conditions SET hidden_ms = ? WHERE id = ?", (now_ms(), cid))
        self.db.commit()

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------- 기록


class PickLog:
    """picks 표: 조건이 뽑은 종목(scan)과 사용자의 실제 진입(entry)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, cond TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('scan', 'entry')), symbol TEXT NOT NULL,
            price REAL NOT NULL, rank INTEGER, metrics TEXT)""")
        self.db.commit()

    def add(self, ts: int, cond: str, kind: str, symbol: str, price: float,
            rank: int | None = None, metrics: dict | None = None) -> None:
        self.db.execute("INSERT INTO picks (ts, cond, kind, symbol, price, rank, metrics) VALUES (?,?,?,?,?,?,?)",
                        (ts, cond, kind, symbol, price, rank, json.dumps(metrics, ensure_ascii=False) if metrics else None))
        self.db.commit()

    def all(self) -> list[dict]:
        cur = self.db.execute("SELECT id, ts, cond, kind, symbol, price, rank FROM picks ORDER BY ts")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------- 사후 대조 (과거 실측)


def outcome(price: float, ts: int, bars: list[dict], horizons_h: list[int], now: int) -> dict:
    """기록 시점 가격 대비 h시간 뒤 확정 종가 등락과 그 사이 최고·최저. 아직 시간이 안 됐으면 None."""
    res: dict = {}
    for h in horizons_h:
        end = ts + h * H1
        done = [r for r in bars if r["close_time"] <= end and r["open_time"] >= ts - H1]
        if now < end or not done or done[-1]["close_time"] < end - H1:
            res[f"ret_{h}h"] = None
            continue
        res[f"ret_{h}h"] = round((done[-1]["close"] / price - 1) * 100, 2)
    mh = max(horizons_h)
    win = [r for r in bars if r["open_time"] >= ts - H1 and r["close_time"] <= ts + mh * H1]
    res["max_up_pct"] = round((max(r["high"] for r in win) / price - 1) * 100, 2) if win else None
    res["max_down_pct"] = round((min(r["low"] for r in win) / price - 1) * 100, 2) if win else None
    return res


def summarize(results: list[dict], horizons_h: list[int]) -> dict:
    """조건별 · 기간별: 대조 끝난 표본 수, 오른 비율, 평균·중앙값 등락."""
    out: dict = {}
    for cond in sorted({r["cond"] for r in results}):
        rs = [r for r in results if r["cond"] == cond]
        per = {}
        for h in horizons_h:
            v = [r[f"ret_{h}h"] for r in rs if r.get(f"ret_{h}h") is not None]
            per[f"{h}h"] = {"n": len(v), "up_ratio": round(sum(x > 0 for x in v) / len(v) * 100, 1) if v else None,
                            "mean": round(statistics.fmean(v), 2) if v else None,
                            "median": round(statistics.median(v), 2) if v else None}
        out[cond] = {"picks": len(rs), **per}
    return out


# ---------------------------------------------------------------- CLI


def _snapshot_rows(cfg: AppConfig) -> list[dict]:
    import httpx
    s = cfg.live.server
    r = httpx.get(f"http://{s.host}:{s.port}/api/snapshot", timeout=15)
    r.raise_for_status()
    rows = r.json()["rows"]
    return list(rows.values()) if isinstance(rows, dict) else rows


def _provider(cfg: AppConfig):
    from app.collectors.bybit_public import BybitPublicProvider
    from app.collectors.http import PublicHttpClient
    return BybitPublicProvider(cfg, PublicHttpClient(cfg.api))


def _bars(df) -> list[dict]:
    return df.sort("open_time").select("open_time", "close_time", "open", "high", "low", "close", "turnover").to_dicts()


def make_fetch(provider, c: UserCondition) -> Fetch:
    """점진 매수세 판정에 쓰는 확정 1시간봉 + OI 이력 조회. 개별 종목 조회 실패는 그 종목만 판단 불가(None)."""
    def fetch(sym: str):
        now = now_ms()
        try:
            bars = _bars(provider.kline_interval(sym, now - (c.bars + 2) * H1, now, "60", H1))
            ois = [v for _, v in provider.open_interest_recent(sym, "1h", c.bars + 2)]
        except Exception:
            return None
        return bars, ois
    return fetch


def store_ta(cfg: AppConfig, extra_bars: Callable[[str], list[tuple]] | None = None, now: Callable[[], int] = now_ms) -> Ta:
    """저장된 확정 1시간봉(+ extra_bars: 아직 저장 전인 WS 확정봉)으로 지표 항목을 계산하는 함수를 만든다.
    봉이 없거나 마지막 확정봉이 오래됐으면 None(판단 불가)."""
    import polars as pl

    from app.storage.parquet_store import ParquetStore
    store, u = ParquetStore(cfg), cfg.user_conditions
    cols = ["open_time", "open", "high", "low", "close", "turnover"]

    def ta(sym: str) -> dict | None:
        df = store.read("kline", sym)
        df = None if df is None else df.select(cols).sort("open_time").tail(u.ta_bars)
        more = extra_bars(sym) if extra_bars else []
        if more:
            add = pl.DataFrame(more, schema=cols, orient="row")
            df = add if df is None else pl.concat([df, add.cast(df.schema)]).unique("open_time", keep="first").sort("open_time")
        if df is None or df.height == 0 or now() - df["open_time"][-1] > (u.ta_stale_hours + 1) * H1:
            return None
        return ta_values(df, cfg.research.ta, u.ta_flow_bars)
    return ta


def scan(cfg: AppConfig, c: UserCondition, rows: list[dict], provider=None, ta: Ta | None = None) -> list[dict]:
    """조건에 지금 맞는 종목 상위 top개(기록하지 않는다)."""
    if c.kind == "surge":
        found = surge_scan(rows, c)
    elif c.kind == "custom":
        found = custom_scan(rows, c, ta, cfg.user_conditions.ta_scan_max)
    else:
        found = gradual_scan(rows, c, make_fetch(provider or _provider(cfg), c))
    return found[:c.top]


def run(cfg: AppConfig, cid: str | UserCondition, log: bool = True, rows: list[dict] | None = None,
        provider=None, ta: Ta | None = None) -> tuple[UserCondition, list[dict]]:
    """rows·provider 를 주면(서버 안에서 실행) 그것을 쓰고, 없으면(CLI) 로컬 API와 새 연결을 쓴다."""
    if isinstance(cid, UserCondition):
        c = cid
    else:
        store = ConditionStore(cfg)
        try:
            c = store.get(cid)
        finally:
            store.close()
    rows = _snapshot_rows(cfg) if rows is None else rows
    top = scan(cfg, c, rows, provider, ta or store_ta(cfg))
    if log and top:
        book = PickLog(cfg.resolve(cfg.live.events_db))
        ts = now_ms()
        for i, r in enumerate(top, 1):
            book.add(ts, c.id, "scan", r["symbol"], r["price"], i, r["metrics"])
        book.close()
    return c, top


def review(cfg: AppConfig) -> tuple[list[dict], dict]:
    book = PickLog(cfg.resolve(cfg.live.events_db))
    picks = book.all()
    book.close()
    hs = cfg.user_conditions.horizons_h
    p = _provider(cfg)
    now = now_ms()
    results = []
    for pk in picks:
        try:
            bars = _bars(p.kline_interval(pk["symbol"], pk["ts"] - H1, pk["ts"] + max(hs) * H1, "60", H1))
        except Exception:
            bars = []
        results.append(pk | outcome(pk["price"], pk["ts"], bars, hs, now))
    return results, summarize([r for r in results if r["kind"] == "scan"], hs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="사용자조건 실행·기록·사후 대조 (관측값·과거 실측, 확률 아님)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run"); r.add_argument("id"); r.add_argument("--no-log", action="store_true")
    e = sub.add_parser("entry"); e.add_argument("id"); e.add_argument("symbol"); e.add_argument("price", type=float)
    e.add_argument("--ts", type=int, help="진입 시각 epoch ms (생략하면 지금)")
    sub.add_parser("review")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()

    if args.cmd == "list":
        store = ConditionStore(cfg)
        for c in store.items():
            print(f"{c.id}  {c.name} · {c.desc}")
        store.close()
    elif args.cmd == "run":
        c, top = run(cfg, args.id, log=not args.no_log)
        print(f"{c.name} · {c.desc}\n맞는 종목 {len(top)}개 (관측값 순위, 확률 아님)")
        for i, t in enumerate(top, 1):
            print(f"{i}. {t['symbol']}  {t['price']}  {json.dumps(t['metrics'], ensure_ascii=False)}")
    elif args.cmd == "entry":
        store = ConditionStore(cfg)
        c = store.get(args.id)
        store.close()
        book = PickLog(cfg.resolve(cfg.live.events_db))
        book.add(args.ts or now_ms(), c.id, "entry", args.symbol.upper(), args.price)
        book.close()
        print(f"기록: {c.name} 진입 {args.symbol.upper()} {args.price}")
    else:
        results, summ = review(cfg)
        for r in results:
            print(json.dumps(r, ensure_ascii=False))
        print(json.dumps(summ, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
