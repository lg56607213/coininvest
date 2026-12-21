"""선행 관측 (AI투자조언용). 사용자의 2026-12-16 지시: "여기 금액을 확인하고 들어가자는 얘기가 많은데 확인하면 이미 늦다",
"거래대금이 증가하면서 상승이 이뤄지고 있다(3분봉 5개)", "가격이 밀릴 때 거래금액이 더 컸다 → 다음에 그 가격이 오면 저항선이 두껍다고 보고 숏 진입 금액을 제안".

여기서 계산하는 것은 모두 확정봉에서 센 사실이다(예측·점수가 아니다). 기준값은 configs/default.yaml live.advice.lead_* · zone_*.
- run_facts : 짧은 봉(3분) 최근 N개의 방향과, 그 N개 거래대금이 직전 N개보다 늘었는지.
- flow_facts: 최근 구간에서 내린 봉과 오른 봉의 봉당 거래대금 비교(밀릴 때 거래가 더 컸는가).
- zones     : 거래가 유난히 컸던 봉의 몸통 가격대. 내린 봉이면 저항 후보(매도가 몰림), 오른 봉이면 지지 후보. 이미 종가로 뚫린 곳은 뺀다.
봉이 모자라거나 빠진 봉이 있으면 값을 지어내지 않고 state = None(판단 불가)으로 둔다.
bars = [open_time, open, high, low, close, turnover] (오래된 → 최신).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import median

from app.common.config import AdviceCfg

KST = timezone(timedelta(hours=9))
DIR = {"up": "상승", "down": "하락", "mixed": "방향 뚜렷하지 않음"}
VOL = {"more": "거래 늘며", "less": "거래 줄며", "same": "거래 비슷한 채"}
ALIGN = {"with": "선행 흐름이 포지션 방향과 같음", "against": "선행 흐름이 포지션과 반대", "none": "선행 흐름이 뚜렷하지 않음"}


def _g(v: float | None) -> str:
    return "없음" if v is None else f"{v:.6g}"


def _kst(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, KST).strftime("%m-%d %H:%M")


def _contiguous(bars: list, iv: int) -> bool:
    return all(bars[i][0] - bars[i - 1][0] == iv for i in range(1, len(bars)))


def run_facts(bars: list, c: AdviceCfg) -> dict:
    """최근 lead_run_bars 개 봉: 같은 방향 봉 수·가격 변화·거래대금(직전 같은 개수 대비)."""
    n = c.lead_run_bars
    out: dict = {"state": None, "dir": None, "vol": None, "bars": n, "up": None, "down": None, "chg_pct": None,
                 "vol_ratio": None, "vol_steps": None, "end_ms": None}
    seg = bars[-2 * n:]
    if len(seg) < 2 * n or not _contiguous(seg, c.lead_interval_ms):
        return out
    prev, cur = seg[:n], seg[n:]
    pv, cv = sum(b[5] for b in prev), sum(b[5] for b in cur)
    if pv <= 0 or cur[0][1] <= 0:
        return out
    up, down = sum(b[4] > b[1] for b in cur), sum(b[4] < b[1] for b in cur)
    chg = (cur[-1][4] / cur[0][1] - 1) * 100
    d = "up" if up >= c.lead_run_min and chg > 0 else "down" if down >= c.lead_run_min and chg < 0 else "mixed"
    ratio = cv / pv
    v = "more" if ratio >= c.lead_vol_ratio else "less" if ratio <= 1 / c.lead_vol_ratio else "same"
    return out | {"state": f"{d}_{v}", "dir": d, "vol": v, "up": up, "down": down, "chg_pct": round(chg, 2),
                  "vol_ratio": round(ratio, 2), "vol_steps": sum(cur[i][5] > cur[i - 1][5] for i in range(1, n)),
                  "end_ms": cur[-1][0] + c.lead_interval_ms}


def flow_facts(bars: list, c: AdviceCfg) -> dict:
    """최근 lead_flow_bars 개 봉에서 내린 봉·오른 봉의 봉당 거래대금. ratio = 내린 봉 ÷ 오른 봉."""
    seg = bars[-c.lead_flow_bars:]
    out: dict = {"state": None, "bars": len(seg), "up_bars": 0, "down_bars": 0, "up_avg": None, "down_avg": None, "ratio": None}
    if len(seg) < c.lead_flow_bars or not _contiguous(seg, c.lead_interval_ms):
        return out
    ups, downs = [b[5] for b in seg if b[4] > b[1]], [b[5] for b in seg if b[4] < b[1]]
    out |= {"up_bars": len(ups), "down_bars": len(downs)}
    if not ups or not downs or sum(ups) <= 0:
        return out
    ua, da = sum(ups) / len(ups), sum(downs) / len(downs)
    ratio = da / ua
    state = "down_heavy" if ratio >= c.lead_vol_ratio else "up_heavy" if ratio <= 1 / c.lead_vol_ratio else "even"
    return out | {"state": state, "up_avg": round(ua), "down_avg": round(da), "ratio": round(ratio, 2)}


def zones(bars: list, price: float | None, c: AdviceCfg) -> list[dict]:
    """거래가 몰린 가격대. 거래대금이 구간 중앙값의 zone_vol_mult 배 이상인 봉의 몸통(시가~종가)을 쓴다.

    내린 봉 = 저항 후보(supply), 오른 봉 = 지지 후보(demand). 그 뒤 어떤 봉이 종가로 넘어선(저항) / 내려선(지지) 가격대는 뺀다.
    같은 종류끼리 겹치면 합쳐서 넓히지 않고 거래대금이 가장 큰 봉의 가격대만 남긴다(넓어지면 진입 가격으로 쓸 수 없다. bars = 겹친 봉 수).
    지금 가격에서 가까운 순으로 종류마다 zone_max 개."""
    seg = bars[-c.zone_bars_5m:]
    if price is None or price <= 0 or len(seg) < c.zone_min_bars:
        return []
    med = median(b[5] for b in seg)
    if med <= 0:
        return []
    out: list[dict] = []
    for kind in ("supply", "demand"):
        kept: list[dict] = []
        heavy = [(i, b) for i, b in enumerate(seg) if b[5] >= c.zone_vol_mult * med and ((b[4] < b[1]) if kind == "supply" else (b[4] > b[1]))]
        for i, b in sorted(heavy, key=lambda x: -x[1][5]):
            lo, hi, after = min(b[1], b[4]), max(b[1], b[4]), seg[i + 1:]
            if any((a[4] > hi) if kind == "supply" else (a[4] < lo) for a in after):
                continue                                    # 이미 종가로 뚫렸다
            same = next((z for z in kept if lo <= z["hi"] and hi >= z["lo"]), None)
            if same:
                same["bars"] += 1
                continue
            edge = lo if kind == "supply" else hi           # 지금 가격에서 먼저 만나는 가장자리
            inside = lo <= price <= hi
            if not inside and ((edge < price) if kind == "supply" else (edge > price)):
                continue                                    # 저항 후보는 위, 지지 후보는 아래에 있어야 한다
            kept.append({"kind": kind, "lo": lo, "hi": hi, "edge": edge, "turnover": round(b[5]), "x_median": round(b[5] / med, 1),
                         "ms": b[0], "bars": 1, "dist_pct": 0.0 if inside else round((edge / price - 1) * 100, 2),
                         "retests": sum((a[2] >= lo) if kind == "supply" else (a[3] <= hi) for a in after)})
        out += sorted(kept, key=lambda z: abs(z["dist_pct"]))[:c.zone_max]
    return out


def _atr_pct(bars: list, n: int) -> float | None:
    """평균 변동폭(ATR) ÷ 마지막 종가(%). advice.atr_pct 와 같은 식(순환 import 를 피하려 여기 둔다)."""
    if len(bars) < n + 1:
        return None
    trs = [max(bars[i][2] - bars[i][3], abs(bars[i][2] - bars[i - 1][4]), abs(bars[i][3] - bars[i - 1][4])) for i in range(len(bars) - n, len(bars))]
    last = bars[-1][4]
    return sum(trs) / n / last * 100 if last > 0 else None


def rejects(bars: list, price: float | None, c: AdviceCfg) -> list[dict]:
    """되밀린 가격대(2026-12-22 지시: "어느 가격만 되면 되밀림이 크다면 그 가격으로 숏을 제안").

    top: 주변 reject_pivot_bars 봉 가운데 가장 높은 고가이고, 그 뒤 reject_fwd_bars 봉 안에 5분 ATR의 reject_min_atr 배 이상 내려간 봉(되밀림).
    그런 고가들이 ATR의 reject_tol_atr 배 안에 reject_min_touches 번 이상 모이면 '위에서 되밀린 가격대'. bottom 은 위아래를 뒤집은 '아래에서 되튄 가격대'.
    처음 닿은 뒤 한 번이라도 종가로 넘어선(내려선) 곳과, 지금 가격이 이미 지나간 곳은 뺀다. 봉이 모자라면 빈 목록."""
    seg = bars[-c.zone_bars_5m:]
    atr = _atr_pct(seg, c.atr_len)
    if price is None or price <= 0 or len(seg) < c.zone_min_bars or not atr:
        return []
    k, fwd = c.reject_pivot_bars, c.reject_fwd_bars
    need, tol, med = c.reject_min_atr * atr, c.reject_tol_atr * atr, median(b[5] for b in seg)
    out: list[dict] = []
    for kind in ("top", "bottom"):
        top = kind == "top"
        piv = []
        for i in range(k, len(seg) - 1):
            win, after = seg[i - k:i + k + 1], seg[i + 1:i + 1 + fwd]
            x = seg[i][2] if top else seg[i][3]
            if x <= 0 or ((x < max(b[2] for b in win)) if top else (x > min(b[3] for b in win))):
                continue
            far = min(b[3] for b in after) if top else max(b[2] for b in after)
            back = ((x - far) / x if top else (far - x) / x) * 100
            if back >= need:
                piv.append({"i": i, "x": x, "back": back, "vol": sum(b[5] for b in after) / len(after)})
        groups: list[list[dict]] = []
        for p in sorted(piv, key=lambda p: p["x"]):
            if groups and (p["x"] / groups[-1][0]["x"] - 1) * 100 <= tol:
                groups[-1].append(p)
            else:
                groups.append([p])
        kept = []
        for g in groups:
            g.sort(key=lambda p: p["i"])
            hits = [g[0]]
            for p in g[1:]:
                if p["i"] - hits[-1]["i"] > fwd:            # 같은 되밀림을 두 번 세지 않는다
                    hits.append(p)
            if len(hits) < c.reject_min_touches:
                continue
            lo, hi = min(p["x"] for p in hits), max(p["x"] for p in hits)
            if any((a[4] > hi) if top else (a[4] < lo) for a in seg[hits[0]["i"] + 1:]):
                continue                                    # 처음 닿은 뒤 한 번이라도 종가로 뚫렸다 → '매번 되밀림'이 아니다
            if (price > hi) if top else (price < lo):
                continue
            edge = lo if top else hi                        # 지금 가격에서 먼저 닿는 가장자리
            kept.append({"kind": kind, "lo": lo, "hi": hi, "edge": edge, "touches": len(hits),
                         "back_pct": round(sum(p["back"] for p in hits) / len(hits), 2), "back_min_pct": round(min(p["back"] for p in hits), 2),
                         "vol_x": round(sum(p["vol"] for p in hits) / len(hits) / med, 1) if med > 0 else None,
                         "ms": seg[hits[-1]["i"]][0], "dist_pct": 0.0 if lo <= price <= hi else round((edge / price - 1) * 100, 2)})
        out += sorted(kept, key=lambda z: abs(z["dist_pct"]))[:c.reject_max]
    return out


def align(side: str, run: dict) -> str | None:
    """짧은 봉 흐름이 포지션 방향과 같은가: 거래가 늘며 그 방향으로 가면 with, 거래가 늘며 반대로 가면 against. 판단 불가면 None."""
    if run.get("state") is None:
        return None
    if run["vol"] != "more" or run["dir"] == "mixed":
        return "none"
    return "with" if (run["dir"] == "up") == (side == "long") else "against"


def lead_lines(run: dict, flow: dict, zs: list[dict], c: AdviceCfg, rs: list[dict] | None = None) -> list[str]:
    """선행 관측을 글로(화면·모델 문맥 공용)."""
    m = c.lead_interval_ms // 60_000
    n = c.lead_run_bars
    if run["state"] is None:
        a = f"{m}분봉 최근 {n}개: 봉이 모자라거나 빠진 봉이 있어 판단할 수 없습니다"
    else:
        a = (f"{m}분봉 최근 {n}개(~{_kst(run['end_ms'])}): {VOL[run['vol']]} {DIR[run['dir']]} — 오른 봉 {run['up']}개·내린 봉 {run['down']}개, "
             f"가격 {run['chg_pct']:+.2f}%, 거래대금은 직전 {n}개의 {run['vol_ratio']:.2f}배(봉마다 늘어난 횟수 {run['vol_steps']}/{n - 1})")
    if flow["state"] is None:
        b = f"{m}분봉 최근 {c.lead_flow_bars}개의 오른 봉·내린 봉 거래대금: 판단할 수 없습니다"
    else:
        word = {"down_heavy": "밀릴 때 거래가 더 큽니다", "up_heavy": "오를 때 거래가 더 큽니다", "even": "어느 쪽도 뚜렷이 크지 않습니다"}[flow["state"]]
        b = (f"{m}분봉 최근 {flow['bars']}개({flow['bars'] * m}분): 내린 봉 {flow['down_bars']}개 봉당 {flow['down_avg']:,} · "
             f"오른 봉 {flow['up_bars']}개 봉당 {flow['up_avg']:,} USDT — 내린 봉이 오른 봉의 {flow['ratio']:.2f}배, {word}")
    out = [a, b]
    for z in zs:
        name = "매도 거래가 몰린 가격대(저항 후보)" if z["kind"] == "supply" else "매수 거래가 몰린 가격대(지지 후보)"
        where = "지금 가격이 이 안에 있습니다" if z["dist_pct"] == 0 else f"지금 가격에서 {z['dist_pct']:+.2f}%"
        out.append(f"{name} {_g(z['lo'])}~{_g(z['hi'])}: {_kst(z['ms'])} · 거래대금 {z['turnover']:,} USDT(봉 중앙값의 {z['x_median']:g}배"
                   f"{'' if z['bars'] == 1 else f', 겹치는 큰 봉 ' + str(z['bars']) + '개'}) · {where} · 그 뒤 다시 닿은 봉 {z['retests']}개")
    if not zs:
        out.append(f"거래가 몰린 가격대: 최근 5분봉 {c.zone_bars_5m}개에서 아직 뚫리지 않은 곳을 찾지 못했습니다")
    if rs is None:
        return out
    for z in rs:
        top = z["kind"] == "top"
        name = "위에서 되밀린 가격대(숏 진입 후보)" if top else "아래에서 되튄 가격대(롱 진입 후보)"
        where = "지금 가격이 이 안에 있습니다" if z["dist_pct"] == 0 else f"지금 가격에서 {z['dist_pct']:+.2f}%"
        vol = "" if z["vol_x"] is None else f" · 그때 봉당 거래대금은 봉 중앙값의 {z['vol_x']:g}배"
        out.append(f"{name} {_g(z['lo'])}~{_g(z['hi'])}: {z['touches']}번 닿아 매번 {'되밀림' if top else '되튐'} — {c.reject_fwd_bars * 5}분 안 평균 "
                   f"{'-' if top else '+'}{z['back_pct']:.2f}%(가장 작았을 때 {z['back_min_pct']:.2f}%){vol} · 마지막 {_kst(z['ms'])} · {where}")
    if not rs:
        out.append(f"되밀린·되튄 가격대: 최근 5분봉 {c.zone_bars_5m}개에서 같은 가격에 {c.reject_min_touches}번 이상 닿아 크게 돌아선 곳을 찾지 못했습니다")
    return out


def lead_facts(bars_short: list | None, bars5: list, price: float | None, side: str, c: AdviceCfg, error: str = "") -> dict:
    """한 포지션의 선행 관측 묶음. bars_short 를 받지 못했으면(None) 그 사실을 적고 판단 불가로 둔다."""
    short = bars_short or []
    run, flow = run_facts(short, c), flow_facts(short, c)
    zs = zones(bars5, price, c)
    rs = rejects(bars5, price, c)
    lines = lead_lines(run, flow, zs, c, rs)
    if bars_short is None:
        lines.insert(0, f"{c.lead_interval_ms // 60_000}분봉을 받지 못했습니다({error or '조회 실패'}) — 아래 두 줄은 판단 불가입니다")
    return {"run": run, "flow": flow, "zones": zs, "rejects": rs, "align": align(side, run), "lines": lines}


def record_text(rec: dict | None) -> str:
    """선행 흐름별 사후 대조(실측)를 모델 문맥용 한 줄로. 결과가 난 조언이 없으면 빈 글."""
    parts = []
    for k in ("with", "against", "none"):
        r = (rec or {}).get(k) or {}
        n = r.get("tp1", 0) + r.get("sl", 0)
        if n:
            parts.append(f"{ALIGN[k]} {n}건 중 1차 익절가 먼저 {r.get('tp1', 0)}건·손절가 먼저 {r.get('sl', 0)}건")
    return " / ".join(parts)
