"""추가 관측 (AI투자조언용). 사용자의 2026-12-22 지시: "막연하게 최근 전고점·최저점 말고 … 그대로 적용해서 만들어.
매수할 때 동반되는 거래량, 매도할 때 거래량을 보고 매수 물량을 떠넘기는 건지, 매도세가 감소해서 지지가 만들어지는지도 봐 줘".

모두 확정봉·실제 체결에서 센 사실이다(예측·점수가 아니다). 기준값은 configs/default.yaml live.advice.taker_* · oi_* · btc_* · profile_* · emp_*.
- taker_facts   : 실제 시장가 매수·매도 금액(app.live.tradeflow)과 가격을 견준다. 받아 넘김(떠넘김)·받아냄·매도세 마름(지지)·매수세 마름(저항).
- oi_facts      : 미결제약정 변화와 가격 변화의 조합(새 포지션이 들어온 움직임인가, 정리로 생긴 움직임인가).
- btc_facts     : 비트코인 대비 강약, 5분 등락 상관, 비트코인의 되밀린·되튄 가격대.
- profile_facts : 거래가 가장 많이 된 가격(매물대 중심), 거래의 70%가 몰린 범위, 거래량 가중 평균가.
- 실측          : reach_table(60분 안에 닿은 비율), state_after(지금과 같은 흐름 뒤), retest_stats(되밀린 가격대에 다시 닿았을 때),
                  baseline(조언의 진입가·익절가·손절가를 과거 봉에 그대로 대 본 기준선). 조건 없이 센 값이면 그렇다고 적는다.
자료가 모자라면 값을 지어내지 않고 '판단할 수 없습니다'로 둔다. bars = [open_time, open, high, low, close, turnover] (오래된 → 최신).
"""
from __future__ import annotations

from statistics import median

from app.common.config import AdviceCfg
from app.live.leading import _atr_pct, _g, _kst, rejects

TAKER_TEXT = {
    "distribution": "시장가 매수가 몰리는데 가격이 오르지 못합니다 — 매수 물량을 받아 넘기는(떠넘기는) 모습",
    "absorption": "시장가 매도가 몰리는데 가격이 내리지 않습니다 — 매도를 받아내는 모습(지지)",
    "buy_drive": "시장가 매수가 끌어올리는 상승입니다",
    "weak_up": "가격은 올랐지만 시장가 매수가 따라오지 않습니다 — 매수세가 약한 상승",
    "sell_drive": "시장가 매도가 끌어내리는 하락입니다",
    "weak_down": "가격은 내렸지만 시장가 매도가 따라오지 않습니다 — 매도세가 약한 하락",
    "neutral": "어느 쪽도 뚜렷하지 않습니다",
}
DRY_TEXT = {
    "sell_dry": "매도세가 줄며 저가를 지킵니다(지지가 만들어지는 모습)",
    "buy_dry": "매수세가 줄며 고가를 넘지 못합니다(저항이 만들어지는 모습)",
    "both": "매수·매도가 함께 줄었습니다(쉬는 구간)",
    "none": "한쪽이 마르는 모습은 아닙니다",
}


# ---- 체결 방향 ----------------------------------------------------------------------
def taker_facts(bars: list, tf: list, c: AdviceCfg) -> dict:
    """bars 와 같은 길이의 tf[(시장가 매수 금액, 시장가 매도 금액) | None(수집 빠짐)]."""
    w = c.taker_win_bars
    out: dict = {"state": None, "dry": None, "win": w, "covered": sum(x is not None for x in tf[-w:]) if tf else 0,
                 "buy": None, "sell": None, "net_pct": None, "chg_pct": None, "sell_ratio": None, "buy_ratio": None,
                 "low_now": None, "low_prev": None, "high_now": None, "high_prev": None, "spots": []}
    atr = _atr_pct(bars, c.atr_len)
    if len(bars) < 2 * w or len(tf) != len(bars) or atr is None:
        return out
    cur, prev = list(zip(bars[-w:], tf[-w:])), list(zip(bars[-2 * w:-w], tf[-2 * w:-w]))
    cc = [t for _, t in cur if t is not None]
    if len(cc) < c.taker_min_bars:
        return out
    buy, sell = sum(t[0] for t in cc), sum(t[1] for t in cc)
    if buy + sell <= 0 or bars[-w][1] <= 0:
        return out
    net = (buy - sell) / (buy + sell) * 100
    chg = (bars[-1][4] / bars[-w][1] - 1) * 100
    move = c.taker_move_atr * atr
    up, down, bd, sd = chg >= move, chg <= -move, net >= c.taker_net_pct, net <= -c.taker_net_pct
    state = ("distribution" if bd and not up else "absorption" if sd and not down else "buy_drive" if up and bd else "weak_up" if up
             else "sell_drive" if down and sd else "weak_down" if down else "neutral")
    out |= {"state": state, "buy": round(buy), "sell": round(sell), "net_pct": round(net, 1), "chg_pct": round(chg, 2)}
    pc = [t for _, t in prev if t is not None]
    if len(pc) >= c.taker_min_bars:
        sn, sp = sell / len(cc), sum(t[1] for t in pc) / len(pc)
        bn, bp = buy / len(cc), sum(t[0] for t in pc) / len(pc)
        lo_n, lo_p = min(b[3] for b, _ in cur), min(b[3] for b, _ in prev)
        hi_n, hi_p = max(b[2] for b, _ in cur), max(b[2] for b, _ in prev)
        tol = c.taker_hold_atr * atr / 100
        sell_dry = sp > 0 and sn <= sp / c.taker_dry_ratio and lo_n >= lo_p * (1 - tol)
        buy_dry = bp > 0 and bn <= bp / c.taker_dry_ratio and hi_n <= hi_p * (1 + tol)
        out |= {"dry": "both" if sell_dry and buy_dry else "sell_dry" if sell_dry else "buy_dry" if buy_dry else "none",
                "sell_ratio": round(sn / sp, 2) if sp > 0 else None, "buy_ratio": round(bn / bp, 2) if bp > 0 else None,
                "low_now": lo_n, "low_prev": lo_p, "high_now": hi_n, "high_prev": hi_p}
    out["spots"] = _spots(bars, tf, c)
    return out


def _spots(bars: list, tf: list, c: AdviceCfg) -> list[dict]:
    """한쪽 시장가가 몰렸는데 가격이 반대로 끝난 봉. dump = 매수가 몰렸는데 못 오름(받아 넘긴 자리), soak = 매도가 몰렸는데 안 내림(받아낸 자리).
    그 뒤 종가로 넘어선(내려선) 자리는 뺀다. 가까운 시각 순으로 종류마다 taker_spot_max 개."""
    tots = [t[0] + t[1] for t in tf if t is not None and t[0] + t[1] > 0]
    if len(tots) < c.taker_min_bars:
        return []
    med, n, out = median(tots), len(bars), []
    for kind in ("dump", "soak"):
        kept = []
        for i in range(n - 1, max(n - c.taker_scan_bars, 0) - 1, -1):
            t, b = tf[i], bars[i]
            if t is None or t[0] + t[1] < c.taker_heavy_mult * med:
                continue
            share = t[0] / (t[0] + t[1]) * 100
            if kind == "dump" and not (share >= c.taker_heavy_share and b[4] <= b[1]):
                continue
            if kind == "soak" and not (share <= 100 - c.taker_heavy_share and b[4] >= b[1]):
                continue
            if any((a[4] > b[2]) if kind == "dump" else (a[4] < b[3]) for a in bars[i + 1:]):
                continue
            kept.append({"kind": kind, "price": b[2] if kind == "dump" else b[3], "ms": b[0], "buy_share": round(share),
                         "x_median": round((t[0] + t[1]) / med, 1)})
            if len(kept) >= c.taker_spot_max:
                break
        out += kept
    return out


def taker_lines(f: dict, price: float | None, c: AdviceCfg) -> list[str]:
    span = c.taker_win_bars * 5
    if f["state"] is None:
        return [f"체결 방향(실제 시장가 주문): 최근 {span}분 가운데 체결을 모은 봉이 {f['covered']}개뿐이라 아직 판단할 수 없습니다"
                f"({c.taker_min_bars}개부터 판단)"]
    out = [f"체결 방향(실제 시장가 주문, 최근 {span}분 중 {f['covered']}봉): 시장가 매수 {f['buy']:,} · 시장가 매도 {f['sell']:,} USDT — "
           f"순매수 {f['net_pct']:+.1f}%, 가격 {f['chg_pct']:+.2f}% → {TAKER_TEXT[f['state']]}"]
    if f["dry"] is None:
        out.append(f"직전 {span}분과 견줌: 직전 구간의 체결 수집이 모자라 판단할 수 없습니다")
    else:
        out.append(f"직전 {span}분과 견줌: 봉당 시장가 매도 {_x(f['sell_ratio'])} · 봉당 시장가 매수 {_x(f['buy_ratio'])}, "
                   f"저가 {_g(f['low_prev'])} → {_g(f['low_now'])} · 고가 {_g(f['high_prev'])} → {_g(f['high_now'])} — {DRY_TEXT[f['dry']]}")
    for s in f["spots"]:
        name = "매수가 몰렸는데 오르지 못한 봉(매수 물량을 받아 넘긴 자리 · 숏 진입 후보) 고가" if s["kind"] == "dump" else \
               "매도가 몰렸는데 내리지 않은 봉(매도를 받아낸 자리 · 롱 진입 후보) 저가"
        where = "" if not price else f" · 지금 가격에서 {(s['price'] / price - 1) * 100:+.2f}%"
        out.append(f"{name} {_g(s['price'])}: {_kst(s['ms'])} · 시장가 매수 비중 {s['buy_share']}% · 거래는 봉 중앙값의 {s['x_median']:g}배{where}")
    return out


def _x(v: float | None) -> str:
    return "견줄 수 없음" if v is None else f"{v:.2f}배"


# ---- 미결제약정 --------------------------------------------------------------------
def oi_facts(pts: list | None, bars: list, c: AdviceCfg) -> dict:
    """pts = [(ts, 미결제약정)] 5분 간격(오래된 → 최신). 최근 oi_win_bars 구간의 미결제약정 변화와 가격 변화."""
    w = c.oi_win_bars
    out: dict = {"state": None, "oi_pct": None, "chg_pct": None, "win": w}
    atr = _atr_pct(bars, c.atr_len)
    if not pts or len(pts) < w + 1 or len(bars) < w + 1 or atr is None or pts[-w - 1][1] <= 0 or bars[-w - 1][4] <= 0:
        return out
    oi = (pts[-1][1] / pts[-w - 1][1] - 1) * 100
    chg = (bars[-1][4] / bars[-w - 1][4] - 1) * 100
    pd = "up" if chg >= atr else "down" if chg <= -atr else "flat"
    od = "up" if oi >= c.oi_chg_pct else "down" if oi <= -c.oi_chg_pct else "flat"
    return out | {"state": f"{pd}_{od}", "oi_pct": round(oi, 2), "chg_pct": round(chg, 2)}


OI_TEXT = {
    "up_up": "새 포지션이 들어오며 오릅니다(힘이 실린 상승)",
    "up_down": "포지션이 정리되며 오릅니다(숏 정리로 오른 상승 — 정리가 끝나면 힘이 빠지기 쉽습니다)",
    "down_up": "새 포지션이 들어오며 내립니다(힘이 실린 하락)",
    "down_down": "포지션이 정리되며 내립니다(롱 정리로 내린 하락 — 정리가 끝나면 매도세가 마르기 쉽습니다)",
    "flat_up": "가격은 제자리인데 포지션이 쌓입니다(한쪽으로 풀릴 때 움직임이 커질 수 있습니다)",
    "flat_down": "가격은 제자리이고 포지션이 줄어듭니다",
}


def oi_lines(f: dict, c: AdviceCfg) -> list[str]:
    if f["state"] is None:
        return ["미결제약정(5분 간격): 받지 못했거나 표본이 모자라 판단할 수 없습니다"]
    text = OI_TEXT.get(f["state"], "미결제약정 변화가 뚜렷하지 않습니다")
    return [f"미결제약정(최근 {f['win'] * 5}분): {f['oi_pct']:+.2f}% · 같은 동안 가격 {f['chg_pct']:+.2f}% → {text}"]


# ---- 비트코인 ----------------------------------------------------------------------
def _corr(a: list[float], b: list[float]) -> float | None:
    n = len(a)
    if n < 2:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** 0.5


def btc_facts(bars: list, btc: list | None, btc_price: float | None, c: AdviceCfg) -> dict:
    out: dict = {"ok": False, "wins": [], "corr": None, "pairs": 0, "rejects": []}
    if not btc or not bars:
        return out
    bt = {b[0]: b for b in btc}
    for w in c.btc_win_bars:
        if len(bars) > w and bars[-1][0] in bt and bars[-w - 1][0] in bt and bars[-w - 1][4] > 0 and bt[bars[-w - 1][0]][4] > 0:
            a = (bars[-1][4] / bars[-w - 1][4] - 1) * 100
            b = (bt[bars[-1][0]][4] / bt[bars[-w - 1][0]][4] - 1) * 100
            out["wins"].append({"bars": w, "sym_pct": round(a, 2), "btc_pct": round(b, 2), "diff": round(a - b, 2)})
    pairs = [(x[4] / x[1] - 1, bt[x[0]][4] / bt[x[0]][1] - 1) for x in bars[-c.btc_corr_bars:] if x[0] in bt and x[1] > 0 and bt[x[0]][1] > 0]
    if len(pairs) >= c.btc_corr_min:
        r = _corr([p[0] for p in pairs], [p[1] for p in pairs])
        out |= {"corr": None if r is None else round(r, 2), "pairs": len(pairs)}
    out["rejects"] = rejects(btc, btc_price or btc[-1][4], c)
    out["ok"] = bool(out["wins"])
    return out


def btc_lines(f: dict, c: AdviceCfg) -> list[str]:
    if not f["ok"]:
        return ["비트코인과의 비교: 비트코인 5분봉을 받지 못해 판단할 수 없습니다"]
    parts = [f"{w['bars'] * 5}분 이 종목 {w['sym_pct']:+.2f}% · 비트코인 {w['btc_pct']:+.2f}%(차이 {w['diff']:+.2f}%p)" for w in f["wins"]]
    corr = "상관을 잴 수 없음" if f["corr"] is None else f"5분 등락 상관 {f['corr']:+.2f}(봉 {f['pairs']}개)"
    out = [f"비트코인과의 비교: {' / '.join(parts)} · {corr}"]
    for z in f["rejects"]:
        top = z["kind"] == "top"
        where = "지금 비트코인이 이 안에 있습니다" if z["dist_pct"] == 0 else f"비트코인 지금 가격에서 {z['dist_pct']:+.2f}%"
        out.append(f"비트코인이 {'위에서 되밀린' if top else '아래에서 되튄'} 가격대 {_g(z['lo'])}~{_g(z['hi'])}: {z['touches']}번 · {where}")
    return out


# ---- 매물대 중심 -------------------------------------------------------------------
def profile_facts(bars: list, price: float | None, c: AdviceCfg) -> dict:
    """봉의 거래대금을 저가~고가에 고르게 나눠 가격 칸에 쌓는다(봉 안의 실제 분포는 모른다 — 어림). poc = 가장 많이 쌓인 칸."""
    out: dict = {"ok": False}
    seg = bars[-c.zone_bars_5m:]
    if len(seg) < c.zone_min_bars:
        return out
    lo, hi = min(b[3] for b in seg), max(b[2] for b in seg)
    total = sum(b[5] for b in seg)
    if hi <= lo or total <= 0:
        return out
    n = c.profile_bins
    step = (hi - lo) / n
    acc = [0.0] * n
    for b in seg:
        i0, i1 = min(int((b[3] - lo) / step), n - 1), min(int((b[2] - lo) / step), n - 1)
        for i in range(i0, i1 + 1):
            acc[i] += b[5] / (i1 - i0 + 1)
    p = max(range(n), key=lambda i: acc[i])
    a, z, got = p, p, acc[p]
    while got < total * c.profile_area_pct / 100 and (a > 0 or z < n - 1):
        down, up = (acc[a - 1] if a > 0 else -1.0), (acc[z + 1] if z < n - 1 else -1.0)
        if up >= down:
            z += 1
            got += acc[z]
        else:
            a -= 1
            got += acc[a]
    vwap = sum((b[2] + b[3] + b[4]) / 3 * b[5] for b in seg) / total
    d = lambda v: None if not price else round((v / price - 1) * 100, 2)
    return {"ok": True, "bars": len(seg), "poc_lo": lo + p * step, "poc_hi": lo + (p + 1) * step, "poc_share": round(acc[p] / total * 100, 1),
            "poc_dist": d(lo + (p + 0.5) * step), "area_lo": lo + a * step, "area_hi": lo + (z + 1) * step, "vwap": vwap, "vwap_dist": d(vwap)}


def profile_lines(f: dict, c: AdviceCfg) -> list[str]:
    if not f["ok"]:
        return ["매물대 중심: 봉이 모자라 판단할 수 없습니다"]
    hours = f["bars"] * 5 / 60
    pd = "" if f["poc_dist"] is None else f" · 지금 가격에서 {f['poc_dist']:+.2f}%"
    vd = "" if f["vwap_dist"] is None else f"(지금 가격에서 {f['vwap_dist']:+.2f}%)"
    return [f"거래가 가장 많이 된 가격(최근 {hours:g}시간 매물대 중심, 봉 거래대금을 저가~고가에 고르게 나눈 어림) {_g(f['poc_lo'])}~{_g(f['poc_hi'])}: "
            f"전체 거래의 {f['poc_share']:g}%{pd} · 거래의 {c.profile_area_pct:g}%가 몰린 범위 {_g(f['area_lo'])}~{_g(f['area_hi'])} · "
            f"거래량 가중 평균가 {_g(f['vwap'])}{vd}"]


# ---- 실측(이 종목의 과거 5분봉) ------------------------------------------------------
def reach_prob(hist: list, dist_pct: float, horizon: int) -> tuple[int, int]:
    """각 봉의 종가에서 horizon 봉 안에 dist_pct(음수 = 아래) 만큼 떨어진 가격에 닿은 횟수. → (닿은 횟수, 센 횟수)"""
    hit = n = 0
    for i in range(len(hist) - horizon):
        base, nxt = hist[i][4], hist[i + 1:i + 1 + horizon]
        if base <= 0:
            continue
        n += 1
        if dist_pct < 0:
            hit += min(b[3] for b in nxt) <= base * (1 + dist_pct / 100)
        else:
            hit += max(b[2] for b in nxt) >= base * (1 + dist_pct / 100)
    return hit, n


def reach_table(hist: list, c: AdviceCfg) -> dict:
    atr = _atr_pct(hist, c.atr_len)
    out: dict = {"ok": False, "n": 0, "atr_pct": atr, "down": [], "up": []}
    if atr is None or len(hist) < c.emp_min_bars:
        return out
    for m in c.emp_reach_mults:
        d = round(m * atr, 2)
        (h1, n), (h2, _) = reach_prob(hist, -d, c.emp_reach_bars), reach_prob(hist, d, c.emp_reach_bars)
        if not n:
            return out
        out["down"].append((d, round(h1 / n * 100)))
        out["up"].append((d, round(h2 / n * 100)))
        out["n"] = n
    return out | {"ok": True}


def _kstate(seg: list, c: AdviceCfg) -> str | None:
    """5분봉 2n 개의 흐름: 최근 n 개의 방향(up | down | mixed)과 거래대금(직전 n 개 대비 more | less | same). leading.run_facts 와 같은 규칙."""
    n = c.lead_run_bars
    if len(seg) < 2 * n:
        return None
    prev, cur = seg[-2 * n:-n], seg[-n:]
    pv, cv = sum(b[5] for b in prev), sum(b[5] for b in cur)
    if pv <= 0 or cur[0][1] <= 0:
        return None
    up, down = sum(b[4] > b[1] for b in cur), sum(b[4] < b[1] for b in cur)
    chg = cur[-1][4] / cur[0][1] - 1
    d = "up" if up >= c.lead_run_min and chg > 0 else "down" if down >= c.lead_run_min and chg < 0 else "mixed"
    r = cv / pv
    return f"{d}_{'more' if r >= c.lead_vol_ratio else 'less' if r <= 1 / c.lead_vol_ratio else 'same'}"


KSTATE = {"up_more": "거래 늘며 상승", "up_less": "거래 줄며 상승", "up_same": "거래 비슷한 채 상승",
          "down_more": "거래 늘며 하락", "down_less": "거래 줄며 하락", "down_same": "거래 비슷한 채 하락"}


def state_after(hist: list, c: AdviceCfg) -> dict:
    """지금과 같은 5분봉 흐름이 과거에 나온 뒤 emp_after_bars 봉 동안의 결과. 흐름이 뚜렷하지 않으면 세지 않는다."""
    n2, fwd = 2 * c.lead_run_bars, c.emp_after_bars
    now = _kstate(hist, c)
    out: dict = {"state": now, "n": 0, "up": 0, "down": 0, "mean_pct": None}
    if now not in KSTATE or len(hist) < c.emp_min_bars:
        return out
    rets, i = [], n2
    while i <= len(hist) - fwd - 1:
        if _kstate(hist[i - n2:i], c) == now and hist[i - 1][4] > 0:
            rets.append((hist[i + fwd - 1][4] / hist[i - 1][4] - 1) * 100)
            i += c.lead_run_bars                           # 겹치는 구간을 거듭 세지 않는다
        else:
            i += 1
    if rets:
        out |= {"n": len(rets), "up": sum(r > 0 for r in rets), "down": sum(r < 0 for r in rets), "mean_pct": round(sum(rets) / len(rets), 2)}
    return out


def retest_stats(hist: list, c: AdviceCfg) -> dict:
    """되밀린·되튄 가격대(leading.rejects)에 다시 닿았을 때 과거에 어떻게 됐는가. 봉마다 그 시점까지의 봉으로 가격대를 다시 찾아 센다(뒤를 미리 보지 않는다).
    held = reject_fwd_bars 봉 안에 다시 크게 돌아섬, broke = 그 전에 종가로 넘어섬(내려섬), open = 둘 다 아님."""
    win, fwd = c.zone_bars_5m, c.reject_fwd_bars
    seg = hist[-(c.emp_retest_bars + win):]
    out = {k: {"n": 0, "held": 0, "broke": 0, "open": 0} for k in ("top", "bottom")}
    for t in range(win, len(seg) - fwd):
        past = seg[t - win:t]
        atr = _atr_pct(past, c.atr_len)
        if atr is None or past[-1][4] <= 0:
            continue
        need = c.reject_min_atr * atr / 100
        seen = set()
        for z in rejects(past, past[-1][4], c):
            if z["kind"] in seen:
                continue                                    # 종류마다 가장 가까운 가격대 하나만
            seen.add(z["kind"])
            top = z["kind"] == "top"
            touch = (seg[t][2] >= z["lo"] and past[-1][2] < z["lo"]) if top else (seg[t][3] <= z["hi"] and past[-1][3] > z["hi"])
            if not touch:
                continue
            ext, res = (seg[t][2] if top else seg[t][3]), "open"
            for b in seg[t:t + fwd + 1]:
                if (b[4] > z["hi"]) if top else (b[4] < z["lo"]):
                    res = "broke"
                    break
                ext = max(ext, b[2]) if top else min(ext, b[3])
                if (b[3] <= ext * (1 - need)) if top else (b[2] >= ext * (1 + need)):
                    res = "held"
                    break
            out[z["kind"]]["n"] += 1
            out[z["kind"]][res] += 1
    return out


def first_touch(hist: list, up_pct: float, down_pct: float, horizon: int) -> dict:
    """각 봉의 종가에서 horizon 봉 안에 +up_pct 와 -down_pct 중 어디에 먼저 닿았는가. same = 한 봉에서 둘 다(순서를 알 수 없음)."""
    r = {"n": 0, "up": 0, "down": 0, "same": 0, "none": 0}
    for i in range(len(hist) - horizon):
        base = hist[i][4]
        if base <= 0:
            continue
        hi, lo, res = base * (1 + up_pct / 100), base * (1 - down_pct / 100), "none"
        for b in hist[i + 1:i + 1 + horizon]:
            u, d = b[2] >= hi, b[3] <= lo
            if u or d:
                res = "same" if u and d else "up" if u else "down"
                break
        r["n"] += 1
        r[res] += 1
    return r


def empirical_lines(hist: list | None, c: AdviceCfg) -> tuple[list[str], dict]:
    if not hist or len(hist) < c.emp_min_bars:
        return ["실측(이 종목의 과거 5분봉): 과거 봉을 받지 못했거나 모자라 셀 수 없습니다"], {}
    days = len(hist) * 5 / 1440
    rt, sa, rs = reach_table(hist, c), state_after(hist, c), retest_stats(hist, c)
    out = []
    if rt["ok"]:
        fmt = lambda xs, sign: " · ".join(f"{sign}{d:g}% {p}%" for d, p in xs)
        out.append(f"실측 — {c.emp_reach_bars * 5}분 안에 닿은 비율(이 종목 최근 {days:.1f}일 5분봉 {rt['n']}번, 어느 때든 조건 없이 센 값): "
                   f"아래로 {fmt(rt['down'], '-')} / 위로 {fmt(rt['up'], '+')}")
    if sa["n"]:
        out.append(f"실측 — 지금과 같은 흐름(5분봉 {c.lead_run_bars}개 '{KSTATE[sa['state']]}') 뒤 {c.emp_after_bars * 5}분: {sa['n']}번 중 "
                   f"오름 {sa['up']}번 · 내림 {sa['down']}번, 평균 {sa['mean_pct']:+.2f}%")
    elif sa["state"] in KSTATE:
        out.append(f"실측 — 지금과 같은 흐름('{KSTATE[sa['state']]}')이 최근 {days:.1f}일에 없어 셀 수 없습니다")
    for k, name, good in (("top", "위에서 되밀린 가격대에 다시 닿았을 때", "되밀림"), ("bottom", "아래에서 되튄 가격대에 다시 닿았을 때", "되튐")):
        r = rs[k]
        if r["n"]:
            out.append(f"실측 — {name}(이 종목 최근 봉 {min(len(hist), c.emp_retest_bars)}개): {r['n']}번 중 {good} {r['held']}번 · "
                       f"종가로 뚫림 {r['broke']}번 · {c.reject_fwd_bars * 5}분 안에 결론 안 남 {r['open']}번")
    return out or ["실측(이 종목의 과거 5분봉): 셀 수 있는 사례가 없습니다"], {"reach": rt, "after": sa, "retest": rs}


def baseline(hist: list | None, side: str, price: float | None, plan: dict, c: AdviceCfg) -> dict | None:
    """조언이 낸 진입가·1차 익절가·손절가를 이 종목의 과거 5분봉에 그대로 대 본 기준선(조건 없이 센 값 — 지금 상황이 반영된 확률이 아니다)."""
    if not hist or len(hist) < c.emp_min_bars or not price:
        return None
    num = lambda k: (plan.get(k) or {}).get("price") or 0
    entry = num("entry_suggest") or price
    tp, sl = num("take_profit_1"), num("stop_loss")
    long = side == "long"
    if not (entry > 0 and tp > 0 and sl > 0) or not ((sl < entry < tp) if long else (tp < entry < sl)):
        return None
    fav, adv = abs(tp / entry - 1) * 100, abs(sl / entry - 1) * 100
    ft = first_touch(hist, fav if long else adv, adv if long else fav, c.emp_touch_bars)
    if not ft["n"]:
        return None
    win, lose = (ft["up"], ft["down"]) if long else (ft["down"], ft["up"])
    dist = (entry / price - 1) * 100
    hit, n = (1, 1) if abs(dist) < 0.02 else reach_prob(hist, dist, c.emp_reach_bars)
    pct = lambda v, d: round(v / d * 100) if d else None
    out = {"days": round(len(hist) * 5 / 1440, 1), "n": ft["n"], "entry": entry, "entry_dist_pct": round(dist, 2),
           "reach_pct": pct(hit, n), "reach_min": c.emp_reach_bars * 5, "tp_pct": pct(win, ft["n"]), "sl_pct": pct(lose, ft["n"]),
           "none_pct": pct(ft["none"] + ft["same"], ft["n"]), "touch_min": c.emp_touch_bars * 5, "fav_pct": round(fav, 2), "adv_pct": round(adv, 2)}
    reach = "지금 가격 진입" if abs(dist) < 0.02 else f"진입가({dist:+.2f}%)에 {out['reach_min']}분 안에 닿은 비율 {out['reach_pct']}%"
    out["text"] = (f"이 종목 최근 {out['days']:g}일 5분봉 {out['n']}번에 같은 폭을 그대로 대 본 값(조건 없이 센 기준선): {reach} · "
                   f"진입 뒤 {out['touch_min'] // 60}시간 안에 1차 익절 폭({fav:.2f}%) 먼저 {out['tp_pct']}% · 손절 폭({adv:.2f}%) 먼저 {out['sl_pct']}% · "
                   f"결론 안 남 {out['none_pct']}%")
    return out


# ---- 묶음 --------------------------------------------------------------------------
def extra_facts(symbol: str, bars5: list, price: float | None, tf: list | None, btc: list | None, btc_price: float | None,
                oi: list | None, hist: list | None, c: AdviceCfg, full: bool = True) -> dict:
    """추가 관측 묶음. full=False(종목 훑기)는 서버가 이미 가진 것만 쓴다: 미결제약정·실측은 뺀다."""
    taker = taker_facts(bars5, tf if tf is not None else [None] * len(bars5), c)
    prof = profile_facts(bars5, price, c)
    lines = taker_lines(taker, price, c)
    out: dict = {"taker": taker, "profile": prof}
    if full:
        out["oi"] = oi_facts(oi, bars5, c)
        lines += oi_lines(out["oi"], c)
    if symbol != c.btc_symbol:
        out["btc"] = btc_facts(bars5, btc, btc_price, c)
        lines += btc_lines(out["btc"], c)
    lines += profile_lines(prof, c)
    if full:
        emp, stats = empirical_lines(hist, c)
        lines += emp
        out["emp"] = stats
    return out | {"lines": lines}
