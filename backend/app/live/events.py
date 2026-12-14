"""신호 로그(SQLite)와 재알림 쿨다운, WS/REST 확정봉 대조 기록."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from app.common.actor import PRIVATE_RULES, private, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,          -- 신호 발생 시각 (UTC ms)
  symbol TEXT NOT NULL,
  rule TEXT NOT NULL,
  ratio REAL NOT NULL,          -- 관측값 ÷ 기준값
  message TEXT NOT NULL,
  price REAL,
  rules_now TEXT NOT NULL,      -- 같은 시각 넘은 규칙 목록(JSON)
  data_ts INTEGER NOT NULL      -- 근거 데이터의 거래소 시각 (UTC ms)
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_sym ON events(symbol, ts);
CREATE TABLE IF NOT EXISTS ws_rest_check (
  open_time INTEGER NOT NULL,   -- 1시간봉 시작 (UTC ms)
  symbol TEXT NOT NULL,
  match INTEGER NOT NULL,       -- 1 일치, 0 불일치, -1 REST에 없음
  detail TEXT,
  checked_at INTEGER NOT NULL,
  PRIMARY KEY (open_time, symbol)
);
"""


class EventLog:
    def __init__(self, path: Path, cooldown_ms: int):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False)
        self._con.executescript(SCHEMA)
        if "uid" not in {r[1] for r in self._con.execute("PRAGMA table_info(events)")}:
            # uid: 회원 한 사람의 신호(추적·AI조언·조건)면 그 회원 번호, 모두가 보는 레이더 신호면 NULL. 회원제 이전 것은 대표 관리자(0)
            self._con.execute("ALTER TABLE events ADD COLUMN uid INTEGER")
            self._con.execute("UPDATE events SET uid = 0 WHERE " + " OR ".join(f"rule LIKE '{p}%'" for p in PRIVATE_RULES))
            self._con.commit()
        self._lock = threading.Lock()
        self.cooldown_ms = cooldown_ms
        self._last: dict[tuple[str, str, int], int] = {}

    @staticmethod
    def _k(symbol: str, rule: str) -> tuple[str, str, int]:
        return symbol, rule, uid() if private(rule) else 0

    def load_cooldowns(self, now: int) -> None:
        with self._lock:
            for sym, rule, ts, u in self._con.execute(
                    "SELECT symbol, rule, MAX(ts), COALESCE(uid, 0) FROM events WHERE ts >= ? GROUP BY 1, 2, 4", (now - self.cooldown_ms,)):
                self._last[(sym, rule, u)] = ts

    def should_fire(self, symbol: str, rule: str, now: int) -> bool:
        """rule 자리에 "규칙:세부" 같은 키를 주면 세부 항목마다 따로 재알림 간격을 센다(mark 로 기록)."""
        last = self._last.get(self._k(symbol, rule))
        return last is None or now - last >= self.cooldown_ms

    def mark(self, symbol: str, key: str, ts: int) -> None:
        self._last[self._k(symbol, key)] = ts

    def record(self, ts: int, symbol: str, rule: str, ratio: float, message: str, price: float | None,
               rules_now: list[str], data_ts: int) -> dict:
        owner = uid() if private(rule) else None
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO events(ts, symbol, rule, ratio, message, price, rules_now, data_ts, uid) VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, symbol, rule, ratio, message, price, json.dumps(rules_now), data_ts, owner))
            self._con.commit()
            self._last[self._k(symbol, rule)] = ts
            eid = cur.lastrowid
        return {"id": eid, "ts": ts, "symbol": symbol, "rule": rule, "ratio": ratio, "message": message,
                "price": price, "rules_now": rules_now, "data_ts": data_ts, "uid": owner}

    def recent(self, limit: int = 200, symbol: str | None = None) -> list[dict]:
        """모두가 보는 신호 + 지금 회원의 신호."""
        q = "SELECT id, ts, symbol, rule, ratio, message, price, rules_now, data_ts, uid FROM events WHERE (uid IS NULL OR uid = ?)"
        args: tuple = (uid(),)
        if symbol:
            q += " AND symbol = ?"
            args += (symbol,)
        q += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._con.execute(q, args + (limit,)).fetchall()
        return [{"id": r[0], "ts": r[1], "symbol": r[2], "rule": r[3], "ratio": r[4], "message": r[5],
                 "price": r[6], "rules_now": json.loads(r[7]), "data_ts": r[8], "uid": r[9]} for r in rows]

    def record_checks(self, rows: list[tuple[int, str, int, str, int]]) -> None:
        if not rows:
            return
        with self._lock:
            self._con.executemany("INSERT OR REPLACE INTO ws_rest_check VALUES (?,?,?,?,?)", rows)
            self._con.commit()

    def check_summary(self) -> dict:
        with self._lock:
            r = self._con.execute(
                "SELECT COUNT(*), SUM(match = 1), SUM(match = 0), SUM(match = -1) FROM ws_rest_check").fetchone()
            bad = self._con.execute(
                "SELECT symbol, open_time, detail FROM ws_rest_check WHERE match = 0 ORDER BY open_time DESC LIMIT 10"
            ).fetchall()
        return {"checked": r[0] or 0, "match": r[1] or 0, "mismatch": r[2] or 0, "rest_missing": r[3] or 0,
                "recent_mismatch": [{"symbol": s, "open_time": t, "detail": d} for s, t, d in bad]}

    def close(self) -> None:
        self._con.close()
