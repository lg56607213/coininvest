"""급등 초기 실시간 모의 진입 (2026-12-28 지시: "5분봉으로 계산하되 실시간으로 확인 후 진입", "5분이면 이미 급등 이후", "손절 익절은 매수매도세를 보면서 진행").

- **거래소에 주문을 보내지 않는다.** 모의 장부(app.live.paper)에만 올리고 닫는다. 주문 모듈(app.live.trade)을 부르지 않는다. 모델 호출 없음.
- 서버가 이미 받고 있는 실시간 값(시세 · 진행 중인 5분봉 · 시장가 체결 1분 통 · 미결제약정)만 쓴다. 거래소에 새로 묻지 않는다.
- 진입: 봉이 끝나기를 기다리지 않는다. 진행 중인 5분봉의 거래대금은 지난 시간만큼 환산하고, 신호가 confirm_ms 동안 이어지면 진입한다.
  이미 많이 올랐으면(max_rise_pct · max_run_pct) 들어가지 않고 '늦음'으로 적어, 들어갔다면 어땠을지를 계산만 한다.
- 체결 가정: 판단한 순간의 가격이 아니라 그 다음 확인 때의 매도 1호가(정리는 매수 1호가)에 slip_pct 를 더 불리하게 붙인다.
- 정리: 마지막 손절(stop_pct)은 진입 때 정해 두고 바로 처리한다. 그 전에 시장가 매도가 우세해지고 가격이 밀리면 정리한다(_flow_exit). 고정 익절은 없다.
- 비교 기록(early_log): 같은 신호를 다르게 했을 때를 계산만 해서 함께 남긴다.
    real  모의 장부에 실제로 올린 건           trail 같은 진입 + 고정 손절 trail_stop_pct · 최고가에서 trail_pct 내려오면 정리
    close 5분봉이 끝난 뒤 진입했을 때          late  이미 많이 올라 건너뛴 신호          full  자리(증거금 · 건수)가 모자라 못 들어간 신호
- 값을 모르면(체결 수집이 빠짐 · 이력 부족 · 시세 지연) 신호로 치지 않는다. 0 이나 추정값으로 채우지 않는다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

from app.common.config import EarlyCfg
from app.common.timeutil import now_ms
from app.live.state import M5, MarketState, SymbolState
from app.live.tradeflow import MIN, TradeFlow

log = logging.getLogger("live.early")
BATCH = "early"
KINDS = ("real", "trail", "close", "late", "full")
REASONS = {"stop": "마지막 손절", "even": "본전 정리", "flow": "매도세 우세로 정리", "flow_oi": "매수 약화와 미결제약정 감소로 정리",
           "trail": "최고가에서 되밀려 정리", "time": "보유 기한", "outside": "장부에서 먼저 닫힘"}
COLS = ("id", "kind", "ver", "symbol", "trade_id", "signal_ms", "fill_ms", "signal_price", "fill_price", "rise_pct", "run_pct", "facts",
        "stop", "peak", "status", "exit_ms", "exit_price", "reason", "pnl_pct", "note")


def buy_share(tf: TradeFlow, sym: str, now: int, minutes: int) -> tuple[float, float] | None:
    """최근 minutes 개 1분 통(진행 중인 분 포함)의 (시장가 매수 비중 %, 체결 금액). 수집이 빠졌거나 체결이 없으면 None."""
    m = now // MIN * MIN
    a = m - (minutes - 1) * MIN
    if not tf.covered(sym, a, max(a, min(now, tf.last_ms))):
        return None
    cells = [c for k in range(a, m + 1, MIN) if (c := (tf.b.get(sym) or {}).get(k))]
    tot = sum(c[0] + c[1] for c in cells)
    return (sum(c[0] for c in cells) / tot * 100, tot) if tot > 0 else None


class EarlyBook:
    """신호 판정과 비교 기록. tick() 은 이벤트 루프에서 부르고, 장부에 쓸 일은 돌려주는 목록으로 넘긴다."""

    def __init__(self, db_path: Path, cfg: EarlyCfg, fee_pct: float, clock=now_ms):
        self.c, self.fee, self._clock = cfg, fee_pct, clock
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS early_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ver TEXT NOT NULL, symbol TEXT NOT NULL, trade_id INTEGER,
              signal_ms INTEGER NOT NULL, fill_ms INTEGER NOT NULL, signal_price REAL NOT NULL, fill_price REAL NOT NULL, rise_pct REAL, run_pct REAL,
              facts TEXT NOT NULL DEFAULT '{}', stop REAL NOT NULL, peak REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open', exit_ms INTEGER,
              exit_price REAL, reason TEXT, pnl_pct REAL, note TEXT NOT NULL DEFAULT '');
            CREATE INDEX IF NOT EXISTS early_log_status ON early_log(status, id);
            CREATE TABLE IF NOT EXISTS early_state (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)
        self.db.commit()
        self.open: dict[int, dict] = {r["id"]: r for r in self._rows("WHERE status = 'open'")}
        self.pending: dict[str, dict] = {}                 # 종목 → 이어지는지 보고 있는 신호
        self.seen_bar: dict[str, int] = {}                 # 종목 → 마감 뒤 진입을 이미 본 5분봉
        self.last: dict[tuple[str, str], int] = {}         # (종류, 종목) → 마지막 기록 시각
        for k, s, ms in self.db.execute("SELECT kind, symbol, MAX(fill_ms) FROM early_log GROUP BY kind, symbol"):
            self.last[(k, s)] = ms
        self.bad: dict[int, int] = {}                      # 건 → 매도세 우세가 시작된 시각
        self.faded = 0                                     # 확인하는 동안 사라진 신호 수(이번 가동)

    # ---- 저장 ------------------------------------------------------------------------
    def _rows(self, where: str = "", args: tuple = ()) -> list[dict]:
        return [(r := dict(zip(COLS, x))) | {"facts": json.loads(r["facts"])}
                for x in self.db.execute(f"SELECT {', '.join(COLS)} FROM early_log {where} ORDER BY id", args).fetchall()]

    @property
    def enabled(self) -> bool:
        with self._lock:
            r = self.db.execute("SELECT v FROM early_state WHERE k = 'enabled'").fetchone()
        return bool(r and r[0] == "1")

    def enable(self, on: bool) -> None:
        """켬 · 끔. 끄면 새 진입만 멈추고 열린 건은 규칙대로 끝까지 본다."""
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO early_state (k, v) VALUES ('enabled', ?)", ("1" if on else "0",))
            self.db.commit()
        self.pending.clear()

    def add(self, kind: str, sig: dict, fill: float, now: int, trade_id: int | None = None, note: str = "") -> dict:
        stop = fill * (1 - (self.c.trail_stop_pct if kind == "trail" else self.c.stop_pct) / 100)
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO early_log (kind, ver, symbol, trade_id, signal_ms, fill_ms, signal_price, fill_price, rise_pct, run_pct, facts, stop, peak, note)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, self.c.ver, sig["symbol"], trade_id, sig["ms"], now, sig["price"], fill, sig["rise"], sig["run"],
                 json.dumps(sig, ensure_ascii=False), stop, fill, note[:300]))
            self.db.commit()
            r = self._rows("WHERE id = ?", (cur.lastrowid,))[0]
        self.open[r["id"]] = r
        self.last[(kind, sig["symbol"])] = now
        return r

    def finish(self, r: dict, price: float, reason: str, now: int) -> None:
        r |= {"status": "closed", "exit_ms": now, "exit_price": price, "reason": reason,
              "pnl_pct": round((price / r["fill_price"] - 1) * 100 - self.fee * (1 + price / r["fill_price"]), 4)}
        with self._lock:
            self.db.execute("UPDATE early_log SET status = 'closed', exit_ms = ?, exit_price = ?, reason = ?, pnl_pct = ?, peak = ?, stop = ? WHERE id = ?",
                            (now, price, reason, r["pnl_pct"], r["peak"], r["stop"], r["id"]))
            self.db.commit()
        self.open.pop(r["id"], None)
        self.bad.pop(r["id"], None)

    # ---- 신호 ------------------------------------------------------------------------
    def facts(self, st: SymbolState, tf: TradeFlow, now: int, closed: bool = False) -> dict | None:
        """한 종목의 지금 값. closed=True 면 방금 끝난 5분봉 기준. now 는 거래소 시각. 하나라도 모르면 None."""
        c, bar = self.c, st.bar5
        if closed:
            bar = st.confirmed_5.get(now // M5 * M5 - M5)
        price = st.price
        if bar is None or not price or bar.open <= 0 or (not closed and (bar.confirm or bar.start != now // M5 * M5)):
            return None
        rise = (price / bar.open - 1) * 100
        if rise < c.min_rise_pct:                          # 대부분의 종목은 여기서 끝난다(계산을 아낀다)
            return None
        prev = [st.confirmed_5.get(bar.start - i * M5) for i in range(1, c.high_bars + 1)]
        if any(b is None for b in prev):
            return None
        usual = sum(b.turnover for b in prev[:c.usual_bars]) / c.usual_bars
        frac = 1.0 if closed else max(bar.elapsed_frac(now), c.min_elapsed_sec * 1000 / M5)
        flow = buy_share(tf, st.symbol, now if not closed else bar.start + M5 - 1, c.flow_min)
        oi0, oi = st.value_ago(st.oi_hist, now, c.oi_min * MIN, max_gap_ms=c.oi_min * MIN), st.num("openInterest")
        if usual <= 0 or flow is None or not oi0 or oi is None:
            return None
        low = min([b.low for b in prev[:c.run_bars]] + [bar.low])
        return {"symbol": st.symbol, "ms": now, "price": price, "bar_ms": bar.start, "bar_open": bar.open, "rise": round(rise, 3),
                "run": round((price / low - 1) * 100, 3), "vol_x": round(bar.turnover / frac / usual, 2), "turnover": round(bar.turnover),
                "buy_pct": round(flow[0], 1), "oi_pct": round((oi / oi0 - 1) * 100, 3), "high_gap": round((price / max(b.high for b in prev) - 1) * 100, 3),
                "lag_ms": now - st.last_exch_ts, "sec_in_bar": round((now - bar.start) / 1000)}

    def is_signal(self, f: dict | None, turnover_24h: float | None) -> bool:
        c = self.c
        return bool(f and (turnover_24h or 0) >= c.min_turnover_24h_usdt and f["turnover"] >= c.min_turnover_usdt and f["vol_x"] >= c.min_vol_x
                    and f["high_gap"] > 0 and f["buy_pct"] >= c.min_buy_pct and f["oi_pct"] >= c.min_oi_pct)

    def is_late(self, f: dict) -> bool:
        return f["rise"] > self.c.max_rise_pct or f["run"] > self.c.max_run_pct

    def _free(self, kind: str, sym: str, now: int) -> bool:
        return (now - self.last.get((kind, sym), 0) >= self.c.cooldown_min * MIN
                and not any(r["kind"] == kind and r["symbol"] == sym for r in self.open.values()))

    # ---- 정리 ------------------------------------------------------------------------
    def _exit(self, r: dict, st: SymbolState, tf: TradeFlow, bid: float, xnow: int, now: int) -> str | None:
        """열린 건 하나: 지금 정리할 이유(없으면 None). 손절선과 최고가를 갱신한다."""
        c = self.c
        if bid <= r["stop"]:
            return "stop" if r["stop"] < r["fill_price"] else "trail" if r["kind"] == "trail" else "even"
        r["peak"] = max(r["peak"], bid)
        if now - r["fill_ms"] >= c.max_hold_hours * 60 * MIN:
            return "time"
        if r["kind"] == "trail":
            r["stop"] = max(r["stop"], r["peak"] * (1 - c.trail_pct / 100))
            return None
        if r["peak"] >= r["fill_price"] * (1 + c.even_after_pct / 100):
            r["stop"] = max(r["stop"], r["fill_price"] * (1 + 2 * (self.fee + c.slip_pct) / 100))
        why = self._flow_exit(st, tf, xnow) if now - r["fill_ms"] >= c.min_hold_sec * 1000 else None
        if why is None:
            self.bad.pop(r["id"], None)
            return None
        return why if now - self.bad.setdefault(r["id"], now) >= c.exit_confirm_sec * 1000 else None      # 한순간의 매도에 놀라 나오지 않게

    def _flow_exit(self, st: SymbolState, tf: TradeFlow, now: int) -> str | None:
        """매수매도세가 꺾였는가: 최근 exit_flow_min 분의 가격이 밀리는데 (1) 시장가 매도 우세이거나 (2) 매수가 약하고 미결제약정도 준다."""
        c, p = self.c, st.price
        p0 = st.value_ago(st.price_hist, now, c.exit_flow_min * MIN)
        flow = buy_share(tf, st.symbol, now, c.exit_flow_min)
        if p is None or p0 is None or flow is None or p >= p0:
            return None
        if flow[0] <= c.exit_buy_pct:
            return "flow"
        oi0, oi = st.value_ago(st.oi_hist, now, 5 * MIN, max_gap_ms=c.oi_min * MIN), st.num("openInterest")
        return "flow_oi" if flow[0] <= c.exit_weak_pct and oi0 and oi is not None and (oi / oi0 - 1) * 100 <= -c.exit_oi_drop_pct else None

    # ---- 1초마다 ----------------------------------------------------------------------
    def tick(self, state: MarketState, rows: dict[str, dict], now: int, offset_ms: int = 0, on: bool = True) -> list[dict]:
        """한 번 본다. 돌려주는 것: 할 일 [{do: 'enter' | 'shadow' | 'exit', …}]. now 는 이 서버 시각, offset_ms 는 (서버 - 거래소) 시계 차이."""
        c, xnow, todo = self.c, now - offset_ms, []
        half = c.slip_pct / 100
        for r in list(self.open.values()):
            st = state.symbols.get(r["symbol"])
            bid = st.num("bid1Price") if st else None
            if not bid or (rows.get(r["symbol"]) or {}).get("stale", True):
                continue
            why = self._exit(r, st, state.trades, bid, xnow, now)
            if why:
                todo.append({"do": "exit", "row": r, "price": bid * (1 - half), "why": why})
        if not on:
            return todo
        for sym, row in rows.items():
            st = state.symbols.get(sym)
            if st is None or row.get("stale") or not (ask := st.num("ask1Price")):
                continue
            fill, t24, p = ask * (1 + half), row.get("turnover_24h"), self.pending.get(sym)
            if p and p["go"]:                              # 앞 확인에서 진입하기로 했다 → 주문이 가는 시간만큼 지난 지금 가격으로 체결
                del self.pending[sym]
                todo.append({"do": "enter", "sig": p["sig"], "ask": ask, "fill": fill})
                continue
            f = self.facts(st, state.trades, xnow)
            if self.is_signal(f, t24):
                if self.is_late(f):
                    self.pending.pop(sym, None)
                    if self._free("late", sym, now) and self._free("real", sym, now):
                        self.last[("late", sym)] = now
                        todo.append({"do": "shadow", "kind": "late", "sig": f | {"ms": now}, "fill": fill})
                elif p:
                    p["go"] = now - p["sig"]["ms"] >= c.confirm_ms
                elif self._free("real", sym, now):
                    self.pending[sym] = {"sig": f | {"ms": now}, "go": c.confirm_ms <= 0}
            elif p:
                del self.pending[sym]
                self.faded += 1
            bar = xnow // M5 * M5 - M5                     # 방금 끝난 5분봉: 마감을 기다렸다가 들어갔을 때
            if self.seen_bar.get(sym) != bar and bar in st.confirmed_5:
                self.seen_bar[sym] = bar
                f = self.facts(st, state.trades, xnow, closed=True) if xnow - bar - M5 <= 30_000 else None
                if self.is_signal(f, t24) and not self.is_late(f) and self._free("close", sym, now):
                    self.last[("close", sym)] = now
                    todo.append({"do": "shadow", "kind": "close", "sig": f | {"ms": now}, "fill": fill})
        return todo

    # ---- 보기 ------------------------------------------------------------------------
    @staticmethod
    def stats(rs: list[dict]) -> dict:
        ps = sorted((r["pnl_pct"] for r in rs), reverse=True)
        if not ps:
            return {"n": 0}
        n = len(ps)
        wait = sorted(r["fill_ms"] - r["signal_ms"] for r in rs)
        return {"n": n, "wins": sum(p > 0 for p in ps), "win_rate": round(sum(p > 0 for p in ps) / n * 100, 1), "avg_pct": round(sum(ps) / n, 3),
                "median_pct": round(ps[n // 2], 3), "best_pct": round(ps[0], 2), "worst_pct": round(ps[-1], 2),
                "sum_pct": round(sum(ps), 2), "top10_sum_pct": round(sum(ps[:max(1, n // 10)]), 2),      # 상위 10% 건이 벌어 준 합("10개 중 1~2개만 돼도 이익"의 확인)
                "wait_ms_median": wait[n // 2], "rise_pct_median": round(sorted(r["rise_pct"] for r in rs)[n // 2], 2),
                "hold_min_median": round(sorted(r["exit_ms"] - r["fill_ms"] for r in rs)[n // 2] / MIN, 1)}

    def view(self, since_ms: int = 0, limit: int = 50) -> dict:
        with self._lock:
            rows = self._rows("WHERE signal_ms >= ?", (since_ms,))
        done = [r for r in rows if r["status"] == "closed" and r["reason"] != "outside"]
        vers = list(dict.fromkeys(r["ver"] for r in rows))
        return {"enabled": self.enabled, "ver": self.c.ver, "rules": self.c.model_dump(), "reasons": REASONS, "faded": self.faded, "now": self._clock(),
                "stats": {v: {k: self.stats([r for r in done if r["kind"] == k and r["ver"] == v]) for k in KINDS} for v in vers},
                "open": [r for r in rows if r["status"] == "open"], "recent": [r for r in rows if r["status"] == "closed"][::-1][:limit]}
