"""시장가 체결 흐름(publicTrade). 사용자의 2026-12-22 지시: "매수할 때 동반되는 거래량, 매도할 때 거래량을 보고
매수 물량을 떠넘기는 건지, 매도세가 감소해서 지지가 만들어지는지도 봐 줘".

Bybit 공개 체결 스트림(publicTrade.{symbol})의 각 체결에는 시장가로 들어온 쪽(S = Buy | Sell)이 적혀 있다.
여기서는 종목별 1분 통에 시장가 매수 금액·시장가 매도 금액(수량 × 가격, USDT)만 모은다. 주문을 내지 않고, 개별 체결은 남기지 않는다.

수집이 끊긴 구간은 값을 지어내지 않는다: 종목별 수집 시작 시각(first)과 끊긴 구간(gaps)을 따로 적어 두고,
그 구간에 걸친 봉은 None(판단 불가)으로 돌려준다. 재시작해도 이어지도록 sqlite 에 저장한다.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

MIN = 60_000


class TradeFlow:
    def __init__(self, keep_min: int = 360):
        self.keep_ms = keep_min * MIN
        self.b: dict[str, dict[int, list[float]]] = {}     # 종목 → {분 시작 ms: [시장가 매수 금액, 시장가 매도 금액]}
        self.first: dict[str, int] = {}                    # 종목 → 수집을 시작한 시각
        self.gaps: dict[str, list[list[int]]] = {}         # 종목 → 수집이 끊긴 구간 [[시작, 끝]]
        self.saved_ms = 0                                  # 저장분의 마지막 저장 시각(없으면 0)
        self.last_ms = 0                                   # 마지막으로 체결 메시지를 받은 시각
        self.trades = 0

    # ---- 수집 ----------------------------------------------------------------------
    def add(self, sym: str, data: list, recv_ms: int) -> None:
        d = self.b.get(sym)
        if d is None:
            d = self.b[sym] = {}
        for x in data:
            if x.get("BT"):                                # 장외 대량 체결은 호가창을 거치지 않으므로 뺀다
                continue
            try:
                m = int(x["T"]) // MIN * MIN
                amt = float(x["v"]) * float(x["p"])
            except (KeyError, TypeError, ValueError):
                continue
            cell = d.get(m)
            if cell is None:
                cell = d[m] = [0.0, 0.0]
            cell[0 if x.get("S") == "Buy" else 1] += amt
            self.trades += 1
        if recv_ms > self.last_ms:
            self.last_ms = recv_ms

    def reconnect(self, symbols: list[str], last_msg_ms: int, now: int) -> None:
        """연결이 (다시) 맺어졌다. 처음 보는 종목은 지금부터 수집, 수집하던 종목은 끊긴 동안을 빈 구간으로 적는다."""
        start = last_msg_ms or self.saved_ms
        for s in symbols:
            if s not in self.first or not start:
                self.first[s] = now
                self.gaps.pop(s, None)
            elif now > start:
                self.gaps.setdefault(s, []).append([start, now])

    # ---- 조회 ----------------------------------------------------------------------
    def covered(self, sym: str, a: int, b: int) -> bool:
        """[a, b) 동안 빠짐없이 수집했는가."""
        f = self.first.get(sym)
        if f is None or a < f or b > self.last_ms:
            return False
        return not any(g0 < b and g1 > a for g0, g1 in self.gaps.get(sym, ()))

    def bars(self, sym: str, starts: list[int], interval_ms: int = 5 * MIN) -> list[tuple[float, float] | None]:
        """봉 시작 시각마다 (시장가 매수 금액, 시장가 매도 금액). 수집이 빠진 봉은 None."""
        d = self.b.get(sym) or {}
        out: list[tuple[float, float] | None] = []
        for t in starts:
            if not self.covered(sym, t, t + interval_ms):
                out.append(None)
                continue
            buy = sell = 0.0
            for m in range(t, t + interval_ms, MIN):
                cell = d.get(m)
                if cell:
                    buy += cell[0]
                    sell += cell[1]
            out.append((buy, sell))
        return out

    def status(self) -> dict:
        return {"symbols": len(self.b), "trades": self.trades, "last_ms": self.last_ms, "saved_ms": self.saved_ms,
                "minutes": sum(len(d) for d in self.b.values())}

    # ---- 저장 ----------------------------------------------------------------------
    def snapshot(self, now: int) -> dict:
        """저장할 내용(이벤트 루프에서 부른다 — 쓰기는 스레드에서 해도 되도록 복사해 넘긴다). 오래된 통·구간도 여기서 버린다."""
        lim = now - self.keep_ms
        for d in self.b.values():
            for k in [k for k in d if k < lim]:
                del d[k]
        for s in list(self.gaps):
            self.gaps[s] = [g for g in self.gaps[s] if g[1] > lim]
            if not self.gaps[s]:
                del self.gaps[s]
        since = max(lim, (self.saved_ms or 0) - 2 * MIN)      # 직전 저장 뒤 바뀌었을 수 있는 분만 다시 쓴다
        rows = [(s, m, c[0], c[1]) for s, d in self.b.items() for m, c in d.items() if m >= since]
        return {"rows": rows, "lim": lim, "now": now,
                "meta": json.dumps({"saved_ms": self.last_ms or now, "first": self.first, "gaps": self.gaps})}

    @staticmethod
    def write(path: Path, snap: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        try:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS tf_min (symbol TEXT NOT NULL, ts INTEGER NOT NULL, buy REAL NOT NULL, sell REAL NOT NULL,
                                                   PRIMARY KEY (symbol, ts)) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS tf_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            con.executemany("INSERT INTO tf_min(symbol, ts, buy, sell) VALUES (?,?,?,?) "
                            "ON CONFLICT(symbol, ts) DO UPDATE SET buy = excluded.buy, sell = excluded.sell", snap["rows"])
            con.execute("DELETE FROM tf_min WHERE ts < ?", (snap["lim"],))
            con.execute("INSERT INTO tf_meta(k, v) VALUES ('state', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (snap["meta"],))
            con.commit()
        finally:
            con.close()

    def saved(self, snap: dict) -> None:
        self.saved_ms = json.loads(snap["meta"])["saved_ms"]

    def load(self, path: Path, now: int) -> None:
        """저장분을 읽는다. 마지막 저장 뒤 ~ 다시 연결될 때까지는 reconnect 가 빈 구간으로 적는다."""
        if not path.exists():
            return
        con = sqlite3.connect(path)
        try:
            row = con.execute("SELECT v FROM tf_meta WHERE k = 'state'").fetchone()
            if not row:
                return
            st = json.loads(row[0])
            lim = now - self.keep_ms
            if st.get("saved_ms", 0) <= lim:                # 너무 오래된 저장분은 버리고 새로 모은다
                return
            for s, m, buy, sell in con.execute("SELECT symbol, ts, buy, sell FROM tf_min WHERE ts >= ?", (lim,)):
                self.b.setdefault(s, {})[int(m)] = [float(buy), float(sell)]
            self.saved_ms = self.last_ms = int(st["saved_ms"])
            self.first = {s: max(int(t), lim) for s, t in (st.get("first") or {}).items()}
            self.gaps = {s: [[int(a), int(b)] for a, b in g if b > lim] for s, g in (st.get("gaps") or {}).items()}
        except sqlite3.Error:
            self.b, self.first, self.gaps, self.saved_ms, self.last_ms = {}, {}, {}, 0, 0      # 읽지 못하면 새로 모은다
        finally:
            con.close()
