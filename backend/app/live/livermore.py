"""리버모어식 모의투자 (2027-01-02 지시: "모의투자 제시리버모어식 투자로 해봐").

- **거래소에 주문을 보내지 않는다.** 대표 모의 장부(app.live.paper, uid 0)에만 올리고 더하고 닫는다. 주문 모듈(app.live.trade)을 부르지 않는다. 모델 호출 없음.
- 리버모어가 적은 원칙을 숫자로 옮긴 것이다(How to Trade in Stocks, 1940). 숫자는 책의 값이 아니라 우리가 정한 값이다(configs live.paper.livermore).
  1. 시장 방향 먼저: 비트코인이 20일 평균 위면 롱만, 아래면 숏만.
  2. 주도주만: 7일 평균 거래대금 상위 top 종목.
  3. 전환점: 확정된 1시간봉 종가가 앞 20일 최고가(숏은 최저가)를 넘고, 24시간 거래대금이 7일 평균의 vol_x 배를 넘을 때.
  4. 작게 시작해 맞을 때만 더한다: 계획한 크기의 20%로 시작, 첫 진입가보다 5% 갈 때마다 20% · 20% · 40%. 손해일 때는 절대 더하지 않는다.
  5. 마지막에 산 값에서 10% 반대로 가면 모두 정리. 한 번이라도 더한 뒤에는 가장 좋았던 가격에서 15% 되돌리면 정리. 목표가는 없다.
  6. 이틀이 지나도 더할 만큼 움직이지 않았고 이익도 아니면 정리(생각이 틀린 것).
- 봉이 빠졌거나 시세가 오래됐으면 판단하지 않는다. 0이나 추정값으로 채우지 않는다.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from app.common.config import LivermoreCfg
from app.common.timeutil import now_ms
from app.live.paper import PaperBook, PaperError

log = logging.getLogger("live.livermore")
H1 = 3_600_000
BATCH, UID = "livermore", 0
SIDE = {1: "long", -1: "short"}


def pivot(bars: list[tuple], c: LivermoreCfg) -> dict | None:
    """확정 1시간봉(오래된 → 최신, (시작, 고가, 저가, 종가, 거래대금), 빠진 봉 없음) 하나 묶음의 전환점 판정 재료. 모자라면 None."""
    if len(bars) < c.pivot_hours + 1:
        return None
    last, prev = bars[-1], bars[-1 - c.pivot_hours:-1]
    hi, lo = max(b[1] for b in prev), min(b[2] for b in prev)
    day, avg = sum(b[4] for b in bars[-24:]), sum(b[4] for b in bars[-168:]) / 7
    return {"bar_ms": last[0], "close": last[3], "high": hi, "low": lo, "turnover_day": day, "turnover_avg": avg, "vol_x": day / avg if avg > 0 else 0.0,
            "side": 1 if last[3] > hi else -1 if last[3] < lo else 0, "chg_7d": (last[3] / bars[-169][3] - 1) * 100}


class Livermore:
    """한 시간에 한 번 plan() 으로 새 전환점을 찾고, 그 사이에는 step() 으로 더하기 · 손절선 올리기를 본다. 손절 체결은 장부(PaperBook.step)가 한다."""

    def __init__(self, db_path: Path, cfg: LivermoreCfg, paper: PaperBook, clock=now_ms):
        self.c, self.paper, self._clock = cfg, paper, clock
        self._lock = threading.Lock()
        self.last: dict = {"ms": None, "direction": None, "looked": 0, "skipped": 0, "picks": [], "note": "아직 확인 전"}
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS livermore_pos (trade_id INTEGER PRIMARY KEY, first_price REAL NOT NULL, unit_usdt REAL NOT NULL,
              step INTEGER NOT NULL DEFAULT 1, peak REAL NOT NULL, ver TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS livermore_state (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)
        self.db.commit()

    # ---- 켬 · 끔 ----------------------------------------------------------------------
    def _get(self, k: str) -> str | None:
        with self._lock:
            r = self.db.execute("SELECT v FROM livermore_state WHERE k = ?", (k,)).fetchone()
        return r[0] if r else None

    def _set(self, k: str, v: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO livermore_state (k, v) VALUES (?, ?)", (k, v))
            self.db.commit()

    @property
    def enabled(self) -> bool:
        return self._get("enabled") == "1"

    def enable(self, on: bool) -> None:
        """끄면 새 진입만 멈춘다. 열린 건은 규칙대로 끝까지 본다."""
        self._set("enabled", "1" if on else "0")

    # ---- 새 진입: 확정 1시간봉마다 한 번 -------------------------------------------------
    def due(self, now: int) -> int | None:
        """지금 확인할 시각(정각)이면 그 정각을, 아니면 None. 정각에서 fresh_min 이 지났으면 그 시간은 건너뛴다(늦은 진입 방지)."""
        h = now // H1 * H1
        if not self.c.wait_sec * 1000 <= now - h <= self.c.fresh_min * 60_000 or self._get("hour") == str(h):
            return None
        return h

    def plan(self, hour: int, bars: dict[str, list[tuple]], prices: dict[str, float], now: int | None = None) -> list[dict]:
        """bars = 종목별 확정 1시간봉(마지막 봉이 hour 직전 봉이어야 쓴다). 새로 들어간 건을 돌려준다."""
        c, now = self.c, now or self._clock()
        self._set("hour", str(hour))
        facts, skipped = {}, 0
        for s, b in bars.items():
            f = pivot(b, c) if b and b[-1][0] == hour - H1 and b[-1][0] - b[0][0] == (len(b) - 1) * H1 else None
            if f is None:
                skipped += 1
            else:
                facts[s] = f
        btc = bars.get(c.market_symbol) if c.market_symbol in facts else None
        if not btc:
            self.last = {"ms": now, "direction": None, "looked": len(facts), "skipped": skipped, "picks": [], "note": "비트코인 봉이 모자라 시장 방향을 알 수 없어 들어가지 않았습니다"}
            return []
        avg = sum(b[3] for b in btc[-c.market_hours:]) / c.market_hours
        way = 1 if btc[-1][3] > avg else -1
        leaders = sorted(facts, key=lambda s: -facts[s]["turnover_avg"])[:c.top]
        picks = [s for s in leaders if facts[s]["side"] == way and facts[s]["vol_x"] >= c.vol_x and facts[s]["turnover_avg"] >= c.min_turnover_usdt]
        picks.sort(key=lambda s: -abs(facts[s]["chg_7d"]))
        out, seen = [], []
        mine = self.paper.batch(BATCH, UID)
        for s in picks:
            f, why = facts[s], None
            if sum(t["status"] == "open" for t in mine) + len(out) >= c.max_open:
                why = f"동시에 {c.max_open}종목까지"
            elif any(t["symbol"] == s and (t["status"] == "open" or now - (t["closed_ms"] or 0) < c.cooldown_hours * H1) for t in mine):
                why = "들고 있거나 정리한 지 하루가 안 됨"
            elif not prices.get(s):
                why = "실시간 가격이 없거나 오래됨"
            if why is None:
                try:
                    out.append(self._enter(s, way, f, prices[s], avg, now))
                except PaperError as e:
                    why = str(e)
            seen.append({"symbol": s, "side": SIDE[way], "vol_x": round(f["vol_x"], 2), "entered": why is None, "why": why})
        self.last = {"ms": now, "direction": SIDE[way], "looked": len(facts), "skipped": skipped, "picks": seen, "leaders": leaders,
                     "note": "새로 전환점을 넘은 종목이 없습니다" if not seen else ""}
        return out

    def _enter(self, sym: str, d: int, f: dict, price: float, btc_avg: float, now: int) -> dict:
        c = self.c
        fill = price * (1 + d * c.slip_pct / 100)
        line = f["high"] if d > 0 else f["low"]
        note = (f"1시간봉 종가 {f['close']:g}가 앞 {c.pivot_hours // 24}일 {'최고가' if d > 0 else '최저가'} {line:g}를 넘음 · 24시간 거래대금이 7일 평균의 {f['vol_x']:.1f}배 · "
                f"비트코인이 20일 평균({btc_avg:,.0f}) {'위' if d > 0 else '아래'} · 계획한 크기의 {c.parts[0] * 100:g}%로 시작, {c.step_pct:g}% 갈 때마다 더함")
        t = self.paper.place({"symbol": sym, "side": SIDE[d], "entry": fill, "stop": fill * (1 - d * c.stop_pct / 100), "tp1": fill * (11 if d > 0 else 0.01),
                              "leverage": c.leverage, "margin_pct": c.full_pct * c.parts[0] / c.leverage, "action": "리버모어식 시작", "note": note,
                              "slip_pct": c.slip_pct, "hold_hours": c.max_hold_hours}, fill, batch=BATCH, rule=f"리버모어식 {c.ver}", uid=UID)
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO livermore_pos (trade_id, first_price, unit_usdt, step, peak, ver) VALUES (?,?,?,1,?,?)",
                            (t["id"], fill, t["equity_at"] * c.full_pct / 100, fill, c.ver))
            self.db.commit()
        return t

    # ---- 들고 있는 건: 더하기 · 손절선 · 정리 ----------------------------------------------
    def step(self, prices: dict[str, float], now: int | None = None) -> list[dict]:
        c, now, out = self.c, now or self._clock(), []
        for t in self.paper.batch(BATCH, UID, live=True):
            p, d = prices.get(t["symbol"]), 1 if t["side"] == "long" else -1
            with self._lock:
                r = self.db.execute("SELECT first_price, unit_usdt, step, peak FROM livermore_pos WHERE trade_id = ?", (t["id"],)).fetchone()
            if not p or r is None or t["status"] != "open" or (p - t["stop"]) * d <= 0:        # 손절선에 닿은 건은 장부가 정리한다
                continue
            first, unit, k, peak = r
            k0, peak0, stop = k, peak, t["stop"]
            better = max if d > 0 else min
            try:
                while k < len(c.parts) and (p - first * (1 + d * c.step_pct * k / 100)) * d >= 0:
                    fill = p * (1 + d * c.slip_pct / 100)
                    self.paper.add(t["id"], unit * c.parts[k] / fill, fill)
                    k, stop = k + 1, better(stop, fill * (1 - d * c.stop_pct / 100))
                    out.append({"trade": t, "what": f"add{k}", "price": fill})
            except PaperError as e:                                  # 증거금이 모자라면 더하지 않고 들고만 간다
                log.info("livermore: #%s %s 더하지 못함: %s", t["id"], t["symbol"], e)
            peak = better(peak, p)
            if k > 1:
                stop = better(stop, peak * (1 - d * c.trail_pct / 100))
            if (k, peak) != (k0, peak0):
                with self._lock:
                    self.db.execute("UPDATE livermore_pos SET step = ?, peak = ? WHERE trade_id = ?", (k, peak, t["id"]))
                    self.db.commit()
            try:
                if stop != t["stop"]:
                    self.paper.set_stop(t["id"], stop)
                if k == 1 and now - t["filled_ms"] >= c.idle_hours * H1 and (p - t["fill_price"]) * d <= 0:
                    out.append({"trade": self.paper.close(t["id"], p, UID, "idle"), "what": "idle", "price": p})
            except PaperError:                                       # 그 사이 장부가 손절선에서 닫았다
                continue
        return out

    # ---- 보기 --------------------------------------------------------------------------
    def view(self) -> dict:
        with self._lock:
            pos = {r[0]: {"step": r[1], "peak": r[2]} for r in self.db.execute("SELECT trade_id, step, peak FROM livermore_pos")}
        ts = self.paper.batch(BATCH, UID)
        return {"enabled": self.enabled, "rules": self.c.model_dump(), "last": self.last, "parts": len(self.c.parts), "done": self.paper.stats([t for t in ts if t["status"] == "closed"]),
                "steps": {t["id"]: pos[t["id"]]["step"] for t in ts if t["id"] in pos}}
