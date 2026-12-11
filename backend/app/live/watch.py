"""보유 종목 추적: 진입가·진입 후 최고가와 흐름 약화 조건.

조건은 사용자가 config로 정한 점검 기준이며 매매 지시가 아니다(P-9). 확률을 표시하지 않는다(P-8).
지표(RSI·볼린저·이평)는 확정 1시간봉만 쓴다. 진행 중 봉은 쓰지 않는다.
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from app.common.config import WatchCfg

WATCH_LABELS = {
    "watch_trail": "추적: 최고가 대비 되밀림",
    "watch_stop": "추적: 매수가 대비 손실",
    "watch_rsi_cool": "추적: RSI 과열 후 꺾임",
    "watch_bb_back": "추적: 볼린저 상단 위→안",
    "watch_ma_break": "추적: 1시간 이평 이탈",
    "watch_oi_exit": "추적: 가격·OI 동반 감소",
    "watch_funding_hot": "추적: 펀딩비 과열",
    "watch_liq_down": "추적: 청산 동반 하락",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch (
  symbol TEXT PRIMARY KEY,
  entry_price REAL NOT NULL,
  entry_ms INTEGER NOT NULL,
  peak REAL NOT NULL,
  peak_ms INTEGER NOT NULL,
  note TEXT
);
"""


@dataclass
class Watch:
    symbol: str
    entry_price: float
    entry_ms: int
    peak: float
    peak_ms: int
    note: str = ""


class WatchBook:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False)
        self._con.executescript(SCHEMA)
        self._lock = threading.Lock()
        self.items: dict[str, Watch] = {}
        for r in self._con.execute("SELECT symbol, entry_price, entry_ms, peak, peak_ms, note FROM watch"):
            self.items[r[0]] = Watch(*r[:5], note=r[5] or "")

    def _save(self, w: Watch) -> None:
        with self._lock:
            self._con.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?,?,?,?)",
                              (w.symbol, w.entry_price, w.entry_ms, w.peak, w.peak_ms, w.note))
            self._con.commit()

    def add(self, symbol: str, entry_price: float, entry_ms: int, note: str = "") -> Watch:
        if not entry_price or entry_price <= 0:
            raise ValueError("entry_price must be > 0")
        w = Watch(symbol, float(entry_price), int(entry_ms), float(entry_price), int(entry_ms), note)
        self.items[symbol] = w
        self._save(w)
        return w

    def remove(self, symbol: str) -> bool:
        with self._lock:
            self._con.execute("DELETE FROM watch WHERE symbol = ?", (symbol,))
            self._con.commit()
        return self.items.pop(symbol, None) is not None

    def update_peak(self, symbol: str, price: float | None, ts: int) -> bool:
        w = self.items.get(symbol)
        if w is None or price is None or price <= w.peak:
            return False
        w.peak, w.peak_ms = price, ts
        self._save(w)
        return True

    def close(self) -> None:
        self._con.close()


# ---- 1시간봉 지표 (확정봉만) ------------------------------------------------
def rsi_series(closes: list[float], n: int) -> list[float | None]:
    """Wilder RSI. 앞 n개는 None."""
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _mean_sd(xs: list[float]) -> tuple[float, float]:
    m = sum(xs) / len(xs)
    return m, (sum((x - m) ** 2 for x in xs) / len(xs)) ** 0.5


def indicators(closes: list[float], c: WatchCfg) -> dict:
    """확정 1시간봉 종가 목록(오래된 → 최신)에서 최신 지표."""
    out: dict = {"bars": len(closes), "rsi": None, "rsi_recent_max": None, "bb_upper": None,
                 "bb_upper_prev": None, "ma": None, "close": closes[-1] if closes else None,
                 "close_prev": closes[-2] if len(closes) > 1 else None}
    r = rsi_series(closes, c.rsi_len)
    if r and r[-1] is not None:
        out["rsi"] = round(r[-1], 1)
        recent = [x for x in r[-(c.rsi_lookback_bars + 1):-1] if x is not None]
        out["rsi_recent_max"] = round(max(recent), 1) if recent else None
    if len(closes) >= c.bb_len + 1:
        m, sd = _mean_sd(closes[-c.bb_len:])
        out["bb_upper"] = m + c.bb_k * sd
        m0, sd0 = _mean_sd(closes[-c.bb_len - 1:-1])
        out["bb_upper_prev"] = m0 + c.bb_k * sd0
    if len(closes) >= c.ma_len:
        out["ma"] = sum(closes[-c.ma_len:]) / c.ma_len
    return out


def evaluate_watch(w: Watch, row: dict | None, ind: dict, c: WatchCfg) -> dict:
    """흐름 약화 조건 목록. 데이터가 없으면 그 조건은 '판단 불가'(on=None)."""
    row = row or {}
    price = row.get("price")
    stale = bool(row.get("stale"))
    conds: list[dict] = []

    def add(key: str, on: bool | None, detail: str) -> None:
        conds.append({"key": key, "label": WATCH_LABELS[key], "on": None if stale else on, "detail": detail})

    pnl = (price / w.entry_price - 1) * 100 if price else None
    dd = (price / w.peak - 1) * 100 if price else None
    add("watch_trail", None if dd is None else dd <= -c.trail_pct,
        "-" if dd is None else f"최고가 {w.peak:g} 대비 {dd:+.2f}% (기준 -{c.trail_pct:g}%)")
    add("watch_stop", None if pnl is None else pnl <= -c.stop_pct,
        "-" if pnl is None else f"매수가 {w.entry_price:g} 대비 {pnl:+.2f}% (기준 -{c.stop_pct:g}%)")
    rsi, rmax = ind.get("rsi"), ind.get("rsi_recent_max")
    add("watch_rsi_cool", None if rsi is None or rmax is None else (rmax >= c.rsi_high and rsi < c.rsi_high),
        "-" if rsi is None else f"RSI {rsi} (직전 {c.rsi_lookback_bars}봉 최고 {rmax}, 기준 {c.rsi_high:g})")
    cl, clp, bu, bup = ind.get("close"), ind.get("close_prev"), ind.get("bb_upper"), ind.get("bb_upper_prev")
    add("watch_bb_back", None if None in (cl, clp, bu, bup) else (clp > bup and cl <= bu),
        "-" if bu is None else f"최신 1시간 마감 {cl:g} / 상단 {bu:.6g}")
    ma = ind.get("ma")
    add("watch_ma_break", None if ma is None or cl is None else cl < ma,
        "-" if ma is None else f"최신 1시간 마감 {cl:g} / {c.ma_len}이평 {ma:.6g}")
    oi, ch1 = row.get("oi_chg_1h"), row.get("chg_1h")
    add("watch_oi_exit", None if oi is None or ch1 is None else (oi <= -c.oi_drop_pct and ch1 < 0),
        "-" if oi is None or ch1 is None else f"OI 1시간 {oi:+.2f}%, 가격 1시간 {ch1:+.2f}%")
    f, fh = row.get("funding"), row.get("funding_high")
    if f is None:
        fdet = "-"
    elif fh is None:
        fdet = f"펀딩 {f * 100:.4f}%"
    else:
        fdet = f"펀딩 {f * 100:.4f}% (90일 상위 1% {fh * 100:.4f}%)"
    add("watch_funding_hot", None if f is None or fh is None else f >= fh, fdet)
    trig, ch5 = row.get("triggered") or [], row.get("chg_5m")
    add("watch_liq_down", None if ch5 is None else ("liq_5m" in trig and ch5 < 0),
        "-" if ch5 is None else f"5분 청산 {row.get('liq_5m') or 0:,.0f} USDT, 가격 5분 {ch5:+.2f}%")
    return {**asdict(w), "price": price, "pnl_pct": None if pnl is None else round(pnl, 2),
            "from_peak_pct": None if dd is None else round(dd, 2), "stale": stale,
            "indicators": {k: ind.get(k) for k in ("bars", "rsi", "rsi_recent_max", "bb_upper", "ma", "close")},
            "conditions": conds, "on": [x["key"] for x in conds if x["on"]]}
