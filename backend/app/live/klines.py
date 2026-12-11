"""코인 상세 화면의 캔들 차트 데이터 (DEV_PLAN_v1 §2, GET /api/klines).

확정봉 = 저장분(Parquet) + WS 확정봉 + 모자란 구간만 Bybit 공개 REST 보충(메모리에 보관).
진행 중 봉 = 1시간·5분은 WebSocket 상태, 그 밖의 주기는 REST(짧게 캐시).
빠진 봉은 채우지 않고 개수(gaps)만 알린다. 지표는 app.common.indicators 정의를 쓴다.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict

import polars as pl

from app.common.indicators import chart_indicators, warmup_bars
from app.common.timeutil import floor_to, now_ms

log = logging.getLogger(__name__)

STORE_DATASET = {"60": "kline", "5": "kline_5m"}        # 저장분이 있는 주기
WS_BAR = {"60": "bar60", "5": "bar5"}                   # WebSocket으로 받는 주기 → SymbolState 속성
COLS = ["open_time", "open", "high", "low", "close", "turnover"]


class KlineService:
    def __init__(self, agent):
        self.a = agent
        self.c = agent.live.chart
        self.ta = agent.cfg.research.ta
        self._bars: OrderedDict[tuple[str, str], dict[int, tuple]] = OrderedDict()
        self._asked: dict[tuple[str, str], set[int]] = {}
        self._forming: dict[tuple[str, str], tuple[int, list | None]] = {}
        self._lock = threading.Lock()

    def _cache(self, key: tuple[str, str]) -> tuple[dict[int, tuple], set[int]]:
        with self._lock:
            if key in self._bars:
                self._bars.move_to_end(key)
            else:
                self._bars[key] = {}
                self._asked[key] = set()
                while len(self._bars) > self.c.cache_symbols:
                    old, _ = self._bars.popitem(last=False)
                    self._asked.pop(old, None)
                    self._forming.pop(old, None)
            return self._bars[key], self._asked[key]

    def get(self, symbol: str, interval: str, limit: int | None = None, now: int | None = None) -> dict:
        iv = self.c.intervals[interval]
        limit = max(1, min(limit or self.c.default_limit, self.c.max_limit))
        now = now or now_ms() - self.a.clock_offset_ms
        last = floor_to(now, iv) - iv                     # 마지막 확정봉의 시작 시각
        first = last - (limit + warmup_bars(self.ta) - 1) * iv
        key = (symbol, interval)
        have, asked = self._cache(key)
        notes: list[str] = []
        src = {"store": 0, "ws": 0, "rest": 0}

        ds = STORE_DATASET.get(interval)
        df = self.a.store.read(ds, symbol) if ds else None
        if df is not None:
            for r in df.filter(pl.col("open_time").is_between(first, last)).select(COLS).rows():
                have[int(r[0])] = r                       # 저장분(REST 확정봉)이 우선
                src["store"] += 1
        st = self.a.state.symbols.get(symbol)
        ws_bar = getattr(st, WS_BAR[interval], None) if st and interval in WS_BAR else None
        if st:
            done = list(st.confirmed_60.values()) if interval == "60" else []
            if ws_bar is not None and ws_bar.confirm:
                done.append(ws_bar)
            for b in done:
                if first <= b.start <= last and b.start not in have:
                    have[b.start] = (b.start, b.open, b.high, b.low, b.close, b.turnover)
                    src["ws"] += 1

        missing = [t for t in range(first, last + 1, iv) if t not in have and t not in asked]
        provider = self.a.provider
        if missing and provider is not None:
            try:
                got = provider.kline_interval(symbol, missing[0], missing[-1], interval, iv)
                for r in got.select(COLS).rows():
                    if int(r[0]) not in have:
                        have[int(r[0])] = r
                        src["rest"] += 1
                asked.update(t for t in missing if t < last - iv)   # 방금 끝난 봉은 다음 요청 때 다시 묻는다
            except Exception as e:                        # 보충 실패는 숨기지 않고 화면에 알린다
                log.warning("kline REST 보충 실패 %s %s: %r", symbol, interval, e)
                notes.append(f"과거 봉 보충 실패({type(e).__name__}) — 저장분만 표시")
        elif missing:
            notes.append("거래소 조회 불가 — 저장분만 표시")

        bars = [have[t] for t in sorted(have) if first <= t <= last]
        live = self._live(key, iv, last, ws_bar, provider, now, notes)
        rows = bars + ([tuple(live)] if live else [])
        n_out = limit + (1 if live else 0)
        ind = chart_indicators(pl.DataFrame(rows, schema=COLS, orient="row"), self.ta) if rows else {}
        out = bars[-limit:]
        gaps = 0
        if out:
            gaps = (last - out[0][0]) // iv + 1 - len(out)
        times = {r[0] for r in out}
        row = self.a.rows.get(symbol) or {}
        return {
            "symbol": symbol, "interval": interval, "interval_ms": iv, "server_ms": now,
            "bars": [list(r) for r in out], "live": live,
            "ind": {k: v[-n_out:] for k, v in ind.items()},
            "ind_params": {"ma_f": self.ta.ma_fast, "ma_s": self.ta.ma_slow, "ma_l": self.ta.ma_long,
                           "bb_len": self.ta.bb_len, "bb_k": self.ta.bb_k, "rsi_len": self.ta.rsi_len,
                           "rsi_high": self.ta.rsi_high, "rsi_low": self.ta.rsi_low,
                           "macd": [self.ta.macd_fast, self.ta.macd_slow, self.ta.macd_signal]},
            "oi": self._oi(symbol, times),
            "funding": self._funding(symbol, iv, times),
            "gaps": gaps, "notes": notes, "sources": src, "stale": bool(row.get("stale")),
        }

    def _live(self, key, iv: int, last: int, ws_bar, provider, now: int, notes: list[str]) -> list | None:
        """진행 중 봉 [open_time, o, h, l, c, turnover]. 지금 주기의 봉이 아니면 None."""
        want = last + iv
        if key[1] in WS_BAR:
            b = ws_bar
            if b is not None and not b.confirm and b.start == want:
                return [b.start, b.open, b.high, b.low, b.close, b.turnover]
            return None
        fn = getattr(provider, "kline_forming", None)
        if fn is None:
            return None
        cached = self._forming.get(key)
        if cached and now - cached[0] < self.c.live_ttl_sec * 1000 and (cached[1] is None or cached[1][0] == want):
            return cached[1]
        try:
            f = fn(key[0], key[1], iv)
        except Exception as e:
            log.warning("진행 중 봉 조회 실패 %s %s: %r", key[0], key[1], e)
            notes.append(f"진행 중 봉 조회 실패({type(e).__name__})")
            return None
        live = [f[c] for c in COLS] if f and f["open_time"] == want else None
        self._forming[key] = (now, live)
        return live

    def oi_map(self, symbol: str, since: int) -> dict[int, float]:
        """저장된 1시간 미결제약정 표본 {시각: 값}(since 이후). 없는 시각은 넣지 않는다."""
        df = self.a.store.read("open_interest", symbol)
        if df is None:
            return {}
        return {int(t): float(v) for t, v in df.filter(pl.col("ts") >= since).select("ts", "open_interest").rows()
                if v is not None}

    def _oi(self, symbol: str, times: set[int]) -> list[list]:
        """봉 시작 시각과 같은 시각의 1시간 OI 표본만(다른 시각 값으로 채우지 않는다)."""
        df = self.a.store.read("open_interest", symbol)
        if df is None or not times:
            return []
        d = df.filter(pl.col("ts").is_in(list(times))).sort("ts")
        return [list(r) for r in d.select("ts", "open_interest").rows()]

    def _funding(self, symbol: str, iv: int, times: set[int]) -> list[list]:
        """정산된 펀딩비를 그 정산 시각이 속한 봉에 표시(한 봉에 여러 번이면 마지막 정산)."""
        df = self.a.store.read("funding", symbol)
        if df is None or not times:
            return []
        out: dict[int, float] = {}
        for ts, v in df.filter(pl.col("ts") >= min(times)).sort("ts").select("ts", "funding_rate").rows():
            t = floor_to(int(ts), iv)
            if t in times and v is not None:
                out[t] = v
        return [[t, v] for t, v in sorted(out.items())]
