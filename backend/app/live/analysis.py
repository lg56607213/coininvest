"""코인 한 종목의 기법별 분석 (코인 상세 화면 '기법 분석', GET /api/symbol/{symbol}/analysis).

확정 1시간봉과 실시간 관측값으로 기법마다 "지금 상태(수치)"와 "통념상 해석" 한 줄을 만든다.
- 수치는 모두 관측값이다. 값이 없으면 그 줄을 빼거나 '판단 불가'로 둔다(추정해서 채우지 않는다).
- 해석은 그 기법이 통념상 어떻게 읽히는지이며 예측·확률·매매 지시가 아니다.
- 지표 정의는 app.common.indicators, 매물대는 research.ta_frequency.volume_profile_poc 를 그대로 쓴다.
기준값은 configs/default.yaml 의 research.ta(지표)와 live.analysis(판정 창·문턱)다.
"""
from __future__ import annotations

import numpy as np

from app.common.config import AnalysisCfg, TaResearchCfg
from app.research.ta_frequency import volume_profile_poc

H1 = 3_600_000
CAVEAT = "통념상 해석이며 예측이 아닙니다. 과거에 실제로 어땠는지(실측 비율)는 투자기법 메뉴에서 봅니다."


def _pct(a: float, b: float) -> float:
    return (a / b - 1) * 100


def _f(v: float) -> str:
    a = abs(v)
    return f"{v:.1f}" if a >= 1000 else f"{v:.4f}" if a >= 1 else f"{v:.5f}" if a >= 0.01 else f"{v:.4g}"


def _sec(key: str, title: str, state: str, tone: str, facts: list[str], reading: str) -> dict:
    return {"key": key, "title": title, "state": state, "tone": tone, "facts": [x for x in facts if x], "reading": reading}


def _na(key: str, title: str, why: str) -> dict:
    return _sec(key, title, "판단 불가", "na", [why], "")


def _last_cross(a: list, b: list, end: int, lookback: int) -> tuple[int, str] | None:
    """end 이전 lookback 봉 안에서 a가 b를 마지막으로 가로지른 곳: (몇 봉 전, 'up'|'down')."""
    for i in range(end, max(end - lookback, 0), -1):
        if None in (a[i], b[i], a[i - 1], b[i - 1]):
            return None
        if a[i] > b[i] and a[i - 1] <= b[i - 1]:
            return end - i, "up"
        if a[i] < b[i] and a[i - 1] >= b[i - 1]:
            return end - i, "down"
    return None


# ---- 기법별 ------------------------------------------------------------------------
def ma_section(close: float, ind: dict, i: int, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    f, s, l = ind["ma_f"][i], ind["ma_s"][i], ind["ma_l"][i]
    if f is None or s is None:
        return _na("ma", "이동평균선", f"확정 1시간봉이 {ta.ma_slow}개보다 적습니다")
    facts = [f"종가 {_f(close)} · {ta.ma_fast}선 {_f(f)}({_pct(close, f):+.1f}%) · {ta.ma_slow}선 {_f(s)}({_pct(close, s):+.1f}%)"
             + (f" · {ta.ma_long}선 {_f(l)}({_pct(close, l):+.1f}%)" if l is not None else f" · {ta.ma_long}선 없음(봉 부족)")]
    x = _last_cross(ind["ma_f"], ind["ma_s"], i, c.cross_lookback_bars)
    if x:
        facts.append(f"{x[0]}시간 전 {ta.ma_fast}선이 {ta.ma_slow}선을 {'위로(골든크로스)' if x[1] == 'up' else '아래로(데드크로스)'} 지났습니다")
    if l is not None and close > f > s > l:
        return _sec("ma", "이동평균선", "정배열 (종가 > 단기 > 중기 > 장기)", "up", facts,
                    "통념상 상승 추세가 이어지는 배열로 봅니다. 종가가 단기선에서 멀수록 되돌림 여지도 크다고 봅니다.")
    if l is not None and close < f < s < l:
        return _sec("ma", "이동평균선", "역배열 (종가 < 단기 < 중기 < 장기)", "down", facts,
                    "통념상 하락 추세가 이어지는 배열로 봅니다.")
    if close > f and close > s:
        return _sec("ma", "이동평균선", "종가가 단기·중기선 위", "up", facts,
                    "통념상 단기 흐름은 위쪽이지만 선들의 배열은 아직 정렬되지 않았습니다.")
    if close < f and close < s:
        return _sec("ma", "이동평균선", "종가가 단기·중기선 아래", "down", facts,
                    "통념상 단기 흐름은 아래쪽이지만 선들의 배열은 아직 정렬되지 않았습니다.")
    return _sec("ma", "이동평균선", "혼조 (선 사이에 끼어 있음)", "neutral", facts, "통념상 방향이 정해지지 않은 구간으로 봅니다.")


def bb_section(close: float, ind: dict, i: int, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    up, lo, mid = ind["bb_up"][i], ind["bb_lo"][i], ind["bb_mid"][i]
    if None in (up, lo, mid) or up <= lo:
        return _na("bb", "볼린저밴드", f"확정 1시간봉이 {ta.bb_len}개보다 적습니다")
    pb = (close - lo) / (up - lo)
    width = (up - lo) / mid * 100
    past = [(u - d) / m * 100 for u, d, m in zip(ind["bb_up"][max(0, i - c.bw_lookback_bars):i],
                                                 ind["bb_lo"][max(0, i - c.bw_lookback_bars):i],
                                                 ind["bb_mid"][max(0, i - c.bw_lookback_bars):i])
            if None not in (u, d, m) and m]
    facts = [f"상단 {_f(up)} · 중심 {_f(mid)} · 하단 {_f(lo)} · 종가 위치 %b {pb:.2f} (0=하단, 1=상단)"]
    squeeze = ""
    if len(past) >= c.bw_lookback_bars // 2:
        rank = sum(w <= width for w in past) / len(past) * 100
        facts.append(f"밴드 폭 {width:.1f}% — 직전 {len(past)}시간 중 하위 {rank:.0f}% 수준")
        squeeze = (" 밴드 폭이 좁아진 상태(수축)라 통념상 큰 움직임 전 단계로 봅니다." if rank <= c.squeeze_pctl
                   else " 밴드 폭이 넓어진 상태(확장)라 통념상 변동이 이미 진행 중으로 봅니다." if rank >= c.expand_pctl else "")
    if close > up:
        return _sec("bb", "볼린저밴드", "상단 밴드 위", "up", facts,
                    "통념상 강한 추세(밴드 타기) 또는 단기 과열 두 가지로 읽습니다." + squeeze)
    if close < lo:
        return _sec("bb", "볼린저밴드", "하단 밴드 아래", "down", facts,
                    "통념상 강한 하락 추세 또는 과매도 반등 대기 두 가지로 읽습니다." + squeeze)
    half = "중심선 위" if close >= mid else "중심선 아래"
    return _sec("bb", "볼린저밴드", f"밴드 안 ({half})", "up" if close >= mid else "down", facts,
                f"통념상 {half}는 {'매수 쪽' if close >= mid else '매도 쪽'} 우위 구간으로 봅니다." + squeeze)


def rsi_section(ind: dict, i: int, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    r = ind["rsi"][i]
    if r is None:
        return _na("rsi", f"RSI({ta.rsi_len})", "확정 1시간봉이 모자랍니다")
    recent = [x for x in ind["rsi"][max(0, i - c.cross_lookback_bars):i + 1] if x is not None]
    facts = [f"현재 {r:.1f} · 최근 {len(recent)}시간 범위 {min(recent):.1f} ~ {max(recent):.1f} (기준 과매수 {ta.rsi_high:g} / 과매도 {ta.rsi_low:g})"]
    if r >= ta.rsi_high:
        return _sec("rsi", f"RSI({ta.rsi_len})", f"과매수 구간 ({r:.1f})", "hot", facts,
                    "통념상 단기 과열로 봅니다. 강한 추세에서는 과매수 상태가 오래 이어지기도 합니다.")
    if r <= ta.rsi_low:
        return _sec("rsi", f"RSI({ta.rsi_len})", f"과매도 구간 ({r:.1f})", "cold", facts,
                    "통념상 단기 과매도로 봅니다. 하락 추세에서는 과매도 상태가 오래 이어지기도 합니다.")
    if max(recent) >= ta.rsi_high:
        return _sec("rsi", f"RSI({ta.rsi_len})", f"과매수에서 내려옴 ({r:.1f})", "down", facts, "통념상 과열이 식는 중으로 봅니다.")
    if min(recent) <= ta.rsi_low:
        return _sec("rsi", f"RSI({ta.rsi_len})", f"과매도에서 올라옴 ({r:.1f})", "up", facts, "통념상 과매도에서 회복 중으로 봅니다.")
    return _sec("rsi", f"RSI({ta.rsi_len})", f"중립 ({r:.1f})", "up" if r >= 50 else "down", facts,
                f"통념상 50 {'위는 매수' if r >= 50 else '아래는 매도'} 쪽 힘이 조금 더 센 상태로 봅니다.")


def macd_section(ind: dict, i: int, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    m, s, h = ind["macd"][i], ind["macd_sig"][i], ind["macd_hist"][i]
    title = f"MACD({ta.macd_fast}, {ta.macd_slow}, {ta.macd_signal})"
    if None in (m, s, h):
        return _na("macd", title, "확정 1시간봉이 모자랍니다")
    facts = [f"MACD {m:.4g} · 시그널 {s:.4g} · 막대 {h:+.4g}"]
    x = _last_cross(ind["macd"], ind["macd_sig"], i, c.cross_lookback_bars)
    if x:
        facts.append(f"{x[0]}시간 전 시그널선을 {'위로' if x[1] == 'up' else '아래로'} 지났습니다")
    hs = [v for v in ind["macd_hist"][max(0, i - 3):i + 1] if v is not None]
    grow = len(hs) >= 3 and all(abs(hs[k]) > abs(hs[k - 1]) for k in range(1, len(hs)))
    fade = len(hs) >= 3 and all(abs(hs[k]) < abs(hs[k - 1]) for k in range(1, len(hs)))
    tail = " 막대가 커지는 중이라 통념상 그 방향 힘이 붙는 것으로 봅니다." if grow else \
        " 막대가 줄어드는 중이라 통념상 그 방향 힘이 약해지는 것으로 봅니다." if fade else ""
    if m > s:
        return _sec("macd", title, "시그널선 위" + (" · 0선 위" if m > 0 else " · 0선 아래"), "up", facts,
                    "통념상 상승 쪽 흐름으로 봅니다." + tail)
    return _sec("macd", title, "시그널선 아래" + (" · 0선 위" if m > 0 else " · 0선 아래"), "down", facts,
                "통념상 하락 쪽 흐름으로 봅니다." + tail)


def vp_section(o: dict[str, np.ndarray], ta: TaResearchCfg) -> dict:
    n, w = len(o["close"]), ta.vp_window_h
    if n < w:
        return _na("vp", "매물대 분석", f"확정 1시간봉이 {w}개(7일)보다 적습니다 (현재 {n}개)")
    poc = volume_profile_poc(o["high"], o["low"], o["close"], o["turnover"], w, ta.vp_bin_pct)[-1]
    if not np.isfinite(poc):
        return _na("vp", "매물대 분석", "가격 구간이 너무 많아 계산하지 않았습니다")
    close = float(o["close"][-1])
    tp = (o["high"][-w:] + o["low"][-w:] + o["close"][-w:]) / 3
    to = o["turnover"][-w:]
    total = float(to.sum())
    below = float(to[tp < close].sum()) / total * 100 if total > 0 else None
    d = _pct(close, float(poc))
    facts = [f"최근 {w}시간 최대 매물대(가장 많이 거래된 가격대) {_f(float(poc))} · 현재가는 그보다 {d:+.1f}%",
             None if below is None else f"최근 {w}시간 거래대금의 {below:.0f}%가 현재가 아래, {100 - below:.0f}%가 현재가 위에서 거래됐습니다"]
    if d > ta.vp_bin_pct:
        return _sec("vp", "매물대 분석", "최대 매물대 위", "up", facts,
                    "통념상 최대 매물대가 아래에서 지지 역할을 한다고 봅니다. 위쪽에 쌓인 물량이 적을수록 저항이 약하다고 봅니다.")
    if d < -ta.vp_bin_pct:
        return _sec("vp", "매물대 분석", "최대 매물대 아래", "down", facts,
                    "통념상 최대 매물대가 위에서 저항 역할을 한다고 봅니다(본전 매도 물량).")
    return _sec("vp", "매물대 분석", "최대 매물대 부근", "neutral", facts, "통념상 매수·매도가 가장 많이 부딪힌 가격대라 방향이 갈리는 자리로 봅니다.")


def channel_section(o: dict[str, np.ndarray], ta: TaResearchCfg) -> dict:
    w = ta.donchian_h
    if len(o["close"]) < w + 1:
        return _na("channel", "가격 채널", f"확정 1시간봉이 {w + 1}개보다 적습니다")
    hi, lo, close = float(o["high"][-w - 1:-1].max()), float(o["low"][-w - 1:-1].min()), float(o["close"][-1])
    pos = (close - lo) / (hi - lo) * 100 if hi > lo else None
    facts = [f"직전 {w}시간 최고 {_f(hi)}({_pct(close, hi):+.1f}%) · 최저 {_f(lo)}({_pct(close, lo):+.1f}%)"
             + ("" if pos is None else f" · 범위 안 위치 {pos:.0f}%")]
    if close > hi:
        return _sec("channel", "가격 채널", f"{w // 24}일 최고가 돌파", "up", facts, "통념상 추세 돌파로 봅니다. 돌파 뒤 되돌림(가짜 돌파)도 흔합니다.")
    if close < lo:
        return _sec("channel", "가격 채널", f"{w // 24}일 최저가 이탈", "down", facts, "통념상 하락 돌파로 봅니다.")
    return _sec("channel", "가격 채널", f"{w // 24}일 범위 안" + ("" if pos is None else f" (아래에서 {pos:.0f}% 지점)"), "neutral", facts,
                "통념상 범위 위쪽에 가까울수록 돌파 시도, 아래쪽에 가까울수록 지지 시험 구간으로 봅니다.")


def swings(high: np.ndarray, low: np.ndarray, pct: float) -> list[dict]:
    """고가·저가가 pct% 이상 되돌릴 때마다 전환점을 찍는다(지그재그). 마지막 점은 아직 진행 중(provisional)."""
    if len(high) < 2:
        return []
    k = pct / 100
    piv: list[dict] = []
    direction = 0
    hi_i, lo_i = 0, 0
    cur = 0
    for i in range(1, len(high)):
        if direction == 0:
            if high[i] > high[hi_i]:
                hi_i = i
            if low[i] < low[lo_i]:
                lo_i = i
            if high[i] >= low[lo_i] * (1 + k) and lo_i < i:
                piv.append({"i": lo_i, "kind": "L", "price": float(low[lo_i])})
                direction, cur = 1, i
            elif low[i] <= high[hi_i] * (1 - k) and hi_i < i:
                piv.append({"i": hi_i, "kind": "H", "price": float(high[hi_i])})
                direction, cur = -1, i
        elif direction == 1:
            if high[i] > high[cur]:
                cur = i
            elif low[i] <= high[cur] * (1 - k):
                piv.append({"i": cur, "kind": "H", "price": float(high[cur])})
                direction, cur = -1, i
        else:
            if low[i] < low[cur]:
                cur = i
            elif high[i] >= low[cur] * (1 + k):
                piv.append({"i": cur, "kind": "L", "price": float(low[cur])})
                direction, cur = 1, i
    if direction:
        piv.append({"i": cur, "kind": "H" if direction == 1 else "L",
                    "price": float(high[cur] if direction == 1 else low[cur]), "provisional": True})
    return piv


def impulse_rules(p: list[dict]) -> dict | None:
    """전환점 6개(0~5)를 5파 충격파로 볼 때 엘리어트 기본 규칙 3개의 충족 여부. 방향은 첫 점이 저점이면 상승."""
    if len(p) < 6:
        return None
    p = p[-6:]
    sgn = 1 if p[0]["kind"] == "L" else -1
    v = [sgn * x["price"] for x in p]
    w1, w3, w5 = v[1] - v[0], v[3] - v[2], v[5] - v[4]
    rules = [("2파가 1파 시작점을 넘지 않음", v[2] > v[0]), ("3파가 1·3·5파 중 가장 짧지 않음", not (w3 < w1 and w3 < w5)),
             ("4파가 1파 끝과 겹치지 않음", v[4] > v[1])]
    return {"direction": "상승" if sgn == 1 else "하락", "rules": rules, "met": sum(ok for _, ok in rules)}


def wave_section(o: dict[str, np.ndarray], times: list[int], c: AnalysisCfg) -> dict:
    n = min(len(o["close"]), c.swing_bars)
    piv = swings(o["high"][-n:], o["low"][-n:], c.swing_pct)
    title = "파동 구조 (엘리어트 관점)"
    if len(piv) < 3:
        return _na("wave", title, f"최근 {n}시간 안에 {c.swing_pct:g}% 이상 되돌린 전환점이 3개 미만입니다")
    t0 = len(times) - n
    last = piv[-5:]
    facts = ["최근 전환점: " + " → ".join(f"{'고' if x['kind'] == 'H' else '저'} {_f(x['price'])}" + ("(진행 중)" if x.get("provisional") else "")
                                      for x in last)]
    # 구조 비교는 확정된 전환점으로 한다. 진행 중인 점은 이미 직전 고점(저점)을 넘어선 경우에만 넣는다
    done = [x for x in piv if not x.get("provisional")]
    his = [x["price"] for x in done if x["kind"] == "H"]
    los = [x["price"] for x in done if x["kind"] == "L"]
    tip = piv[-1] if piv[-1].get("provisional") else None
    if tip and tip["kind"] == "H" and his and tip["price"] > his[-1]:
        his.append(tip["price"])
    if tip and tip["kind"] == "L" and los and tip["price"] < los[-1]:
        los.append(tip["price"])
    his, los = his[-2:], los[-2:]
    up = len(his) == 2 and len(los) == 2 and his[1] > his[0] and los[1] > los[0]
    dn = len(his) == 2 and len(los) == 2 and his[1] < his[0] and los[1] < los[0]
    r = impulse_rules(piv)
    if r:
        facts.append(f"최근 전환점 6개를 {r['direction']} 5파로 세면 기본 규칙 3개 중 {r['met']}개 충족 — "
                     + ", ".join(f"{name} {'○' if ok else '×'}" for name, ok in r["rules"]))
    else:
        facts.append("전환점이 6개보다 적어 5파 규칙은 따져 보지 않았습니다")
    facts.append(f"전환점 기준: 1시간봉 고가·저가가 {c.swing_pct:g}% 이상 되돌릴 때 (최근 {n}시간)")
    note = " 엘리어트 파동은 사람마다 다르게 세는 해석 기법이라, 여기서는 전환점을 기계적으로 찍고 기본 규칙만 대조합니다."
    state, tone = ("고점·저점이 함께 높아지는 구조", "up") if up else ("고점·저점이 함께 낮아지는 구조", "down") if dn \
        else ("고점·저점 방향이 엇갈림", "neutral")
    reading = ("통념상 상승 파동이 이어지는 구조로 봅니다." if up else "통념상 하락 파동이 이어지는 구조로 봅니다." if dn
               else "통념상 방향이 정해지지 않은(조정·횡보) 구조로 봅니다.") + note
    return {**_sec("wave", title, state, tone, facts, reading),
            "pivots": [{"ts": times[t0 + x["i"]], "kind": x["kind"], "price": x["price"],
                        "provisional": bool(x.get("provisional"))} for x in piv[-8:]]}


def flow_section(o: dict[str, np.ndarray], times: list[int], oi: dict[int, float], row: dict, c: AnalysisCfg) -> dict:
    """매수세: 최근 flow_bars 시간의 가격 계단·거래대금·미결제약정 흐름 + 지금 1시간 가격·OI 조합."""
    n = c.flow_bars
    facts: list[str] = []
    score_up = score_dn = 0
    if len(o["close"]) >= n:
        op, cl, lo, to = o["open"][-n:], o["close"][-n:], o["low"][-n:], o["turnover"][-n:]
        h = n // 2
        rise = _pct(float(cl[-1]), float(op[0]))
        ups = int((cl > op).sum())
        facts.append(f"최근 {n}시간 {rise:+.1f}% · 양봉 {ups}개 / 음봉 {n - ups}개 · 한 봉 최대 상승 {max(_pct(float(a), float(b)) for a, b in zip(cl, op)):+.1f}%"
                     f" · 저점 {'높아짐' if lo[h:].min() > lo[:h].min() else '낮아짐'}")
        if to[:h].sum() > 0:
            tr = float(to[h:].sum() / to[:h].sum())
            facts.append(f"뒤쪽 {n - h}시간 거래대금이 앞쪽 {h}시간의 {tr:.1f}배")
        score_up += (rise > 0) + (ups > n / 2)
        score_dn += (rise < 0) + (ups < n / 2)
        pts = [oi.get(t) for t in times[-n - 1:]] if len(times) > n else []
        if pts and None not in pts and pts[0] > 0:
            oi_pct = _pct(pts[-1], pts[0])
            oi_ups = sum(pts[k] > pts[k - 1] for k in range(1, len(pts)))
            facts.append(f"미결제약정 {n}시간 {oi_pct:+.1f}% · 늘어난 시간 {oi_ups}/{n}")
            score_up += oi_pct > 0 and rise > 0
            score_dn += oi_pct < 0 and rise < 0
        else:
            facts.append(f"미결제약정 {n}시간 흐름: 저장된 1시간 표본이 모자라 판단 불가")
    ch1, oi1 = row.get("chg_1h"), row.get("oi_chg_1h")
    combo = ""
    if ch1 is not None and oi1 is not None:
        facts.append(f"지금 1시간: 가격 {ch1:+.2f}% · 미결제약정 {oi1:+.2f}%")
        combo = ("가격↑·미결제약정↑ 조합은 통념상 새 매수 포지션이 들어오는 것으로 봅니다." if ch1 > 0 and oi1 > 0 else
                 "가격↑·미결제약정↓ 조합은 통념상 숏 청산(되사기)으로 오르는 것으로 보며 새 매수세는 약하다고 봅니다." if ch1 > 0 else
                 "가격↓·미결제약정↑ 조합은 통념상 새 매도 포지션이 들어오는 것으로 봅니다." if oi1 > 0 else
                 "가격↓·미결제약정↓ 조합은 통념상 롱 청산(포지션 정리)으로 내리는 것으로 봅니다.") if ch1 != 0 and oi1 != 0 else ""
    rv, rvr = row.get("rvol_1h"), row.get("rvol_1h_recent")
    if rv is not None:
        facts.append(f"1시간 거래대금이 평소(14일)의 {rv:.1f}배" + (f", 최근 24시간의 {rvr:.1f}배" if rvr is not None else ""))
    f, fh, fl = row.get("funding"), row.get("funding_high"), row.get("funding_low")
    if f is not None:
        hot = " — 90일 상위 1% 이상(롱 쏠림)" if fh is not None and f >= fh else " — 90일 하위 1% 이하(숏 쏠림)" if fl is not None and f <= fl else ""
        facts.append(f"펀딩비 {f * 100:.4f}%{hot}")
    if not facts:
        return _na("flow", "매수세 (가격·거래대금·미결제약정)", "실시간 값과 확정봉이 아직 없습니다")
    state, tone = ("매수세가 이어지는 흐름", "up") if score_up >= 2 and score_up > score_dn else \
        ("매도세가 이어지는 흐름", "down") if score_dn >= 2 and score_dn > score_up else ("뚜렷한 쏠림 없음", "neutral")
    return _sec("flow", "매수세 (가격·거래대금·미결제약정)", state, tone, facts,
                combo or "가격과 미결제약정이 함께 늘면 통념상 새 포지션 유입, 가격만 오르고 미결제약정이 줄면 청산성 상승으로 봅니다.")


def _roll(a: np.ndarray, n: int, fn) -> np.ndarray:
    """길이 n 창의 최대·최소. 앞쪽 n-1개는 NaN(값을 지어내지 않는다)."""
    out = np.full(len(a), np.nan)
    if len(a) >= n:
        out[n - 1:] = fn(np.lib.stride_tricks.sliding_window_view(a, n), axis=1)
    return out


def _sma(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(a), np.nan)
    if len(a) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(a, n).mean(axis=1)   # NaN이 낀 창은 NaN으로 남는다
    return out


def stoch_section(o: dict[str, np.ndarray], c: AnalysisCfg) -> dict:
    n, m = c.stoch_len, c.stoch_smooth
    title = f"스토캐스틱({n}, {m}, {m})"
    if len(o["close"]) < n + 2 * m:
        return _na("stoch", title, f"확정봉이 {n + 2 * m}개보다 적습니다")
    hh, ll = _roll(o["high"], n, np.max), _roll(o["low"], n, np.min)
    with np.errstate(invalid="ignore", divide="ignore"):
        raw = np.where(hh > ll, (o["close"] - ll) / (hh - ll) * 100, np.nan)
    k = _sma(raw, m)
    d = _sma(k, m)
    if not (np.isfinite(k[-1]) and np.isfinite(d[-1])):
        return _na("stoch", title, "최근 고가와 저가가 같아 계산할 수 없습니다")
    kv, dv = float(k[-1]), float(d[-1])
    facts = [f"%K {kv:.1f} · %D {dv:.1f} (기준 과매수 {c.stoch_high:g} / 과매도 {c.stoch_low:g})"]
    x = _last_cross([None if not np.isfinite(v) else float(v) for v in k], [None if not np.isfinite(v) else float(v) for v in d],
                    len(k) - 1, c.cross_lookback_bars)
    if x:
        facts.append(f"{x[0]}봉 전 %K가 %D를 {'위로' if x[1] == 'up' else '아래로'} 지났습니다")
    side = "%K가 %D 위" if kv > dv else "%K가 %D 아래"
    if kv >= c.stoch_high:
        return _sec("stoch", title, f"과매수 구간 ({kv:.0f}) · {side}", "hot", facts,
                    "통념상 단기 과열로 봅니다. 과매수 구간에서 %K가 %D 아래로 내려오면 힘이 꺾이는 것으로 읽습니다.")
    if kv <= c.stoch_low:
        return _sec("stoch", title, f"과매도 구간 ({kv:.0f}) · {side}", "cold", facts,
                    "통념상 단기 과매도로 봅니다. 과매도 구간에서 %K가 %D 위로 올라오면 반등 시도로 읽습니다.")
    return _sec("stoch", title, f"중립 ({kv:.0f}) · {side}", "up" if kv > dv else "down", facts,
                f"통념상 %K가 %D {'위면 단기 힘이 위쪽' if kv > dv else '아래면 단기 힘이 아래쪽'}으로 봅니다.")


def ichimoku_section(o: dict[str, np.ndarray], c: AnalysisCfg) -> dict:
    t, kj, sp = c.ichimoku_tenkan, c.ichimoku_kijun, c.ichimoku_span
    title = f"일목균형표({t}, {kj}, {sp})"
    need = sp + kj
    if len(o["close"]) < need:
        return _na("ichimoku", title, f"확정봉이 {need}개보다 적습니다 (현재 {len(o['close'])}개)")
    mid = lambda n: (_roll(o["high"], n, np.max) + _roll(o["low"], n, np.min)) / 2
    tenkan, kijun, span_b = mid(t), mid(kj), mid(sp)
    span_a = (tenkan + kijun) / 2
    close = float(o["close"][-1])
    a, b = float(span_a[-1 - kj]), float(span_b[-1 - kj])       # 지금 봉 위치의 구름 = kj봉 전에 계산된 값
    top, bot = max(a, b), min(a, b)
    tv, kv = float(tenkan[-1]), float(kijun[-1])
    facts = [f"전환선 {_f(tv)} · 기준선 {_f(kv)} · 구름 {_f(bot)} ~ {_f(top)} · 종가 {_f(close)}",
             f"전환선이 기준선 {'위' if tv > kv else '아래' if tv < kv else '와 같음'} · 지금 구름은 {'양운(선행1 > 선행2)' if a >= b else '음운(선행1 < 선행2)'}"]
    back = float(o["close"][-1 - kj])
    facts.append(f"후행스팬: 지금 종가가 {kj}봉 전 종가 {_f(back)}보다 {'높음' if close > back else '낮음'}")
    if close > top:
        return _sec("ichimoku", title, "종가가 구름 위" + (" · 전환선 > 기준선" if tv > kv else " · 전환선 < 기준선"), "up", facts,
                    "통념상 구름 위는 상승 추세 구간이고 구름이 아래에서 지지 역할을 한다고 봅니다.")
    if close < bot:
        return _sec("ichimoku", title, "종가가 구름 아래" + (" · 전환선 > 기준선" if tv > kv else " · 전환선 < 기준선"), "down", facts,
                    "통념상 구름 아래는 하락 추세 구간이고 구름이 위에서 저항 역할을 한다고 봅니다.")
    return _sec("ichimoku", title, "종가가 구름 안", "neutral", facts, "통념상 구름 안은 방향이 정해지지 않은 구간으로 봅니다.")


def fib_section(o: dict[str, np.ndarray], c: AnalysisCfg) -> dict:
    """직전에 끝난 구간(확정 전환점 2개 사이)을 지금 가격이 얼마나 되돌렸는지."""
    title = "피보나치 되돌림"
    n = min(len(o["close"]), c.swing_bars)
    done = [x for x in swings(o["high"][-n:], o["low"][-n:], c.swing_pct) if not x.get("provisional")]
    if len(done) < 2:
        return _na("fib", title, f"최근 {n}봉 안에 {c.swing_pct:g}% 이상 되돌린 확정 전환점이 2개 미만입니다")
    p0, p1 = done[-2]["price"], done[-1]["price"]
    close = float(o["close"][-1])
    up = p1 > p0
    leg = abs(p1 - p0)
    ratio = (p1 - close) / (p1 - p0)
    name = "상승" if up else "하락"
    facts = [f"직전 {name} 구간 {_f(p0)} → {_f(p1)} ({_pct(p1, p0):+.1f}%) · 지금 {_f(close)} = 그 구간의 {ratio * 100:.0f}% 되돌림",
             "되돌림 가격: " + " · ".join(f"{lv * 100:g}% {_f(p1 - (p1 - p0) * lv)}" for lv in c.fib_levels)]
    if leg <= 0:
        return _na("fib", title, "직전 구간의 시작과 끝 가격이 같습니다")
    if ratio < 0:
        return _sec("fib", title, f"직전 {name} 구간 끝을 넘어 진행 중", "up" if up else "down", facts,
                    f"통념상 되돌림 없이 {name} 구간이 이어지는 상태로 봅니다.")
    if ratio >= 1:
        return _sec("fib", title, f"직전 {name} 구간을 전부 되돌림 ({ratio * 100:.0f}%)", "down" if up else "up", facts,
                    f"통념상 직전 {name} 구간이 무효가 된 것으로 봅니다.")
    if ratio < c.fib_shallow:
        return _sec("fib", title, f"얕은 되돌림 ({ratio * 100:.0f}%)", "up" if up else "down", facts,
                    f"통념상 {c.fib_shallow * 100:g}%보다 덜 되돌리면 직전 {name} 힘이 강하게 남아 있다고 봅니다.")
    if ratio > c.fib_deep:
        return _sec("fib", title, f"깊은 되돌림 ({ratio * 100:.0f}%)", "down" if up else "up", facts,
                    f"통념상 {c.fib_deep * 100:g}%보다 깊게 되돌리면 직전 {name} 구간의 힘이 많이 약해진 것으로 봅니다.")
    return _sec("fib", title, f"중간 되돌림 ({ratio * 100:.0f}%)", "neutral", facts,
                f"통념상 {c.fib_shallow * 100:g}~{c.fib_deep * 100:g}% 구간은 되돌림이 멈추는지 지켜보는 자리로 봅니다.")


# ---- 조립 --------------------------------------------------------------------------
def _arrays(bars: list) -> dict[str, np.ndarray]:
    return {name: np.array([b[j] for b in bars], dtype=float)
            for j, name in ((1, "open"), (2, "high"), (3, "low"), (4, "close"), (5, "turnover"))}


def frame(k: dict, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    """한 주기(k = KlineService.get 응답)의 확정봉으로 지표 기법만 적용한 요약. 주기별 대조 표의 한 열."""
    bars = k["bars"]
    base = {"interval": k["interval"], "bars": len(bars), "gaps": k["gaps"], "notes": k["notes"],
            "as_of_ms": bars[-1][0] + k["interval_ms"] if bars else None}
    if k["stale"]:
        return {**base, "cells": {}, "error": "데이터 지연 — 분석 불가"}
    if len(bars) < 2:
        return {**base, "cells": {}, "error": "확정봉이 없습니다"}
    i = len(bars) - 1
    ind = {key: v[:len(bars)] for key, v in k["ind"].items()}
    o = _arrays(bars)
    close = float(o["close"][-1])
    secs = [ma_section(close, ind, i, ta, c), bb_section(close, ind, i, ta, c), rsi_section(ind, i, ta, c),
            macd_section(ind, i, ta, c), stoch_section(o, c), ichimoku_section(o, c)]
    return {**base, "close": close, "cells": {s["key"]: {"title": s["title"], "state": s["state"], "tone": s["tone"]} for s in secs},
            "error": None}


def analyze(k: dict, oi: dict[int, float], row: dict | None, ta: TaResearchCfg, c: AnalysisCfg) -> dict:
    """k = KlineService.get(symbol, '60', …) 응답. 진행 중 봉은 빼고 확정봉만 쓴다."""
    bars = k["bars"]
    row = row or {}
    base = {"symbol": k["symbol"], "interval": k["interval"], "bars": len(bars), "gaps": k["gaps"], "notes": k["notes"],
            "stale": k["stale"], "caveat": CAVEAT, "as_of_ms": bars[-1][0] + k["interval_ms"] if bars else None}
    if k["stale"]:
        return {**base, "sections": [], "error": "데이터 지연 — 분석 불가"}
    if len(bars) < 2:
        return {**base, "sections": [], "error": "확정 1시간봉이 없어 분석할 수 없습니다"}
    i = len(bars) - 1                                   # 지표 배열에서 마지막 확정봉 위치(진행 중 봉은 그 뒤)
    ind = {key: v[:len(bars)] for key, v in k["ind"].items()}
    o = _arrays(bars)
    times = [b[0] for b in bars]
    close = float(o["close"][-1])
    oi_at_open = {t: v for t, v in oi.items()}
    sections = [flow_section(o, [t + k["interval_ms"] for t in times], oi_at_open, row, c),
                ma_section(close, ind, i, ta, c), bb_section(close, ind, i, ta, c), rsi_section(ind, i, ta, c),
                macd_section(ind, i, ta, c), stoch_section(o, c), ichimoku_section(o, c), vp_section(o, ta), channel_section(o, ta),
                wave_section(o, times, c), fib_section(o, c)]
    return {**base, "close": close, "price": row.get("price"), "sections": sections, "error": None}
