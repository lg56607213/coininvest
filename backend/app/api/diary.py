"""복기노트 (2026-12-26 지시, docs/DEV_PLAN_v1.md §9.41): 투자원칙 쓰기 · 매매 때의 느낌 적기 · 끝난 뒤 복기 · 모아 보기.

- 전부 본인에게만 보인다. 커뮤니티와 달리 고치고 지울 수 있다. 관리자 화면에도 싣지 않는다.
- 손으로 적는 기록이다. 거래소 연결이나 주문은 없다. 가격을 비우면 등락도 비워 두고 0으로 세지 않는다.
- 원칙은 매매마다 지켰는지·어겼는지 표시한다. 내린 원칙도 지난 매매의 표시와 함께 남는다.
- 모아 보기의 숫자는 본인이 적은 매매에서 센 실측이고 항상 건수를 같이 준다(예측이 아니다).
- 저장은 events.sqlite. 시각은 밀리초(epoch). 기준값은 configs live.server.diary.
"""
from __future__ import annotations

import math
import re
import sqlite3
import threading
from pathlib import Path

from app.api.community import SIDES, _now, change_pct
from app.common.config import DiaryCfg

DAY_MS = 86_400_000
MOODS = {"calm": "담담함", "sure": "확신", "rush": "조급함", "fear": "불안함", "excited": "들뜸", "revenge": "만회하고 싶음", "regret": "후회"}
STAGES = ("in", "hold", "out")
_SYMBOL = re.compile(r"^[0-9A-Z가-힣]{1,30}$")


class DiaryError(Exception):
    """화면에 그대로 보여 줄 한국어 메시지."""


def summary(rows: list[dict]) -> dict:
    """끝난 매매 묶음의 건수·이익 건수·평균 등락. 가격을 적지 않은 매매는 건수(n)에만 들고 등락에서는 빠진다."""
    ps = [r["pct"] for r in rows if r["pct"] is not None]
    return {"n": len(rows), "priced": len(ps), "win": sum(p > 0 for p in ps), "avg_pct": sum(ps) / len(ps) if ps else None}


class Diary:
    def __init__(self, db_path: Path, cfg: DiaryCfg, clock=_now):
        self.c, self._clock, self._lock = cfg, clock, threading.RLock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS diary_rules (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, text TEXT NOT NULL, created_ms INTEGER NOT NULL, ended_ms INTEGER);
            CREATE INDEX IF NOT EXISTS diary_rules_uid ON diary_rules(uid);
            CREATE TABLE IF NOT EXISTS diary_entries (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
              entry REAL, entry_ms INTEGER NOT NULL, exit REAL, exit_ms INTEGER, why TEXT NOT NULL DEFAULT '',
              good TEXT NOT NULL DEFAULT '', bad TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', reviewed_ms INTEGER, created_ms INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS diary_entries_uid ON diary_entries(uid, exit_ms);
            CREATE TABLE IF NOT EXISTS diary_feels (
              id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL, stage TEXT NOT NULL, mood TEXT NOT NULL DEFAULT '',
              text TEXT NOT NULL DEFAULT '', ms INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS diary_feels_entry ON diary_feels(entry_id);
            CREATE TABLE IF NOT EXISTS diary_checks (
              entry_id INTEGER NOT NULL, rule_id INTEGER NOT NULL, kept INTEGER NOT NULL, PRIMARY KEY (entry_id, rule_id));
        """)
        self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    # ---- 입력 확인 --------------------------------------------------------------------
    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _text(self, t: str | None, limit: int | None = None) -> str:
        t, limit = (t or "").strip(), limit or self.c.text_chars
        if len(t) > limit:
            raise DiaryError(f"글은 {limit}자까지 쓸 수 있습니다")
        return t

    @staticmethod
    def _mood(m: str | None) -> str:
        if m and m not in MOODS:
            raise DiaryError("기분을 목록에서 골라 주세요")
        return m or ""

    @staticmethod
    def _price(p: float | None) -> float | None:
        if p is None:
            return None
        if not math.isfinite(p) or p <= 0:
            raise DiaryError("가격은 0보다 큰 숫자로 적어 주세요")
        return float(p)

    def _time(self, ms: int | None) -> int:
        now = self._clock()
        if ms is None:
            return now
        if ms <= 0 or ms > now + 60_000:
            raise DiaryError("앞으로의 시각은 적을 수 없습니다")
        return ms

    def _entry(self, uid: int, eid: int) -> dict:
        r = self._rows("SELECT * FROM diary_entries WHERE id = ? AND uid = ?", (eid, uid))
        if not r:
            raise DiaryError("없는 기록입니다")
        return r[0]

    # ---- 투자원칙 ---------------------------------------------------------------------
    def rules(self, uid: int, ended: bool = False) -> list[dict]:
        return self._rows(f"SELECT id, text, created_ms, ended_ms FROM diary_rules WHERE uid = ?{'' if ended else ' AND ended_ms IS NULL'} ORDER BY id", (uid,))

    def add_rule(self, uid: int, text: str) -> int:
        text = self._text(text, self.c.rule_chars)
        if not text:
            raise DiaryError("원칙을 적어 주세요")
        with self._lock:
            now = self.rules(uid)
            if any(r["text"] == text for r in now):
                raise DiaryError("이미 있는 원칙입니다")
            if len(now) >= self.c.max_rules:
                raise DiaryError(f"원칙은 {self.c.max_rules}개까지입니다. 지키지 않는 것은 내리고 다시 적어 주세요")
            cur = self.db.execute("INSERT INTO diary_rules (uid, text, created_ms) VALUES (?,?,?)", (uid, text, self._clock()))
            self.db.commit()
        return cur.lastrowid

    def drop_rule(self, uid: int, rid: int) -> None:
        """원칙 내리기. 매매에 표시한 적이 있으면 지난 표시가 뜻을 잃지 않게 글은 남긴다."""
        with self._lock:
            if not any(r["id"] == rid for r in self.rules(uid)):
                raise DiaryError("없는 원칙입니다")
            if self.db.execute("SELECT 1 FROM diary_checks WHERE rule_id = ? LIMIT 1", (rid,)).fetchone():
                self.db.execute("UPDATE diary_rules SET ended_ms = ? WHERE id = ?", (self._clock(), rid))
            else:
                self.db.execute("DELETE FROM diary_rules WHERE id = ?", (rid,))
            self.db.commit()

    # ---- 매매와 느낌 -------------------------------------------------------------------
    def _add_feel(self, eid: int, stage: str, mood: str, text: str, ms: int) -> None:
        if mood or text:
            self.db.execute("INSERT INTO diary_feels (entry_id, stage, mood, text, ms) VALUES (?,?,?,?,?)", (eid, stage, mood, text, ms))

    def start(self, uid: int, symbol: str, side: str, entry: float | None = None, entry_ms: int | None = None, why: str = "",
              mood: str = "", feel: str = "") -> int:
        symbol = (symbol or "").strip().upper()
        if not _SYMBOL.match(symbol):
            raise DiaryError("종목 이름을 적어 주세요")
        if side not in SIDES:
            raise DiaryError("롱과 숏 가운데 골라 주세요")
        entry, ms, why, mood, feel = self._price(entry), self._time(entry_ms), self._text(why), self._mood(mood), self._text(feel)
        now = self._clock()
        with self._lock:
            if self.db.execute("SELECT COUNT(*) FROM diary_entries WHERE uid = ? AND created_ms > ?", (uid, now - DAY_MS)).fetchone()[0] >= self.c.entries_per_day:
                raise DiaryError(f"하루에 {self.c.entries_per_day}건까지 적을 수 있습니다")
            cur = self.db.execute("INSERT INTO diary_entries (uid, symbol, side, entry, entry_ms, why, created_ms) VALUES (?,?,?,?,?,?,?)",
                                  (uid, symbol, side, entry, ms, why, now))
            self._add_feel(cur.lastrowid, "in", mood, feel, ms)
            self.db.commit()
        return cur.lastrowid

    def feel(self, uid: int, eid: int, mood: str, text: str) -> None:
        """들고 있는 동안의 느낌 덧붙이기."""
        mood, text = self._mood(mood), self._text(text)
        if not mood and not text:
            raise DiaryError("기분을 고르거나 느낌을 적어 주세요")
        with self._lock:
            if self._entry(uid, eid)["exit_ms"] is not None:
                raise DiaryError("끝난 매매입니다. 복기에 적어 주세요")
            if self.db.execute("SELECT COUNT(*) FROM diary_feels WHERE entry_id = ?", (eid,)).fetchone()[0] >= self.c.max_feels:
                raise DiaryError(f"매매 하나에 느낌은 {self.c.max_feels}개까지입니다")
            self._add_feel(eid, "hold", mood, text, self._clock())
            self.db.commit()

    def finish(self, uid: int, eid: int, exit: float | None = None, exit_ms: int | None = None, mood: str = "", feel: str = "") -> None:
        exit, ms, mood, feel = self._price(exit), self._time(exit_ms), self._mood(mood), self._text(feel)
        with self._lock:
            r = self._entry(uid, eid)
            if r["exit_ms"] is not None:
                raise DiaryError("이미 끝난 매매입니다")
            if ms < r["entry_ms"]:
                raise DiaryError("나온 시각이 들어간 시각보다 빠릅니다")
            self.db.execute("UPDATE diary_entries SET exit = ?, exit_ms = ? WHERE id = ?", (exit, ms, eid))
            self._add_feel(eid, "out", mood, feel, ms)
            self.db.commit()

    def reopen(self, uid: int, eid: int) -> None:
        """나온 가격이나 시각을 잘못 적었을 때: 다시 '들고 있는 매매'로 돌린다. 복기 글과 원칙 표시는 남는다."""
        with self._lock:
            if self._entry(uid, eid)["exit_ms"] is None:
                raise DiaryError("아직 끝나지 않은 매매입니다")
            self.db.execute("UPDATE diary_entries SET exit = NULL, exit_ms = NULL WHERE id = ?", (eid,))
            self.db.execute("DELETE FROM diary_feels WHERE entry_id = ? AND stage = 'out'", (eid,))
            self.db.commit()

    def review(self, uid: int, eid: int, good: str, bad: str, next: str, checks: dict[int, bool]) -> None:
        """복기. 몇 번이고 다시 쓸 수 있다. checks = {원칙 번호: 지켰는가}, 해당 없는 원칙은 넣지 않는다."""
        good, bad, next = self._text(good), self._text(bad), self._text(next)
        if not (good or bad or next or checks):
            raise DiaryError("한 가지라도 적거나 원칙을 표시해 주세요")
        with self._lock:
            if self._entry(uid, eid)["exit_ms"] is None:
                raise DiaryError("매매를 끝낸 뒤에 복기할 수 있습니다")
            if set(checks) - {r["id"] for r in self.rules(uid, ended=True)}:
                raise DiaryError("없는 원칙입니다")
            self.db.execute("UPDATE diary_entries SET good = ?, bad = ?, next = ?, reviewed_ms = ? WHERE id = ?", (good, bad, next, self._clock(), eid))
            self.db.execute("DELETE FROM diary_checks WHERE entry_id = ?", (eid,))
            self.db.executemany("INSERT INTO diary_checks (entry_id, rule_id, kept) VALUES (?,?,?)", [(eid, k, int(v)) for k, v in checks.items()])
            self.db.commit()

    def delete(self, uid: int, eid: int) -> None:
        with self._lock:
            self._entry(uid, eid)
            for t in ("diary_feels", "diary_checks"):
                self.db.execute(f"DELETE FROM {t} WHERE entry_id = ?", (eid,))
            self.db.execute("DELETE FROM diary_entries WHERE id = ?", (eid,))
            self.db.commit()

    # ---- 보기 -------------------------------------------------------------------------
    def view(self, uid: int, prices=lambda syms: {}) -> dict:
        with self._lock:                                    # 읽는 사이에 바뀌어 서로 어긋나지 않게 한 번에 읽는다
            rows = self._rows("SELECT id, symbol, side, entry, entry_ms, exit, exit_ms, why, good, bad, next, reviewed_ms FROM diary_entries "
                              "WHERE uid = ? ORDER BY COALESCE(exit_ms, entry_ms) DESC, id DESC", (uid,))
            feels = self._rows("SELECT f.entry_id, f.stage, f.mood, f.text, f.ms FROM diary_feels f JOIN diary_entries e ON e.id = f.entry_id WHERE e.uid = ? ORDER BY f.ms, f.id", (uid,))
            checks = self._rows("SELECT c.entry_id, c.rule_id, c.kept FROM diary_checks c JOIN diary_entries e ON e.id = c.entry_id WHERE e.uid = ?", (uid,))
            rules = self.rules(uid, ended=True)
        by = {r["id"]: r for r in rows}
        for r in rows:
            r |= {"feels": [], "checks": {}, "pct": change_pct(r["side"], r["entry"], r["exit"]) if r["entry"] and r["exit"] else None}
        for f in feels:
            by[f.pop("entry_id")]["feels"].append(f)
        for c in checks:
            by[c["entry_id"]]["checks"][c["rule_id"]] = bool(c["kept"])
        open_, done = [r for r in rows if r["exit_ms"] is None], [r for r in rows if r["exit_ms"] is not None]
        px = prices([r["symbol"] for r in open_])
        for r in open_:
            p = px.get(r["symbol"])
            r |= {"price": p, "pct": change_pct(r["side"], r["entry"], p) if p and r["entry"] else None}      # 시세가 없으면 비워 둔다
        for r in rules:
            r["kept"] = summary([x for x in done if x["checks"].get(r["id"]) is True])
            r["broken"] = summary([x for x in done if x["checks"].get(r["id"]) is False])
        first = {r["id"]: next((f["mood"] for f in r["feels"] if f["stage"] == "in"), "") for r in done}
        moods = [{"mood": m, **summary(got)} for m in MOODS if (got := [r for r in done if first[r["id"]] == m])]
        return {"rules": rules, "open": open_, "done": done[:self.c.list_limit], "waiting": sum(r["reviewed_ms"] is None for r in done),
                "total": summary(done), "moods": moods, "mood_names": MOODS,
                "limits": {k: getattr(self.c, k) for k in ("max_rules", "rule_chars", "text_chars", "few")}}
