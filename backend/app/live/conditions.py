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
import threading
from pathlib import Path
from typing import Callable, Iterable

from app.common.actor import uid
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
Ta = Callable[..., "dict | None"]          # ta(symbol) = 1시간봉 지표, ta(symbol, "5") = 5분봉 기준 항목

# 5분봉 기준 조건(interval="5")의 항목: 모두 확정 5분봉으로 계산한다(app.research.m5). 펀딩비만 실시간 값.
M5_FIELDS: dict[str, tuple[str, str, float, float]] = {
    "chg_5m": ("5분 등락 (확정 5분봉)", "%", -100, 1000),
    "chg_15m": ("15분 등락", "%", -100, 1000),
    "chg_1h": ("1시간 등락", "%", -100, 1000),
    "chg_4h": ("4시간 등락", "%", -100, 1000),
    "chg_24h": ("24시간 등락", "%", -100, 10000),
    "turnover_24h": ("24시간 거래대금", "USDT", 0, 1e13),
    "rvol_5m_recent": ("5분 거래대금 ÷ 최근 24시간 5분봉 중앙값", "배", 0, 10000),
    "rvol_1h_recent": ("1시간 거래대금 ÷ 최근 24시간 평소", "배", 0, 10000),
    "funding_pct": ("펀딩비", "%", -5, 5),
    "rsi": ("RSI (5분봉)", "", 0, 100),
    "bb_pctb": ("볼린저 위치 %b (0=하단 · 1=상단)", "", -5, 5),
    "bb_width_pct": ("볼린저 밴드 폭", "%", 0, 1000),
    "ma_fast_gap_pct": ("종가가 단기 이평보다", "%", -100, 1000),
    "ma_slow_gap_pct": ("종가가 중기 이평보다", "%", -100, 1000),
    "ma_long_gap_pct": ("종가가 장기 이평보다", "%", -100, 1000),
    "ma_align": ("이평 배열 (정배열 1 · 역배열 -1 · 그 외 0)", "", -1, 1),
    "macd_hist_pct": ("MACD 막대 (종가 대비)", "%", -100, 100),
    "high_gap_pct": ("직전 24시간 최고가 대비 종가 (0 이상 = 돌파)", "%", -100, 1000),
    "low_gap_pct": ("직전 24시간 최저가 대비 종가 (0 이하 = 이탈)", "%", -100, 10000),
    "flow_rise_pct": ("최근 1시간 흐름 등락", "%", -100, 1000),
    "flow_up_bars": ("최근 1시간 양봉 수 (5분봉 12개 중)", "개", 0, 12),
    "flow_turnover_ratio": ("거래대금 추세 (뒤 30분 ÷ 앞 30분)", "배", 0, 10000),
    "burst_15m_pct": ("급등 첫 신호: 15분 상승 (30분~2시간 전)", "%", -100, 1000),
    "burst_age_min": ("급등 첫 신호 뒤 지난 시간", "분", 30, 120),
    "burst_low_gap_pct": ("첫 신호 때 24시간 저점보다", "%", 0, 10000),
    "hold_turnover_pct": ("첫 신호 뒤 거래대금 유지", "%", 0, 100000),
    "hold_rise_pct": ("첫 신호 뒤 상승분 유지", "%", -10000, 100000),
    "range_7d_pct": ("첫 신호 전 7일 안 하루 최대 변동폭", "%", 0, 100000),
}
HOLD_FIELDS = {"burst_15m_pct", "burst_age_min", "hold_turnover_pct", "hold_rise_pct"}


def is_m5(c: UserCondition) -> bool:
    return c.interval == "5"


def is_hold(c: UserCondition) -> bool:
    """급등 첫 신호 뒤 힘이 남았는지 보는 조건. 같은 급등이 최대 2시간 동안 계속 맞으므로 알림은 새로 맞은 종목이 있을 때만 보낸다."""
    return is_m5(c) and any(r.field in HOLD_FIELDS for r in c.rules)


def fields_of(c: UserCondition) -> dict[str, tuple[str, str, float, float]]:
    return M5_FIELDS if is_m5(c) else FIELDS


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
    if is_m5(c):
        return True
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
METRIC_LABELS = {k: v[0] for k, v in M5_FIELDS.items()} | {k: v[0] for k, v in FIELDS.items()} | {
    "funding": "펀딩비(비율)", "funding_high": "펀딩 과열선(비율)", "rise_pct": "기간 상승폭 %", "max_bar_pct": "한 봉 최대 상승 %",
    "up_bars": "양봉 수", "higher_low": "저점 높아짐", "turnover_ratio": "뒤 절반 ÷ 앞 절반 거래대금",
    "oi_pct": "기간 미결제약정 변화 %", "oi_up_hours": "미결제약정 늘어난 시간", "ok": "조건 충족"}


# 항목별 설명: what = 이 값이 무엇인지, why = 조건에서 왜 보는지(통념이며 검증된 예측이 아니다).
MEANING: dict[str, dict[str, str]] = {
    "turnover_24h": {"what": "최근 24시간 동안 거래된 금액(USDT)입니다.",
                     "why": "거래가 너무 적은 종목은 작은 주문에도 가격이 크게 흔들리고 원하는 값에 사고팔기 어려워 처음부터 뺍니다."},
    "funding_cool": {"what": "펀딩비는 무기한 선물에서 매수 쪽과 매도 쪽이 주고받는 이자입니다. 높을수록 매수 쪽에 사람이 몰려 있다는 뜻입니다. 과열선은 이 종목 최근 90일 펀딩비의 상위 1% 값입니다.",
                     "why": "이미 매수가 과하게 쏠린 종목은 통념상 되돌림이 크게 나올 수 있어 과열선 아래인 것만 남깁니다."},
    "funding_pct": {"what": "펀딩비는 무기한 선물에서 매수 쪽과 매도 쪽이 주고받는 이자입니다. 양수가 클수록 매수 쪽 쏠림, 음수가 클수록 매도 쪽 쏠림입니다.",
                    "why": "한쪽으로 쏠린 정도를 봅니다. 쏠림이 심하면 통념상 반대 방향 움직임이 거칠게 나올 수 있습니다."},
    "chg_5m": {"what": "5분 전 가격과 견준 등락입니다.", "why": "바로 지금도 오르는 중인지(상승이 이미 멈춘 것은 아닌지) 확인합니다."},
    "chg_1h": {"what": "1시간 전 가격과 견준 등락입니다.", "why": "최근 1시간의 방향입니다. 조건이 찾는 흐름이 지금도 이어지는지 봅니다."},
    "chg_24h": {"what": "24시간 전 가격과 견준 등락입니다.",
                "why": "하루 동안의 큰 방향입니다. 하한은 '오르는 종목'만, 상한은 '이미 너무 많이 오른 종목'을 빼려는 것입니다."},
    "oi_chg_1h": {"what": "미결제약정은 아직 청산되지 않고 열려 있는 선물 계약의 양입니다. 이 값은 그 1시간 변화입니다.",
                  "why": "가격이 오르면서 미결제약정도 늘면 통념상 새 돈이 들어오며 오르는 것으로 읽습니다. 가격만 오르고 미결제약정이 줄면 기존 매도 포지션이 정리되며 오른 것일 수 있습니다."},
    "rvol_1h": {"what": "지금 1시간 거래대금이 평소(최근 14일 같은 시간대 중앙값)의 몇 배인지입니다.", "why": "평소보다 관심이 얼마나 몰렸는지 봅니다."},
    "rvol_1h_recent": {"what": "지금 1시간 거래대금이 최근 24시간 1시간봉 중앙값의 몇 배인지입니다.",
                       "why": "오늘 흐름 안에서 거래가 갑자기 터졌는지 봅니다. 점진 매수세 조건은 '한꺼번에 터진 종목'을 빼려고 상한을 둡니다."},
    "rvol_5m_recent": {"what": "지금 5분 거래대금이 최근 24시간 5분 평균의 몇 배인지입니다.", "why": "바로 지금 거래가 몰리는지 봅니다."},
    "liq_5m": {"what": "최근 5분 동안 강제 청산된 금액(USDT)입니다.", "why": "청산이 몰리면 가격이 한쪽으로 급하게 밀립니다. 그 움직임이 청산 때문인지 가늠합니다."},
    "g_rise": {"what": "보는 시간(확정 1시간봉) 전체의 상승폭입니다. 첫 봉 시가에서 마지막 봉 종가까지입니다.",
               "why": "'조금씩 꾸준히 오른 종목'을 찾습니다. 너무 적게 오르면 흐름이라 보기 어렵고, 너무 많이 올랐으면 이미 늦었을 수 있어 범위를 둡니다."},
    "g_max_bar": {"what": "그 시간 안에서 한 시간에 가장 많이 오른 폭입니다.",
                  "why": "상승폭 대부분이 한 봉에서 나왔다면 계단식이 아니라 한 방 급등입니다. 그런 종목을 빼려는 항목입니다."},
    "g_up_bars": {"what": "그 시간 안에서 종가가 시가보다 높았던 봉(양봉)의 개수입니다.", "why": "여러 시간에 걸쳐 고르게 올랐는지 봅니다. 많을수록 꾸준한 상승입니다."},
    "g_higher_low": {"what": "뒤 절반 시간의 최저가가 앞 절반의 최저가보다 높은지입니다.",
                     "why": "눌릴 때마다 더 높은 곳에서 받쳐졌다는 뜻이라 통념상 매수세가 유지되는 모습으로 봅니다."},
    "g_turnover": {"what": "뒤 절반 시간의 거래대금을 앞 절반과 견준 배수입니다.", "why": "오르면서 거래도 늘었는지 봅니다. 거래가 줄면서 오르면 통념상 힘이 약한 상승으로 봅니다."},
    "g_oi": {"what": "그 시간 동안 미결제약정(열려 있는 선물 계약의 양)이 변한 폭입니다.", "why": "새 포지션이 쌓이며 올랐는지 봅니다. 통념상 새 돈이 들어온 상승으로 읽습니다."},
    "g_oi_hours": {"what": "그 시간 중 미결제약정이 직전 시간보다 늘어난 시간 수입니다.", "why": "새 돈이 한 번에 들어온 것이 아니라 꾸준히 들어왔는지 봅니다."},
    "rsi": {"what": "RSI는 최근 14봉의 오른 폭과 내린 폭을 견줘 0~100으로 나타낸 값입니다. 통념상 70 위는 과매수, 30 아래는 과매도라 부릅니다.",
            "why": "많이 올라 과열됐는지, 많이 내려 눌려 있는지를 봅니다."},
    "bb_pctb": {"what": "볼린저밴드(20봉 평균 ± 표준편차 2배) 안에서 종가의 위치입니다. 0이면 하단, 1이면 상단, 1보다 크면 상단 밖입니다.",
                "why": "최근 움직임 범위에 견줘 지금 가격이 높은 쪽인지 낮은 쪽인지 봅니다."},
    "bb_width_pct": {"what": "볼린저밴드 상단과 하단 사이의 폭을 평균값에 견준 비율입니다.",
                     "why": "폭이 좁으면 가격이 좁은 범위에 모여 있었다는 뜻입니다. 통념상 좁아진 뒤에는 큰 움직임이 나오기 쉽다고 보지만 방향은 알려 주지 않습니다."},
    "ma_fast_gap_pct": {"what": "종가가 단기 이동평균선(20봉 평균)보다 몇 % 위·아래인지입니다.", "why": "짧은 흐름보다 위에 있는지, 얼마나 벌어졌는지 봅니다."},
    "ma_slow_gap_pct": {"what": "종가가 중기 이동평균선(50봉 평균)보다 몇 % 위·아래인지입니다.", "why": "중간 길이 흐름보다 위에 있는지 봅니다."},
    "ma_long_gap_pct": {"what": "종가가 장기 이동평균선(200봉 평균)보다 몇 % 위·아래인지입니다.", "why": "긴 흐름보다 위에 있는지 봅니다. 통념상 위면 큰 방향이 상승 쪽입니다."},
    "ma_align": {"what": "종가 > 단기선 > 중기선 > 장기선 순서면 정배열(1), 정반대 순서면 역배열(-1), 그 밖은 0입니다.",
                 "why": "짧은 흐름부터 긴 흐름까지 같은 방향인지 봅니다. 통념상 정배열은 상승 추세, 역배열은 하락 추세로 읽습니다."},
    "macd_hist_pct": {"what": "MACD선(12봉·26봉 지수평균의 차이)과 그 시그널선(9봉 평균)의 차이를 종가에 견준 값입니다. 양수면 MACD가 시그널선 위입니다.",
                      "why": "상승 힘이 붙는 중인지 빠지는 중인지 봅니다."},
    "high_gap_pct": {"what": "종가가 직전 7일 최고가보다 몇 % 위·아래인지입니다. 0 이상이면 최고가를 넘은 것입니다.", "why": "최근 고점을 넘어섰는지(돌파) 봅니다."},
    "flow_rise_pct": {"what": "최근 흐름 구간(확정 1시간봉 12개)의 등락입니다.", "why": "최근 반나절의 방향과 크기를 봅니다."},
    "flow_up_bars": {"what": "최근 흐름 구간에서 양봉(종가가 시가보다 높은 봉)의 개수입니다.", "why": "고르게 올랐는지 봅니다."},
    "flow_turnover_ratio": {"what": "최근 흐름 구간의 뒤 절반 거래대금을 앞 절반과 견준 배수입니다.", "why": "거래가 늘면서 움직였는지 봅니다."},
}
# 5분봉 기준 조건에서 뜻이 달라지는 항목
M5_MEANING: dict[str, dict[str, str]] = {
    "chg_5m": {"what": "방금 마감한 5분봉의 종가를 그 앞 5분봉 종가와 견준 등락입니다.", "why": "바로 직전 5분에 얼마나 세게 움직였는지 봅니다."},
    "chg_15m": {"what": "15분 전(5분봉 3개 전) 종가와 견준 등락입니다.", "why": "직전 5분의 움직임이 한 봉짜리인지, 15분째 이어진 흐름인지 가릅니다."},
    "chg_1h": {"what": "1시간 전(5분봉 12개 전) 종가와 견준 등락입니다.", "why": "최근 1시간의 방향입니다."},
    "chg_4h": {"what": "4시간 전(5분봉 48개 전) 종가와 견준 등락입니다.", "why": "지금 움직임이 이미 몇 시간째 이어진 추세 위에 있는지, 조용하던 자리에서 나온 것인지 봅니다."},
    "turnover_24h": {"what": "최근 24시간(5분봉 288개) 동안 거래된 금액(USDT)입니다.", "why": "거래가 적은 종목은 작은 주문에도 가격이 크게 흔들려 처음부터 뺍니다."},
    "rvol_5m_recent": {"what": "방금 마감한 5분봉 거래대금이 직전 24시간 5분봉 중앙값의 몇 배인지입니다.", "why": "바로 지금 거래가 몰렸는지 봅니다."},
    "rvol_1h_recent": {"what": "최근 1시간(5분봉 12개) 거래대금이 그 전 24시간 평소 1시간의 몇 배인지입니다.", "why": "최근 1시간에 거래가 평소보다 얼마나 터졌는지 봅니다."},
    "rsi": {"what": "5분봉 14개로 계산한 RSI입니다. 오른 폭과 내린 폭을 견줘 0~100으로 나타내며 통념상 70 위는 과매수, 30 아래는 과매도라 부릅니다.",
            "why": "짧은 시간 안에 과하게 오르거나 내렸는지 봅니다."},
    "ma_fast_gap_pct": {"what": "종가가 5분봉 20개 평균(1시간 40분 평균)보다 몇 % 위·아래인지입니다.", "why": "짧은 평균에서 얼마나 벌어졌는지 봅니다. 크게 벌어지면 통념상 평균 쪽으로 되돌아오려는 힘이 생깁니다."},
    "ma_slow_gap_pct": {"what": "종가가 5분봉 50개 평균(약 4시간 평균)보다 몇 % 위·아래인지입니다.", "why": "몇 시간 흐름보다 위에 있는지 봅니다."},
    "ma_long_gap_pct": {"what": "종가가 5분봉 200개 평균(약 17시간 평균)보다 몇 % 위·아래인지입니다.", "why": "하루 가까운 흐름보다 위에 있는지 봅니다."},
    "high_gap_pct": {"what": "종가가 직전 24시간 최고가보다 몇 % 위·아래인지입니다. 0 이상이면 최고가를 넘은 것입니다.", "why": "하루 고점을 넘어섰는지 봅니다."},
    "low_gap_pct": {"what": "종가가 직전 24시간 최저가보다 몇 % 위·아래인지입니다. 0에 가까우면 하루 저점 부근, 0 이하면 저점을 깬 것입니다.",
                    "why": "하루 저점 근처까지 밀린 자리인지 봅니다."},
    "flow_rise_pct": {"what": "최근 1시간(5분봉 12개)의 첫 봉 시가에서 마지막 봉 종가까지의 등락입니다.", "why": "최근 1시간의 방향과 크기를 봅니다."},
    "flow_up_bars": {"what": "최근 1시간(5분봉 12개) 가운데 양봉(종가가 시가보다 높은 봉)의 개수입니다.", "why": "고르게 올랐는지 봅니다."},
    "flow_turnover_ratio": {"what": "최근 1시간 가운데 뒤 30분 거래대금을 앞 30분과 견준 배수입니다.", "why": "거래가 늘면서 움직였는지 봅니다."},
    "burst_15m_pct": {"what": "30분 전부터 2시간 전 사이에 가장 많이 오른 15분(5분봉 3개)의 상승폭입니다. 이 구간을 '첫 신호'로 봅니다.",
                      "why": "급등이 시작된 자리를 찾습니다. 막 터진 순간이 아니라 30분이 지난 것만 봅니다."},
    "burst_age_min": {"what": "첫 신호가 난 뒤 지금까지 지난 시간입니다. 30분이 안 된 것은 잡지 않고, 2시간이 지나면 빠집니다.",
                      "why": "터진 직후에는 진짜와 가짜가 비슷해 보여, 30분을 기다린 뒤에 확인합니다."},
    "burst_low_gap_pct": {"what": "첫 신호 때 가격이 그때까지의 24시간 최저가보다 몇 % 위였는지입니다.", "why": "이미 많이 오른 뒤의 움직임을 빼고 초기에 가까운 것만 봅니다."},
    "hold_turnover_pct": {"what": "첫 신호 뒤 지금까지의 5분 평균 거래대금을 첫 신호 15분의 5분 평균과 견준 비율입니다. 100%면 그대로입니다.",
                          "why": "불이 바로 꺼졌는지 봅니다. 한 번 터지고 거래가 식은 종목은 여기서 빠집니다."},
    "hold_rise_pct": {"what": "첫 신호 때 오른 폭 가운데 지금 남아 있는 비율입니다. 100%면 그때 고점 가격이고, 100%보다 크면 더 올랐습니다.",
                      "why": "오른 가격을 지키고 있는지 봅니다."},
    "range_7d_pct": {"what": "첫 신호 전 7일 가운데 24시간 동안 가장 크게 움직인 폭(최고가 ÷ 최저가)입니다. 상장한 지 7일이 안 됐으면 있는 만큼만 봅니다.",
                     "why": "최근에 크게 움직인 적이 있는 종목인지 봅니다."},
}
KIND_STORY = {
    "surge": "지금 막 강하게 오르는 종목을 찾습니다. 5분과 1시간 모두 오르는 중이고, 미결제약정이 함께 늘어 새 돈이 들어오며 오르는 모습이며, "
             "펀딩비가 과열선 아래라 매수 쏠림이 아직 지나치지 않은 종목입니다. 순위는 상승폭·거래대금 배수·미결제약정 증가가 함께 큰 순서입니다.",
    "gradual": "한 번에 튄 종목이 아니라 여러 시간에 걸쳐 계단처럼 조금씩 오른 종목을 찾습니다. 양봉이 많고, 눌린 자리(저점)가 높아지고, "
               "오르면서 거래대금과 미결제약정이 꾸준히 늘었으며, 한 봉에 몰아서 오르지 않았고 거래대금이 폭발하지도 않은 종목입니다. "
               "순위는 양봉 수와 미결제약정이 늘어난 시간이 많은 순서입니다.",
    "custom": "아래 항목을 모두 동시에 만족하는 종목을 찾습니다. 하나라도 벗어나거나 값이 없는 종목은 빠집니다.",
}


def explain(c: UserCondition) -> dict:
    """조건이 무엇을 찾는지와, 조건에 쓰인 항목별 뜻."""
    if is_m5(c):
        keys = list(dict.fromkeys(["turnover_24h"] + [r.field for r in c.rules]))
        return {"story": "5분봉이 마감될 때마다 아래 항목을 모두 동시에 만족하는 종목을 찾습니다. 모든 값은 확정된 5분봉으로 계산하고(펀딩비만 실시간), "
                         "하나라도 벗어나거나 값이 없는 종목은 빠집니다.",
                "meaning": {k: (M5_MEANING.get(k) or MEANING[k]) for k in keys if k in M5_MEANING or k in MEANING}}
    if c.kind == "custom":
        keys = ["turnover_24h"] + [r.field for r in c.rules]
    elif c.kind == "surge":
        keys = ["turnover_24h", "funding_cool", "chg_5m", "chg_1h", "oi_chg_1h"]
    else:
        keys = ["turnover_24h", "funding_cool", "chg_24h", "chg_1h", "rvol_1h_recent", "g_rise", "g_max_bar", "g_up_bars",
                "g_higher_low", "g_turnover", "g_oi", "g_oi_hours"]
    return {"story": KIND_STORY[c.kind], "meaning": {k: MEANING[k] for k in dict.fromkeys(keys) if k in MEANING}}


def field_value(x: dict, key: str, ta: dict | None = None, m5: bool = False) -> float | None:
    if m5 and key != "funding_pct":            # 5분봉 기준 조건: 펀딩비만 실시간 값, 나머지는 확정 5분봉
        return (ta or {}).get(key)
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
    if is_m5(c) and c.kind != "custom":
        raise ValueError("5분봉 기준은 직접 조합 조건에서만 쓸 수 있습니다")
    if c.kind == "custom":
        fields = fields_of(c)
        if not c.rules:
            raise ValueError("조건 항목을 하나 이상 넣으세요")
        for r in c.rules:
            if r.field not in fields:
                raise ValueError(f"{'5분봉 기준에서 쓸 수 없는' if r.field in FIELDS else '모르는'} 항목: {r.field}")
            name, _, lo, hi = fields[r.field]
            if not (math.isfinite(r.value) and lo <= r.value <= hi):
                raise ValueError(f"{name} 값은 {lo:g} ~ {hi:g} 사이여야 합니다")
        if c.rank_by is not None and c.rank_by not in fields:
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


def rule_label(r, fields: dict | None = None) -> str:
    f = (fields or FIELDS)[r.field]
    return f"{f[0]} {'≥' if r.op == '>=' else '≤'} {r.value:g}{f[1]}"


def describe(c: UserCondition) -> str:
    """조건을 한 줄로 풀어 쓴다(이름 옆 설명이 비었을 때 쓴다)."""
    if c.kind == "custom":
        return ("5분봉 기준 — " if is_m5(c) else "") + " · ".join(rule_label(r, fields_of(c)) for r in c.rules)
    if c.kind == "gradual":
        return (f"점진 매수세 — {c.bars}시간 동안 {c.rise_min_pct:g}~{c.rise_max_pct:g}% 상승, 양봉 {c.min_up_bars}개 이상, "
                f"미결제약정 {c.min_oi_up_hours}시간 이상 증가, 한 봉 {c.max_bar_pct:g}% 미만")
    return "급등 매수세 — 5분·1시간 동시 상승 + 미결제약정 증가 + 펀딩 과열선 미만"


def custom_scan(rows: list[dict], c: UserCondition, ta: Ta | None = None, ta_max: int = 200) -> list[dict]:
    """직접 조합: 모든 항목을 동시에 만족하는 종목. 값이 없는 종목은 판단 불가로 빼고, 순위 = rank_by 관측값.

    지표 항목(TA_FIELDS)이 있으면 실시간 항목을 통과한 종목 중 24시간 거래대금 상위 ta_max 개만 지표를 계산한다."""
    rank = c.rank_by or c.rules[0].field
    m5 = is_m5(c)
    is_live = (lambda k: k == "funding_pct") if m5 else (lambda k: k not in TA_FIELDS)
    live = [r for r in c.rules if is_live(r.field)]
    tech = [r for r in c.rules if not is_live(r.field)]
    keys = list(dict.fromkeys([r.field for r in c.rules] + [rank]))
    use_ta = any(not is_live(k) for k in keys)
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
        tv = (ta(x["symbol"], "5") if m5 else ta(x["symbol"])) if use_ta else None
        if use_ta and tv is None:
            continue
        vals = {k: field_value(x, k, tv, m5) for k in keys}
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

    def it(label: str, ok: bool | None, detail: str, key: str = "") -> None:
        items.append({"label": label, "ok": ok, "detail": detail, "key": key})

    m5, fields = is_m5(c), fields_of(c)
    tv = (ta(row["symbol"], "5") if m5 else ta(row["symbol"])) if ta and needs_ta(c) else None

    def num(key: str) -> float | None:
        return field_value(row, key, tv, m5)

    def rule(key: str, op: str, value: float, label: str | None = None) -> None:
        v, (name, unit, _, _) = num(key), fields[key]
        sym = "≥" if op == ">=" else "≤"
        u = f" {unit}" if len(unit) > 1 else unit
        it(label or name, None if v is None else _cmp(v, op, value),
           f"{'-' if v is None else _num(v)}{u} (기준 {sym} {_num(value)}{u})", key)

    rule("turnover_24h", ">=", c.min_turnover_24h_usdt, "24시간 거래대금 하한")
    f, fh = row.get("funding"), row.get("funding_high")
    if c.kind in ("surge", "gradual"):
        it("펀딩비가 과열선 아래", None if f is None or fh is None else f < fh,
           "-" if f is None or fh is None else f"{f * 100:.4f}% (과열선 {fh * 100:.4f}%)", "funding_cool")
    if c.kind == "surge":
        for key, name in (("chg_5m", "5분 상승"), ("chg_1h", "1시간 상승"), ("oi_chg_1h", "미결제약정 1시간 증가")):
            v = num(key)
            it(name, None if v is None else v > 0, "-" if v is None else f"{v:+.2f}%", key)
    elif c.kind == "custom":
        for r in c.rules:
            rule(r.field, r.op, r.value, rule_label(r, fields))
    else:
        rule("chg_24h", ">=", c.chg_24h_min, "24시간 등락 하한")
        rule("chg_24h", "<=", c.chg_24h_max, "24시간 등락 상한")
        rule("chg_1h", ">=", c.chg_1h_min)
        rule("rvol_1h_recent", "<=", c.rvol_recent_max, "거래대금 폭발 아님")
        got = fetch(row["symbol"]) if fetch else None
        m = gradual_metrics(got[0], got[1], c) if got else None
        if m is None:
            it(f"최근 {c.bars}시간 흐름", None, "1시간봉·미결제약정 이력을 받지 못해 판단 불가", "g_rise")
        else:
            it(f"{c.bars}시간 상승폭", c.rise_min_pct <= m["rise_pct"] <= c.rise_max_pct,
               f"{m['rise_pct']:+.2f}% (기준 {c.rise_min_pct:g}~{c.rise_max_pct:g}%)", "g_rise")
            it("한 방 급등 없음", m["max_bar_pct"] < c.max_bar_pct, f"한 봉 최대 {m['max_bar_pct']:+.2f}% (기준 {c.max_bar_pct:g}% 미만)", "g_max_bar")
            it("양봉 수", m["up_bars"] >= c.min_up_bars, f"{m['up_bars']}개 / {c.bars}개 (기준 {c.min_up_bars}개 이상)", "g_up_bars")
            it("저점이 높아짐", bool(m["higher_low"]), "뒤 절반 저점이 앞 절반 저점보다 " + ("높음" if m["higher_low"] else "낮음"), "g_higher_low")
            tr = m["turnover_ratio"]
            it("거래대금이 늘어남", None if tr is None else tr > 1, "-" if tr is None else f"뒤 절반이 앞 절반의 {tr:g}배 (기준 1배 초과)", "g_turnover")
            it("미결제약정 증가", m["oi_pct"] > 0, f"{c.bars}시간 {m['oi_pct']:+.2f}%", "g_oi")
            it("미결제약정이 늘어난 시간", m["oi_up_hours"] >= c.min_oi_up_hours,
               f"{m['oi_up_hours']}시간 (기준 {c.min_oi_up_hours}시간 이상)", "g_oi_hours")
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
        if "uid" not in {r[1] for r in self.db.execute("PRAGMA table_info(conditions)")}:
            self.db.execute("ALTER TABLE conditions ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")      # 만든 회원(회원제 이전 것은 대표 관리자 0)
        self.shared = set(cfg.user_conditions.shared_ids)     # 모든 회원에게 열어 두는 조건(바꾸는 것은 만든 사람만)
        have = {r[0] for r in self.db.execute("SELECT id FROM conditions")}
        for c in cfg.user_conditions.items:
            if c.id not in have:
                self._put(c, now_ms(), insert=True)
        self.db.commit()

    def _put(self, c: UserCondition, ts: int, insert: bool) -> None:
        spec = c.model_dump_json()
        if insert:
            self.db.execute("INSERT INTO conditions (id, spec, created_ms, updated_ms, uid) VALUES (?,?,?,?,?)", (c.id, spec, ts, ts, uid()))
        else:
            self.db.execute("UPDATE conditions SET spec = ?, updated_ms = ? WHERE id = ?", (spec, ts, c.id))
        self.db.commit()

    def items(self, include_hidden: bool = False) -> list[UserCondition]:
        """지금 회원이 쓸 수 있는 조건: 자기가 만든 것 + 모두에게 열어 둔 것."""
        q = "SELECT spec, uid, id FROM conditions" + ("" if include_hidden else " WHERE hidden_ms IS NULL") + " ORDER BY created_ms, id"
        me = uid()
        return [UserCondition.model_validate_json(r[0]) for r in self.db.execute(q).fetchall() if r[1] == me or r[2] in self.shared]

    def mine(self, cid: str) -> bool:
        r = self.db.execute("SELECT uid FROM conditions WHERE id = ?", (cid,)).fetchone()
        return bool(r) and r[0] == uid()

    def _own(self, cid: str) -> None:
        if not self.mine(cid):
            raise PermissionError("함께 쓰는 조건은 만든 사람(관리자)만 바꿀 수 있습니다. 같은 내용으로 새 조건을 만들어 쓰세요")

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
        self._own(cid)
        c = validate(UserCondition.model_validate(old.model_dump() | spec | {"id": cid, "kind": old.kind, "interval": old.interval}))
        self._put(c, now_ms(), insert=False)
        return c

    def hide(self, cid: str) -> None:
        self.get(cid, include_hidden=False)
        self._own(cid)
        self.db.execute("UPDATE conditions SET hidden_ms = ? WHERE id = ?", (now_ms(), cid))
        self.db.commit()

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------- 기록


COND_LABELS = {"cond_found": "조건에 맞는 종목"}


def pick_brief(c: UserCondition, pick: dict) -> str:
    """찾은 종목 한 줄 요약(관측값만)."""
    m = pick.get("metrics") or {}
    if is_hold(c):
        parts = [f"{n} {m[k]:{f}}{u}" for k, n, f, u in (("burst_age_min", "첫 신호 뒤", ".0f", "분"), ("burst_15m_pct", "15분", "+.1f", "%"),
                                                           ("hold_turnover_pct", "거래대금 유지", ".0f", "%"), ("hold_rise_pct", "상승분 유지", ".0f", "%"))
                 if m.get(k) is not None]
    elif c.kind == "gradual" and m.get("rise_pct") is not None:
        parts = [f"{c.bars}시간 {m['rise_pct']:+.2f}%", f"양봉 {m['up_bars']}개", f"미결제약정 {m['oi_pct']:+.2f}%"]
    else:
        parts = [f"{n} {m[k]:+.2f}%" for k, n in (("chg_5m", "5분"), ("chg_1h", "1시간"), ("chg_24h", "24시간")) if m.get(k) is not None][:2]
    return ", ".join(parts)


def found_message(c: UserCondition, pick: dict) -> str:
    brief = pick_brief(c, pick)
    return f"{c.name}에 새로 맞음" + (f" — {brief}" if brief else "")


class CondAutoStore:
    """조건별 자동 확인 설정(켬·간격·없을 때도 알림)과 마지막 확인 결과. 화면에서 바꾼 값이 설정 파일 기본값보다 우선한다."""
    KEYS = ("enabled", "interval_min", "notify_empty", "last_ms", "last_found", "last_error")

    def __init__(self, cfg: AppConfig, path: Path | None = None):
        self.c = cfg.user_conditions.auto
        path = path or cfg.resolve(cfg.live.events_db)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS cond_auto (cond TEXT PRIMARY KEY, enabled INTEGER, interval_min REAL,
            notify_empty INTEGER, last_ms INTEGER, last_found INTEGER, last_error TEXT)""")
        self.db.commit()

    def get(self, cid: str) -> dict:
        d = {"enabled": cid in self.c.ids and uid() == 0, "interval_min": self.c.interval_min, "notify_empty": self.c.notify_empty,
             "last_ms": None, "last_found": None, "last_error": None}
        with self._lock:
            row = self.db.execute(f"SELECT {', '.join(self.KEYS)} FROM cond_auto WHERE cond = ?", (self._k(cid),)).fetchone()
        for k, v in zip(self.KEYS, row or ()):
            if v is not None:
                d[k] = bool(v) if k in ("enabled", "notify_empty") else v
        return d

    @staticmethod
    def _k(cid: str) -> str:
        """회원별 줄. 대표 관리자는 조건 id 그대로(회원제 이전 줄과 같다), 다른 회원은 "<번호>:<조건 id>"."""
        u = uid()
        return f"{u}:{cid}" if u else cid

    def _put(self, cid: str, **kv) -> None:
        cid = self._k(cid)
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO cond_auto(cond) VALUES (?)", (cid,))
            for k, v in kv.items():
                self.db.execute(f"UPDATE cond_auto SET {k} = ? WHERE cond = ?", (v, cid))
            self.db.commit()

    def set(self, cid: str, enabled: bool | None = None, interval_min: float | None = None, notify_empty: bool | None = None) -> dict:
        kv: dict = {}
        if interval_min is not None:
            if not self.c.min_interval_min <= interval_min <= self.c.max_interval_min:
                raise ValueError(f"간격은 {self.c.min_interval_min:g}~{self.c.max_interval_min:g}분 사이로 넣어 주세요")
            kv["interval_min"] = float(interval_min)
        if enabled is not None:
            kv["enabled"] = int(enabled)
        if notify_empty is not None:
            kv["notify_empty"] = int(notify_empty)
        if kv:
            self._put(cid, **kv)
        return self.get(cid)

    def mark(self, cid: str, now: int, found: int | None, error: str | None) -> None:
        self._put(cid, last_ms=now, last_found=found, last_error=error)

    def close(self) -> None:
        self.db.close()


class PickLog:
    """picks 표: 조건이 뽑은 종목(scan)과 사용자의 실제 진입(entry)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, cond TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('scan', 'entry')), symbol TEXT NOT NULL,
            price REAL NOT NULL, rank INTEGER, metrics TEXT)""")
        if "uid" not in {r[1] for r in self.db.execute("PRAGMA table_info(picks)")}:
            self.db.execute("ALTER TABLE picks ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")
        self.db.commit()

    def add(self, ts: int, cond: str, kind: str, symbol: str, price: float,
            rank: int | None = None, metrics: dict | None = None) -> None:
        self.db.execute("INSERT INTO picks (ts, cond, kind, symbol, price, rank, metrics, uid) VALUES (?,?,?,?,?,?,?,?)",
                        (ts, cond, kind, symbol, price, rank, json.dumps(metrics, ensure_ascii=False) if metrics else None, uid()))
        self.db.commit()

    def scanned_since(self, ts: int) -> set[tuple[str, str]]:
        """ts 이후 조건이 뽑은 (조건, 종목)."""
        return set(self.db.execute("SELECT DISTINCT cond, symbol FROM picks WHERE kind = 'scan' AND ts >= ? AND uid = ?", (ts, uid())))

    def all(self) -> list[dict]:
        cur = self.db.execute("SELECT id, ts, cond, kind, symbol, price, rank FROM picks WHERE uid = ? ORDER BY ts", (uid(),))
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


def store_ta(cfg: AppConfig, extra_bars: Callable[[str], list[tuple]] | None = None, now: Callable[[], int] = now_ms,
             extra_bars_5m: Callable[[str], list[tuple]] | None = None) -> Ta:
    """저장된 확정봉(+ extra_bars: 아직 저장 전인 WS 확정봉)으로 지표 항목을 계산하는 함수를 만든다.
    ta(sym) = 1시간봉 지표, ta(sym, "5") = 5분봉 기준 항목. 봉이 없거나 마지막 확정봉이 오래됐으면 None(판단 불가).

    확정봉만 읽으므로 새 봉이 붙거나 저장본이 바뀌기 전에는 값이 같다. 그동안은 지난 계산을 다시 쓴다
    (조건마다·회원마다·1분마다 같은 계산을 되풀이하던 것이 서버 CPU를 가장 많이 썼다, 2026-12-28)."""
    import polars as pl

    from app.research import m5
    from app.storage.parquet_store import ParquetStore
    store, u = ParquetStore(cfg), cfg.user_conditions
    cols = ["open_time", "open", "high", "low", "close", "turnover"]

    def bars(dataset: str, sym: str, n: int, more: list[tuple]):
        df = store.read(dataset, sym)
        df = None if df is None else df.select(cols).sort("open_time").tail(n)
        if more:
            add = pl.DataFrame(more, schema=cols, orient="row")
            df = add if df is None else pl.concat([df, add.cast(df.schema)]).unique("open_time", keep="first").sort("open_time")
        return df

    def stamp(dataset: str, sym: str) -> tuple[int, int] | None:
        """저장본이 바뀌었는지 보는 표시(고친 시각, 크기)."""
        try:
            f = store.path(dataset, sym).stat()
        except FileNotFoundError:
            return None
        return f.st_mtime_ns, f.st_size

    memo: dict[tuple[str, str], tuple[tuple, int | None, dict | None]] = {}   # (종목, 주기) → (표시, 마지막 봉 시작, 값)

    def ta(sym: str, interval: str = "60") -> dict | None:
        if interval == "5":
            dataset, n, extra, stale_ms = "kline_5m", u.m5_bars, extra_bars_5m, (u.m5_stale_bars + 1) * m5.M5
        else:
            dataset, n, extra, stale_ms = "kline", u.ta_bars, extra_bars, (u.ta_stale_hours + 1) * H1
        more = extra(sym) if extra else []
        sig = (stamp(dataset, sym), tuple(more))             # 저장본보다 먼저 읽는다: 읽는 사이 바뀌면 다음 번에 다시 계산한다
        hit = memo.get((sym, dataset))
        if hit is None or hit[0] != sig:
            df = bars(dataset, sym, n, more)
            last = None if df is None or df.height == 0 else int(df["open_time"][-1])
            if last is None or now() - last > stale_ms:       # 어차피 판단 불가인 종목은 지표를 계산하지 않는다. 봉이 바뀔 때까지 다시 읽지도 않는다
                memo[(sym, dataset)] = (sig, last, None)
                return None
            vals = m5.last_values(df.tail(n), cfg.research.ta) if interval == "5" else ta_values(df, cfg.research.ta, u.ta_flow_bars)
            hit = memo[(sym, dataset)] = (sig, last, vals)
        _, last, vals = hit
        return None if last is None or vals is None or now() - last > stale_ms else dict(vals)
    return ta


def cached_fetch(fetch: Fetch) -> Fetch:
    seen: dict[str, object] = {}

    def f(sym: str):
        if sym not in seen:
            seen[sym] = fetch(sym)
        return seen[sym]
    return f


def why(c: UserCondition, picks: list[dict], rows: list[dict], fetch: Fetch | None = None, ta: Ta | None = None) -> list[dict]:
    """찾은 종목마다 '왜 나왔나': 조건의 항목별로 지금 값과 기준을 붙인다(check 와 같은 판정)."""
    by = {r.get("symbol"): r for r in rows}
    return [p | {"why": check(c, by.get(p["symbol"]), fetch, ta)["items"]} for p in picks]


def scan(cfg: AppConfig, c: UserCondition, rows: list[dict], provider=None, ta: Ta | None = None,
         fetch: Fetch | None = None) -> list[dict]:
    """조건에 지금 맞는 종목 상위 top개(기록하지 않는다)."""
    if c.kind == "surge":
        found = surge_scan(rows, c)
    elif c.kind == "custom":
        found = custom_scan(rows, c, ta, cfg.user_conditions.ta_scan_max)
    else:
        found = gradual_scan(rows, c, fetch or make_fetch(provider or _provider(cfg), c))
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
