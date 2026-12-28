"""종목별 실시간 상태 (메모리 전용).

tickers: 첫 메시지 snapshot, 이후 delta 에는 바뀐 필드만 온다. 없는 필드는 이전 값을 유지한다.
         연결이 새로 맺어지면 해당 종목은 snapshot 을 다시 받기 전까지 delta 를 버린다.
kline:   confirm=false 는 진행 중 봉(메모리만), confirm=true 는 확정봉(5분봉은 저장 대기열, 1시간봉은 REST 대조용).
allLiquidation: 청산 체결을 금액(수량×파산가격)으로 5분 창에 모은다.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from app.common.config import LiveCfg
from app.live.tradeflow import TradeFlow

M3 = 180_000
M5 = 300_000
H1 = 3_600_000


@dataclass
class Bar:
    start: int
    interval_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float
    confirm: bool
    ts: int

    def elapsed_frac(self, now: int) -> float:
        return min(1.0, max(0.0, (now - self.start) / self.interval_ms))

    def to_row(self, symbol: str, ingested_at: int) -> dict:
        end = self.start + self.interval_ms
        return {"symbol": symbol, "open_time": self.start, "close_time": end, "open": self.open,
                "high": self.high, "low": self.low, "close": self.close, "volume": self.volume,
                "turnover": self.turnover, "available_at": end, "ingested_at": ingested_at}


def _f(v: Any) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@dataclass
class SymbolState:
    symbol: str
    ticker: dict[str, str] = field(default_factory=dict)
    has_snapshot: bool = False
    bar5: Bar | None = None
    bar60: Bar | None = None
    last_recv_ms: int = 0
    last_exch_ts: int = 0
    price_hist: deque = field(default_factory=lambda: deque(maxlen=400))   # (ts, price)
    oi_hist: deque = field(default_factory=lambda: deque(maxlen=200))      # (ts, oi)
    liq: deque = field(default_factory=lambda: deque(maxlen=5000))         # (ts, notional_usdt, side)
    span: tuple[float, float] | None = None                                 # 지난 take_span 뒤 받은 가격의 (최저, 최고)
    seen_bar: dict[int, tuple[int, float, float]] = field(default_factory=dict)   # 봉 길이 → 마지막으로 받은 봉 (시작, 고가, 저가)
    confirmed_60: dict[int, Bar] = field(default_factory=dict)              # REST 대조용 최근 확정 1h봉
    confirmed_5: dict[int, Bar] = field(default_factory=dict)               # 최근 확정 5분봉(꾸준한 상승 판정용)
    confirmed_3: dict[int, Bar] = field(default_factory=dict)               # 최근 확정 3분봉(연속 상승·하락 판정용)

    # ---- 파생 값 -------------------------------------------------------
    def num(self, key: str) -> float | None:
        return _f(self.ticker.get(key))

    @property
    def price(self) -> float | None:
        return self.num("lastPrice")

    def widen(self, lo: float, hi: float) -> None:
        self.span = (min(self.span[0], lo), max(self.span[1], hi)) if self.span else (lo, hi)

    def widen_by_bar(self, bar: Bar) -> None:
        """체결가 알림에 안 찍힌 아주 짧은 꼬리를 봉의 고가·저가에서 찾는다. 지난번 받은 봉보다 새로 넓어진 쪽만 쓴다.

        켜진 뒤 처음 받은 봉은 언제 찍힌 고가·저가인지 알 수 없어 기준으로만 둔다.
        """
        old = self.seen_bar.get(bar.interval_ms)
        if old is not None and bar.start < old[0]:
            return
        self.seen_bar[bar.interval_ms] = (bar.start, bar.high, bar.low)
        if old is None:
            return
        fresh = bar.start > old[0]
        if fresh or bar.high > old[1]:
            self.widen(bar.high, bar.high)
        if fresh or bar.low < old[2]:
            self.widen(bar.low, bar.low)

    def take_span(self) -> tuple[float, float] | None:
        """지난번 호출 뒤 받은 가격의 (최저, 최고)를 돌려주고 새로 모은다. 그 사이 받은 가격이 없으면 None."""
        span, self.span = self.span, None
        return span

    def value_ago(self, hist: deque, now: int, ago_ms: int, max_gap_ms: int | None = None) -> float | None:
        """now-ago_ms 시점의 값 = 그 시점 이전 마지막 표본.

        시세는 바뀔 때만 오므로 표본 사이 공백은 '값이 그대로'라는 뜻이다. 이력이 그 시점까지
        거슬러 올라가지 않으면(가동 직후) None = 준비 중. max_gap_ms 를 주면 그보다 오래된 표본은 쓰지 않는다.
        """
        target = now - ago_ms
        best = next(((ts, v) for ts, v in reversed(hist) if ts <= target), None)     # 찾는 시점은 최신 쪽에 가깝다
        if best is None or (max_gap_ms is not None and target - best[0] > max_gap_ms):
            return None
        return best[1]

    def add_5m(self, bar: Bar, keep: int = 60) -> None:
        self.confirmed_5[bar.start] = bar
        for k in sorted(self.confirmed_5)[:-keep]:
            del self.confirmed_5[k]

    def recent_5m(self, n: int, now: int) -> list[Bar] | None:
        """가장 최근 확정 5분봉 n개(오래된→최신). 빠진 봉이 있거나 마지막 확정봉이 아직 안 왔으면 None(판단 불가).
        확정 알림이 몇 초 늦을 수 있어 '직전 봉' 또는 '그 앞 봉'으로 끝나는 것까지 받는다."""
        last = (now // M5) * M5 - M5
        for end in (last, last - M5):
            bars = [self.confirmed_5.get(end - i * M5) for i in range(n - 1, -1, -1)]
            if all(b is not None for b in bars):
                return bars
        return None

    def add_3m(self, bar: Bar, keep: int = 24) -> None:
        self.confirmed_3[bar.start] = bar
        for k in sorted(self.confirmed_3)[:-keep]:
            del self.confirmed_3[k]

    def recent_3m(self, n: int, now: int) -> list[Bar] | None:
        """가장 최근 확정 3분봉 n개(오래된→최신). recent_5m 과 같은 규칙: 빠진 봉이 있으면 None, 확정 알림 지연은 한 봉까지 받는다."""
        last = (now // M3) * M3 - M3
        for end in (last, last - M3):
            bars = [self.confirmed_3.get(end - i * M3) for i in range(n - 1, -1, -1)]
            if all(b is not None for b in bars):
                return bars
        return None

    def liq_sum(self, now: int, window_ms: int = M5) -> float:
        lo = now - window_ms
        while self.liq and self.liq[0][0] < lo - H1:       # 창에서 한참 지난 청산은 버린다. 쌓아 두면 매초 전부 다시 더하게 된다
            self.liq.popleft()
        return sum(n for ts, n, _ in self.liq if ts >= lo)


class MarketState:
    def __init__(self, cfg: LiveCfg):
        self.cfg = cfg
        self.symbols: dict[str, SymbolState] = {}
        self.pending_5m: dict[tuple[str, int], Bar] = {}   # 저장 대기 5분 확정봉
        self.trades = TradeFlow(cfg.advice.flow_keep_min)   # 시장가 체결(매수·매도 금액)
        self.dropped_deltas = 0
        self.unknown_msgs = 0

    def get(self, symbol: str) -> SymbolState:
        st = self.symbols.get(symbol)
        if st is None:
            st = self.symbols[symbol] = SymbolState(symbol)
        return st

    def reset_snapshots(self, topics: list[str]) -> None:
        """새 연결: 그 연결의 tickers 종목은 snapshot 을 다시 받을 때까지 delta 를 버린다."""
        for t in topics:
            if t.startswith("tickers."):
                self.get(t.split(".", 1)[1]).has_snapshot = False

    def apply(self, msg: dict, recv_ms: int) -> str | None:
        """메시지를 반영하고 종목명을 돌려준다(반영하지 않았으면 None)."""
        topic: str = msg.get("topic", "")
        kind, _, rest = topic.partition(".")
        if kind == "tickers":
            return self._ticker(rest, msg, recv_ms)
        if kind == "kline":
            interval, _, sym = rest.partition(".")
            return self._kline(sym, interval, msg, recv_ms)
        if kind == "allLiquidation":
            return self._liq(rest, msg, recv_ms)
        if kind == "publicTrade":                          # 체결은 모으기만 한다(종목 행을 다시 계산하게 하지 않는다 → None)
            self.trades.add(rest, msg.get("data") or [], recv_ms)
            return None
        self.unknown_msgs += 1
        return None

    def _touch(self, st: SymbolState, msg: dict, recv_ms: int) -> None:
        st.last_recv_ms = recv_ms
        ts = int(msg.get("ts") or 0)
        if ts > st.last_exch_ts:
            st.last_exch_ts = ts

    def _ticker(self, sym: str, msg: dict, recv_ms: int) -> str | None:
        st = self.get(sym)
        data = msg.get("data") or {}
        if msg.get("type") == "snapshot":
            st.ticker = {k: v for k, v in data.items()}
            st.has_snapshot = True
        elif not st.has_snapshot:
            self.dropped_deltas += 1
            return None
        else:
            st.ticker.update(data)
        self._touch(st, msg, recv_ms)
        ts = int(msg.get("ts") or recv_ms)
        p = st.price
        if p is not None:
            st.widen(p, p)
        step = int(self.cfg.price_sample_sec * 1000)
        if p is not None and (not st.price_hist or ts - st.price_hist[-1][0] >= step):
            st.price_hist.append((ts, p))
        oi = st.num("openInterest")
        if oi is not None and (not st.oi_hist or ts - st.oi_hist[-1][0] >= 60_000):
            st.oi_hist.append((ts, oi))
        return sym

    def _kline(self, sym: str, interval: str, msg: dict, recv_ms: int) -> str | None:
        st = self.get(sym)
        self._touch(st, msg, recv_ms)
        iv_ms = int(interval) * 60_000 if interval.isdigit() else 0
        for d in msg.get("data") or []:
            bar = Bar(start=int(d["start"]), interval_ms=iv_ms, open=float(d["open"]), high=float(d["high"]),
                      low=float(d["low"]), close=float(d["close"]), volume=float(d["volume"]),
                      turnover=float(d["turnover"]), confirm=bool(d.get("confirm")),
                      ts=int(d.get("timestamp") or msg.get("ts") or recv_ms))
            if iv_ms in (M3, M5):
                st.widen_by_bar(bar)
            if iv_ms == M5:
                if st.bar5 is None or bar.start >= st.bar5.start:
                    st.bar5 = bar
                if bar.confirm:
                    self.pending_5m[(sym, bar.start)] = bar
                    st.add_5m(bar)
            elif iv_ms == M3:
                if bar.confirm:
                    st.add_3m(bar)
            elif iv_ms == H1:
                if st.bar60 is None or bar.start >= st.bar60.start:
                    st.bar60 = bar
                if bar.confirm:
                    st.confirmed_60[bar.start] = bar
                    for k in sorted(st.confirmed_60)[:-6]:   # 최근 6개만 유지
                        del st.confirmed_60[k]
        return sym

    def _liq(self, sym: str, msg: dict, recv_ms: int) -> str | None:
        st = self.get(sym)
        self._touch(st, msg, recv_ms)
        data = msg.get("data") or []
        if isinstance(data, dict):
            data = [data]
        for d in data:
            v, p = _f(d.get("v")), _f(d.get("p"))
            if v is None or p is None:
                continue
            st.liq.append((int(d.get("T") or msg.get("ts") or recv_ms), v * p, d.get("S", "")))
        return sym

    def take_pending_5m(self) -> dict[str, list[Bar]]:
        out: dict[str, list[Bar]] = {}
        for (sym, _), bar in sorted(self.pending_5m.items()):
            out.setdefault(sym, []).append(bar)
        self.pending_5m.clear()
        return out

    def warm_5m(self, symbol: str, bars: list[Bar]) -> None:
        """REST 확정 5분봉을 채운다(이미 실시간으로 받은 봉은 그대로 둔다)."""
        st = self.get(symbol)
        for b in bars:
            if b.start not in st.confirmed_5:
                st.add_5m(b)

    def warm_3m(self, symbol: str, bars: list[Bar]) -> None:
        st = self.get(symbol)
        for b in bars:
            if b.start not in st.confirmed_3:
                st.add_3m(b)

    def warm_oi(self, symbol: str, points: list[tuple[int, float]]) -> None:
        """REST 5분 OI 표본을 앞에 채운다(실시간 표본보다 이른 것만)."""
        st = self.get(symbol)
        first = st.oi_hist[0][0] if st.oi_hist else None
        older = [(ts, v) for ts, v in points if first is None or ts < first]
        if older:
            st.oi_hist.extendleft(reversed(older))
