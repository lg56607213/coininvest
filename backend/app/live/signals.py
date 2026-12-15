"""규칙 기반 실시간 감지기. 결과는 관측 사실과 '평소 대비 배수'이며 확률이 아니다(P-8).

각 규칙의 ratio = 관측값 ÷ 기준값. ratio >= 1 이면 그 규칙이 '넘음'(triggered).
score = 규칙별 min(ratio, score_clip) 의 합 → 레이더 표 정렬용. 문구에는 매매 지시를 쓰지 않는다(P-9).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.common.config import LiveCfg
from app.live.baseline import SymbolBaseline
from app.live.state import H1, M5, SymbolState

RULE_LABELS = {
    "rvol_1h": "거래대금 급증(1시간)",
    "rvol_5m": "거래대금 급증(5분)",
    "price_5m": "가격 급변(5분)",
    "price_1h": "가격 급변(1시간)",
    "oi_1h": "미결제약정 급변(1시간)",
    "funding": "펀딩비 극단값",
    "liq_5m": "대량 청산(5분)",
    "climb_5m": "꾸준한 상승(5분봉)",
    "run3_up": "연속 상승·거래 증가(3분봉)",
    "run3_down": "연속 하락·거래 증가(3분봉)",
}


@dataclass
class Metrics:
    symbol: str
    price: float | None = None
    chg_5m: float | None = None          # %
    chg_1h: float | None = None          # %
    chg_24h: float | None = None         # %
    turnover_24h: float | None = None    # USDT
    rvol_1h: float | None = None         # 배
    rvol_5m: float | None = None         # 배
    rvol_1h_recent: float | None = None  # 배(최근 24시간 중앙값 대비)
    rvol_5m_recent: float | None = None
    oi_value: float | None = None        # USDT
    oi_chg_1h: float | None = None       # %
    funding: float | None = None         # 0.0001 = 0.01%
    funding_low: float | None = None
    funding_high: float | None = None
    next_funding_ms: int | None = None
    liq_5m: float | None = None          # USDT
    liq_ratio: float | None = None       # 배(평소 5분 거래대금 대비)
    climb_pct: float | None = None       # 최근 확정 5분봉 climb_bars 개의 등락 %(첫 봉 시가 → 마지막 봉 종가)
    climb_up: int | None = None          # 그중 양봉 수
    climb_bars: int | None = None
    climb_share: float | None = None     # 가장 많이 오른 한 봉이 전체 상승폭에서 차지하는 비율
    climb_vol: float | None = None       # 그 구간 거래대금 ÷ 최근 24시간 같은 길이 평소
    run3_pct: float | None = None        # 최근 확정 3분봉 run3_bars 개의 등락 %(첫 봉 시가 → 마지막 봉 종가)
    run3_up: int | None = None           # 그중 양봉 수
    run3_down: int | None = None         # 그중 음봉 수
    run3_bars: int | None = None
    run3_vol: float | None = None        # 그 봉들의 거래대금 ÷ 바로 앞 같은 개수 봉의 거래대금
    ratios: dict[str, float] = field(default_factory=dict)
    triggered: list[str] = field(default_factory=list)
    score: float = 0.0
    moved: bool = False                  # 이미 크게 움직인 종목(신호 아님, 표시용)
    stale: bool = False                  # 데이터 지연 → 분석 불가
    eligible: bool = True                # 거래대금 하한·신선도 충족 여부
    warming: list[str] = field(default_factory=list)   # 이력이 부족해 아직 계산 못 한 지표
    last_recv_ms: int = 0
    last_exch_ts: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def _pct(now: float | None, then: float | None) -> float | None:
    if now is None or then is None or then == 0:
        return None
    return (now / then - 1.0) * 100.0


def evaluate(st: SymbolState, base: SymbolBaseline | None, cfg: LiveCfg, now: int,
             clock_offset_ms: int = 0) -> Metrics:
    """now 는 로컬 시각. clock_offset_ms(로컬 - 거래소)를 빼서 거래소 시각 기준 계산에 쓴다."""
    r = cfg.rules
    m = Metrics(symbol=st.symbol, last_recv_ms=st.last_recv_ms, last_exch_ts=st.last_exch_ts)
    m.stale = (not st.has_snapshot) or st.last_recv_ms == 0 or (now - st.last_recv_ms) > cfg.stale_after_sec * 1000
    now = now - clock_offset_ms          # 이하: 거래소 시각(ts, 봉 시작, 청산 T)과 비교
    m.price = st.price
    m.turnover_24h = st.num("turnover24h")
    m.oi_value = st.num("openInterestValue")
    m.funding = st.num("fundingRate")
    nf = st.num("nextFundingTime")
    m.next_funding_ms = int(nf) if nf else None
    p24 = st.num("price24hPcnt")
    m.chg_24h = p24 * 100 if p24 is not None else None
    m.chg_1h = _pct(m.price, st.num("prevPrice1h"))

    p5 = st.value_ago(st.price_hist, now, M5, max_gap_ms=H1)
    m.chg_5m = _pct(m.price, p5)
    if p5 is None:
        m.warming.append("price_5m")
    oi_now = st.num("openInterest")
    oi_1h = st.value_ago(st.oi_hist, now, H1, max_gap_ms=20 * 60_000)
    m.oi_chg_1h = _pct(oi_now, oi_1h)
    if oi_1h is None:
        m.warming.append("oi_1h")

    base_1h = None
    if base is not None and st.bar60 is not None:
        base_1h = base.turnover_1h(int((st.bar60.start // H1) % 24))
    if base_1h:
        b60 = st.bar60
        frac = b60.elapsed_frac(now) if not b60.confirm else 1.0
        recent = getattr(base, "turnover_recent", None)
        if frac >= r.rvol_1h_min_elapsed_frac:
            m.rvol_1h = (b60.turnover / frac) / base_1h
            if recent:
                m.rvol_1h_recent = (b60.turnover / frac) / recent
        b5 = st.bar5
        if b5 is not None:
            frac5 = b5.elapsed_frac(now) if not b5.confirm else 1.0
            if frac5 >= r.rvol_5m_min_elapsed_frac:
                m.rvol_5m = (b5.turnover / frac5) / (base_1h / 12.0)
                if recent:
                    m.rvol_5m_recent = (b5.turnover / frac5) / (recent / 12.0)
        m.liq_5m = st.liq_sum(now)
        m.liq_ratio = m.liq_5m / (base_1h / 12.0)
    else:
        m.warming.append("baseline")

    cb = st.recent_5m(r.climb_bars, now)
    if cb is None:
        m.warming.append("climb_5m")
    elif cb[0].open > 0:
        m.climb_bars = len(cb)
        m.climb_pct = (cb[-1].close / cb[0].open - 1.0) * 100.0
        m.climb_up = sum(b.close > b.open for b in cb)
        if m.climb_pct > 0:
            m.climb_share = max((b.close / b.open - 1.0) * 100.0 for b in cb if b.open > 0) / m.climb_pct
        recent = getattr(base, "turnover_recent", None) if base is not None else None
        if recent:
            m.climb_vol = sum(b.turnover for b in cb) / (recent / 12.0 * len(cb))

    rb = st.recent_3m(2 * r.run3_bars, now)
    if rb is None:
        m.warming.append("run_3m")
    else:
        prev, cur = rb[:r.run3_bars], rb[r.run3_bars:]
        pv = sum(b.turnover for b in prev)
        if cur[0].open > 0 and pv > 0:
            m.run3_bars = len(cur)
            m.run3_pct = (cur[-1].close / cur[0].open - 1.0) * 100.0
            m.run3_up = sum(b.close > b.open for b in cur)
            m.run3_down = sum(b.close < b.open for b in cur)
            m.run3_vol = sum(b.turnover for b in cur) / pv

    ratios: dict[str, float] = {}
    # 거래대금: 평소 대비와 최근 대비 중 작은 쪽 → 둘 다 넘어야 ratio >= 1
    if m.rvol_1h is not None:
        ratios["rvol_1h"] = min(m.rvol_1h / r.rvol_1h,
                                (m.rvol_1h_recent / r.rvol_recent_min) if m.rvol_1h_recent is not None else 0.0)
    if m.rvol_5m is not None:
        ratios["rvol_5m"] = min(m.rvol_5m / r.rvol_5m,
                                (m.rvol_5m_recent / r.rvol_recent_min) if m.rvol_5m_recent is not None else 0.0)
    if m.chg_5m is not None:
        ratios["price_5m"] = abs(m.chg_5m) / r.price_5m_pct
    if m.chg_1h is not None:
        ratios["price_1h"] = abs(m.chg_1h) / r.price_1h_pct
    if m.oi_chg_1h is not None:
        ratios["oi_1h"] = abs(m.oi_chg_1h) / r.oi_1h_pct
    if base is not None and m.funding is not None and base.funding_high is not None and base.funding_low is not None:
        m.funding_low, m.funding_high = base.funding_low, base.funding_high
        # 분포 극단 밖 + 절대 크기 하한을 모두 넘어야 ratio >= 1 (작은 쪽 기준)
        abs_ratio = abs(m.funding) / r.funding_abs_min
        if m.funding >= base.funding_high and m.funding > 0:
            ratios["funding"] = min(abs_ratio,
                                    1.0 + (m.funding - base.funding_high) / max(abs(base.funding_high), 1e-4))
        elif m.funding <= base.funding_low and m.funding < 0:
            ratios["funding"] = min(abs_ratio,
                                    1.0 + (base.funding_low - m.funding) / max(abs(base.funding_low), 1e-4))
    if m.climb_pct is not None and m.climb_vol is not None:
        # 상승폭·거래대금 중 작은 쪽. 양봉 수가 모자라거나 한 봉에 몰려 올랐으면 기준 아래로 둔다
        cr = min(m.climb_pct / r.climb_rise_min_pct, m.climb_vol / r.climb_vol_mult)
        steady = m.climb_up >= r.climb_min_up_bars and m.climb_share is not None and m.climb_share <= r.climb_max_bar_share
        ratios["climb_5m"] = max(cr, 0.0) if steady else max(min(cr, 0.99), 0.0)
    if m.run3_pct is not None and m.run3_vol is not None:
        # 변화폭·거래대금 증가 중 작은 쪽. 같은 방향 봉 수가 모자라면 기준 아래로 둔다
        v = m.run3_vol / r.run3_vol_mult
        for rule, move, same in (("run3_up", m.run3_pct, m.run3_up), ("run3_down", -m.run3_pct, m.run3_down)):
            x = max(min(move / r.run3_min_pct, v), 0.0)
            ratios[rule] = x if same >= r.run3_min_same else min(x, 0.99)
    if m.liq_ratio is not None and m.liq_5m is not None:
        lr = m.liq_ratio / r.liq_5m_ratio
        ratios["liq_5m"] = lr if m.liq_5m >= r.liq_5m_min_usdt else min(lr, 0.99)

    m.ratios = {k: round(v, 3) for k, v in ratios.items()}
    m.score = round(sum(min(v, r.score_clip) for v in ratios.values()), 3)
    m.moved = m.chg_24h is not None and abs(m.chg_24h) >= r.moved_24h_pct
    m.eligible = (not m.stale) and (m.turnover_24h or 0) >= r.min_turnover_24h_usdt
    m.triggered = sorted(k for k, v in ratios.items() if v >= 1.0) if m.eligible else []
    return m


def _fmt_usd(v: float) -> str:
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"${v / 1e6:.2f}M"
    if v >= 1e3:
        return f"${v / 1e3:.1f}K"
    return f"${v:.0f}"


def describe(rule: str, m: Metrics) -> str:
    """신호 한 줄 설명. 관측값과 기준만 적는다(확률·매매 지시 없음)."""
    if rule == "rvol_1h":
        return f"1시간 거래대금(경과 시간 환산)이 평소(14일)의 {m.rvol_1h:.1f}배, 최근 24시간의 {m.rvol_1h_recent:.1f}배"
    if rule == "rvol_5m":
        return f"5분 거래대금(환산)이 평소 5분의 {m.rvol_5m:.1f}배, 최근 24시간 5분 평균의 {m.rvol_5m_recent:.1f}배"
    if rule == "price_5m":
        return f"5분 동안 {m.chg_5m:+.2f}%"
    if rule == "price_1h":
        return f"1시간 동안 {m.chg_1h:+.2f}%"
    if rule == "oi_1h":
        return f"미결제약정 1시간 {m.oi_chg_1h:+.2f}%"
    if rule == "funding":
        side = "상위" if (m.funding or 0) > 0 else "하위"
        return f"펀딩비 {m.funding * 100:.4f}% (최근 90일 {side} 극단 범위 밖)"
    if rule == "liq_5m":
        return f"5분 청산 {_fmt_usd(m.liq_5m or 0)} (평소 5분 거래대금의 {m.liq_ratio:.2f}배)"
    if rule == "climb_5m":
        return (f"최근 {m.climb_bars * 5}분(5분봉 {m.climb_bars}개) 동안 {m.climb_pct:+.2f}%, 양봉 {m.climb_up}개, "
                f"거래대금 최근 24시간 평소의 {m.climb_vol:.1f}배")
    if rule in ("run3_up", "run3_down"):
        same = f"양봉 {m.run3_up}개" if rule == "run3_up" else f"음봉 {m.run3_down}개"
        return (f"최근 {m.run3_bars * 3}분(3분봉 {m.run3_bars}개) 동안 {m.run3_pct:+.2f}%, {same}, "
                f"거래대금 직전 {m.run3_bars * 3}분의 {m.run3_vol:.1f}배")
    return rule
