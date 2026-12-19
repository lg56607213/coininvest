"""관리자 운영 도구: 회원 공지와 회원별 관리자 메모 (2026-12-20 지시: "회원 공지 띄우기", "관리자 메모(회원별 문의·처리 이력)").

- 공지: 관리자가 올리면 로그인한 회원의 이용 화면 위에 띠로 보인다. 기간(일)을 주면 그 뒤 저절로 내려가고, 관리자가 먼저 내릴 수도 있다.
  지우지 않고 내린 표시만 한다(기록은 남는다).
- 메모: 회원에게는 보이지 않는다. 문의·처리 이력을 시간순으로 쌓는다. 고치거나 지우지 않는다(이력이므로 덧붙이기만 한다).
- 저장은 events.sqlite. 시각은 밀리초(epoch).
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

DAY_MS = 86_400_000


class OpsError(Exception):
    """화면에 그대로 보여 줄 한국어 메시지."""


def _now() -> int:
    return int(time.time() * 1000)


class AdminOps:
    def __init__(self, db_path: Path, title_chars: int, body_chars: int, note_chars: int, clock=_now):
        self.title_chars, self.body_chars, self.note_chars, self._clock = title_chars, body_chars, note_chars, clock
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS notices (
              id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL,
              until_ms INTEGER, active INTEGER NOT NULL DEFAULT 1, by_uid INTEGER);
            CREATE TABLE IF NOT EXISTS admin_notes (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, ts INTEGER NOT NULL, text TEXT NOT NULL, by_uid INTEGER);
            CREATE INDEX IF NOT EXISTS admin_notes_user ON admin_notes(user_id, id);
        """)
        self.db.commit()

    # ---- 공지 ------------------------------------------------------------------------
    def add_notice(self, title: str, body: str, days: float, by: int | None) -> dict:
        title, body = (title or "").strip(), (body or "").strip()
        if not title:
            raise OpsError("공지 제목을 적어 주세요")
        if len(title) > self.title_chars or len(body) > self.body_chars:
            raise OpsError(f"제목은 {self.title_chars}자, 내용은 {self.body_chars}자까지입니다")
        if days < 0:
            raise OpsError("기간은 0(계속) 또는 0보다 큰 날수로 적어 주세요")
        now = self._clock()
        with self._lock:
            cur = self.db.execute("INSERT INTO notices (title, body, created_ms, until_ms, by_uid) VALUES (?,?,?,?,?)",
                                  (title, body, now, now + int(days * DAY_MS) if days else None, by))
            self.db.commit()
        return {"id": cur.lastrowid, "title": title, "body": body, "created_ms": now}

    def end_notice(self, nid: int) -> None:
        with self._lock:
            cur = self.db.execute("UPDATE notices SET active = 0 WHERE id = ? AND active = 1", (nid,))
            self.db.commit()
        if cur.rowcount != 1:
            raise OpsError("내릴 공지가 없습니다")

    def notices(self, live_only: bool = True, limit: int = 30) -> list[dict]:
        """live_only: 회원에게 보이는 것(내리지 않았고 기간이 남은 것)만. 아니면 관리자 표용 최근 것."""
        now = self._clock()
        with self._lock:
            rows = self.db.execute("SELECT id, title, body, created_ms, until_ms, active FROM notices ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = [dict(zip(("id", "title", "body", "created_ms", "until_ms"), r[:5])) | {"live": bool(r[5]) and (r[4] is None or r[4] > now)}
               for r in rows]
        return [{k: n[k] for k in ("id", "title", "body", "created_ms")} for n in out if n["live"]] if live_only else out

    # ---- 회원 메모 ---------------------------------------------------------------------
    def add_note(self, user_id: int, text: str, by: int | None) -> None:
        text = (text or "").strip()
        if not text:
            raise OpsError("메모 내용을 적어 주세요")
        if len(text) > self.note_chars:
            raise OpsError(f"메모는 {self.note_chars}자까지입니다")
        with self._lock:
            self.db.execute("INSERT INTO admin_notes (user_id, ts, text, by_uid) VALUES (?,?,?,?)", (user_id, self._clock(), text, by))
            self.db.commit()

    def notes(self, user_id: int, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT ts, text FROM admin_notes WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
        return [{"ts": r[0], "text": r[1]} for r in rows]

    def latest_notes(self) -> dict[int, dict]:
        """회원별 가장 최근 메모와 건수(관리자 회원 표)."""
        with self._lock:
            rows = self.db.execute("SELECT n.user_id, n.ts, n.text, c.n FROM admin_notes n JOIN (SELECT user_id, MAX(id) AS id, COUNT(*) AS n "
                                   "FROM admin_notes GROUP BY user_id) c ON c.id = n.id").fetchall()
        return {r[0]: {"ts": r[1], "text": r[2], "n": r[3]} for r in rows}

    def close(self) -> None:
        self.db.close()
