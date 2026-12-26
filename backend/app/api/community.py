"""커뮤니티 1단계 (2026-12-26 지시, docs/DEV_PLAN_v1.md §9.40): 별명 · 기법 이야기 댓글 · 기록 인증 · 신고.

- 밖에 보이는 것은 별명뿐이다. 이름·아이디·회원 번호는 화면과 API 답에 싣지 않는다.
- 댓글: 누구나 읽고 회원만 쓴다. 본인이 지우면 내용도 지운다. 관리자가 숨긴 것은 내용이 남아 되돌릴 수 있다.
- 기록 인증: 캡처 사진 대신, 들어갈 때와 나올 때 서버가 그 순간의 시세와 시각을 적는다. 고치거나 지우는 길이 없다(손실도 남는다).
  실제로 주문했는지는 증명하지 못하므로 화면에 늘 그렇게 적는다. 진행 중인 기록의 종목은 본인에게만 보인다(따라 사기 방지).
  오래 닫지 않은 기록은 기한이 지나면 그때 시세로 닫는다(손실을 열어 둔 채 숨기지 못하게).
- 신고가 기준 수만큼 쌓이면 저절로 가리고, 관리자가 보고 되돌리거나 그대로 둔다.
- 저장은 events.sqlite. 시각은 밀리초(epoch). 기준값은 configs live.server.club.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

from app.common.config import ClubCfg

DAY_MS = 86_400_000
KINDS = {"comment": "club_comments", "record": "club_records"}
SIDES = {"long": 1, "short": -1}
_LINK = re.compile(r"(https?:|www\.|t\.me|open\.kakao|[a-z0-9-]+\.(com|net|org|kr|io|me|gg|co|xyz|link|shop|site|app|ly)\b)", re.I)
_PHONE = re.compile(r"01[016789][\s.\-]*\d{3,4}[\s.\-]*\d{4}")
_NICK = re.compile(r"^[0-9A-Za-z가-힣_]+$")


class ClubError(Exception):
    """화면에 그대로 보여 줄 한국어 메시지."""


def _now() -> int:
    return int(time.time() * 1000)


def change_pct(side: str, entry: float, out: float) -> float:
    return (out - entry) / entry * 100 * SIDES[side]


class Club:
    def __init__(self, db_path: Path, cfg: ClubCfg, clock=_now):
        self.c, self._clock, self._lock = cfg, clock, threading.RLock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS club_nicks (
              uid INTEGER PRIMARY KEY, nick TEXT NOT NULL UNIQUE COLLATE NOCASE, changed_ms INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS club_comments (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, story TEXT NOT NULL, text TEXT NOT NULL,
              created_ms INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'shown');
            CREATE INDEX IF NOT EXISTS club_comments_story ON club_comments(story, id);
            CREATE TABLE IF NOT EXISTS club_records (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
              entry REAL NOT NULL, entry_ms INTEGER NOT NULL, exit REAL, exit_ms INTEGER, by_time INTEGER NOT NULL DEFAULT 0,
              why TEXT NOT NULL DEFAULT '', after TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'shown');
            CREATE INDEX IF NOT EXISTS club_records_uid ON club_records(uid, id);
            CREATE TABLE IF NOT EXISTS club_reports (
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target INTEGER NOT NULL, uid INTEGER NOT NULL,
              reason TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL, handled INTEGER NOT NULL DEFAULT 0, UNIQUE(kind, target, uid));
        """)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def _rows(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- 글 거르기 -------------------------------------------------------------------
    def _clean(self, text: str, limit: int, what: str, need: bool = True) -> str:
        text = re.sub(r"\n{3,}", "\n\n", (text or "").replace("\r", "").strip())
        if need and not text:
            raise ClubError(f"{what} 내용을 적어 주세요")
        if len(text) > limit:
            raise ClubError(f"{what}은 {limit}자까지입니다")
        if _LINK.search(text) or _PHONE.search(text):
            raise ClubError("다른 사이트 주소나 전화번호는 적을 수 없습니다")
        flat = re.sub(r"\s+", "", text).lower()
        if any(w.lower() in flat for w in self.c.blocked_words):
            raise ClubError("리딩방, 추천인, 메신저 초대처럼 다른 곳으로 부르는 말이나 욕설은 적을 수 없습니다")
        return text

    # ---- 별명 ------------------------------------------------------------------------
    def nick(self, uid: int) -> str | None:
        r = self._rows("SELECT nick FROM club_nicks WHERE uid = ?", (uid,))
        return r[0]["nick"] if r else None

    def set_nick(self, uid: int, nick: str, private: tuple[str, ...] = ()) -> str:
        """private: 그 회원의 아이디와 이름. 별명으로 쓰면 신원이 드러나므로 받지 않는다."""
        nick = (nick or "").strip()
        if not self.c.nick_min <= len(nick) <= self.c.nick_max or not _NICK.match(nick):
            raise ClubError(f"별명은 한글, 영문, 숫자로 {self.c.nick_min}~{self.c.nick_max}자입니다")
        self._clean(nick, self.c.nick_max, "별명")
        if uid != 0 and any(w in nick.lower() for w in self.c.reserved_nicks):
            raise ClubError("운영자로 보일 수 있는 별명은 쓸 수 없습니다")
        if any(p and p.replace(" ", "").lower() == nick.lower() for p in private):
            raise ClubError("이름이나 아이디 말고 다른 별명을 정해 주세요. 별명은 모두에게 보입니다")
        now = self._clock()
        with self._lock:
            old = self.db.execute("SELECT nick, changed_ms FROM club_nicks WHERE uid = ?", (uid,)).fetchone()
            if old and old["nick"] == nick:
                return nick
            if old and now - old["changed_ms"] < self.c.nick_change_days * DAY_MS:
                raise ClubError(f"별명은 {self.c.nick_change_days}일에 한 번만 바꿀 수 있습니다")
            try:
                self.db.execute("INSERT INTO club_nicks (uid, nick, changed_ms) VALUES (?,?,?) "
                                "ON CONFLICT(uid) DO UPDATE SET nick = excluded.nick, changed_ms = excluded.changed_ms", (uid, nick, now))
            except sqlite3.IntegrityError:
                self.db.rollback()
                raise ClubError("이미 쓰고 있는 별명입니다") from None
            self.db.commit()
        return nick

    def _need_nick(self, uid: int) -> None:
        if self.nick(uid) is None:
            raise ClubError("먼저 별명을 정해 주세요")

    def _today(self, table: str, uid: int, col: str) -> int:
        return self._rows(f"SELECT COUNT(*) n FROM {table} WHERE uid = ? AND {col} > ?", (uid, self._clock() - DAY_MS))[0]["n"]

    # ---- 댓글 ------------------------------------------------------------------------
    def add_comment(self, uid: int, story: str, text: str) -> int:
        text = self._clean(text, self.c.comment_chars, "댓글")
        now = self._clock()
        with self._lock:
            self._need_nick(uid)
            if self._today("club_comments", uid, "created_ms") >= self.c.comments_per_day:
                raise ClubError(f"댓글은 하루 {self.c.comments_per_day}개까지 쓸 수 있습니다")
            last = self.db.execute("SELECT text, created_ms FROM club_comments WHERE uid = ? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
            if last and now - last["created_ms"] < self.c.comment_gap_sec * 1000:
                raise ClubError("조금 뒤에 다시 적어 주세요")
            if last and last["text"] == text:
                raise ClubError("같은 댓글을 이미 적었습니다")
            cur = self.db.execute("INSERT INTO club_comments (uid, story, text, created_ms) VALUES (?,?,?,?)", (uid, story, text, now))
            self.db.commit()
        return cur.lastrowid

    def delete_comment(self, uid: int, cid: int) -> str:
        with self._lock:
            r = self.db.execute("SELECT story FROM club_comments WHERE id = ? AND uid = ? AND state != 'deleted'", (cid, uid)).fetchone()
            if r is None:
                raise ClubError("지울 댓글이 없습니다")
            self.db.execute("UPDATE club_comments SET state = 'deleted', text = '' WHERE id = ?", (cid,))
            self.db.commit()
        return r["story"]

    def comments(self, story: str | None = None, viewer: int | None = None, limit: int | None = None) -> list[dict]:
        """보이는 댓글, 새것부터. uid 는 밖으로 내보내지 않고 내 것인지(mine)와 운영자인지(staff)만 알린다."""
        where, args = ("AND c.story = ?", [story]) if story else ("", [])
        rows = self._rows("SELECT c.id, c.uid, c.story, c.text, c.created_ms, n.nick FROM club_comments c JOIN club_nicks n ON n.uid = c.uid "
                          f"WHERE c.state = 'shown' {where} ORDER BY c.id DESC LIMIT ?", (*args, limit or self.c.list_limit))
        for r in rows:
            u = r.pop("uid")
            r["mine"], r["staff"] = viewer is not None and u == viewer, u == 0
        return rows

    # ---- 기록 인증 --------------------------------------------------------------------
    def start(self, uid: int, symbol: str, side: str, why: str, price: float | None) -> int:
        if side not in SIDES:
            raise ClubError("롱과 숏 가운데 하나를 골라 주세요")
        if not price or price <= 0:
            raise ClubError("지금 시세를 받지 못해 기록할 수 없습니다. 잠시 뒤에 다시 눌러 주세요")
        why = self._clean(why, self.c.note_chars, "들어간 이유", need=False)
        with self._lock:
            self._need_nick(uid)
            if self._today("club_records", uid, "entry_ms") >= self.c.records_per_day:
                raise ClubError(f"기록은 하루 {self.c.records_per_day}건까지 시작할 수 있습니다")
            if len(self._rows("SELECT id FROM club_records WHERE uid = ? AND exit_ms IS NULL", (uid,))) >= self.c.max_open:
                raise ClubError(f"진행 중인 기록은 {self.c.max_open}건까지입니다. 먼저 하나를 끝내 주세요")
            cur = self.db.execute("INSERT INTO club_records (uid, symbol, side, entry, entry_ms, why) VALUES (?,?,?,?,?,?)",
                                  (uid, symbol, side, price, self._clock(), why))
            self.db.commit()
        return cur.lastrowid

    def open_symbol(self, uid: int, rid: int) -> str:
        r = self._rows("SELECT symbol FROM club_records WHERE id = ? AND uid = ? AND exit_ms IS NULL", (rid, uid))
        if not r:
            raise ClubError("진행 중인 기록이 아닙니다")
        return r[0]["symbol"]

    def finish(self, uid: int, rid: int, after: str, price: float | None) -> None:
        after = self._clean(after, self.c.note_chars, "돌아보는 말", need=False)
        if not price or price <= 0:
            raise ClubError("지금 시세를 받지 못해 끝낼 수 없습니다. 잠시 뒤에 다시 눌러 주세요")
        with self._lock:
            cur = self.db.execute("UPDATE club_records SET exit = ?, exit_ms = ?, after = ? WHERE id = ? AND uid = ? AND exit_ms IS NULL",
                                  (price, self._clock(), after, rid, uid))
            self.db.commit()
        if cur.rowcount != 1:
            raise ClubError("진행 중인 기록이 아닙니다")

    def sweep(self, prices) -> int:
        """기한이 지난 진행 중 기록을 지금 시세로 닫는다. prices(종목들) → {종목: 가격}. 시세가 없으면 다음 번에 다시 본다."""
        now, n = self._clock(), 0
        late = self._rows("SELECT id, symbol FROM club_records WHERE exit_ms IS NULL AND entry_ms < ?", (now - self.c.record_max_days * DAY_MS,))
        px = prices([r["symbol"] for r in late]) if late else {}
        with self._lock:
            for r in late:
                if px.get(r["symbol"]):
                    n += self.db.execute("UPDATE club_records SET exit = ?, exit_ms = ?, by_time = 1 WHERE id = ? AND exit_ms IS NULL",
                                         (px[r["symbol"]], now, r["id"])).rowcount
            self.db.commit()
        return n

    def tally(self, uid: int) -> dict:
        """끝난 기록 전부(가려진 것 포함)와 진행 중인 건수. 이긴 것만 골라 보이지 못하게 기록마다 같이 적는다."""
        rows = self._rows("SELECT side, entry, exit, exit_ms FROM club_records WHERE uid = ?", (uid,))
        ch = [change_pct(r["side"], r["entry"], r["exit"]) for r in rows if r["exit_ms"]]
        return {"done": len(ch), "win": sum(x > 0 for x in ch), "open": len(rows) - len(ch), "avg_pct": sum(ch) / len(ch) if ch else None}

    def records(self, viewer: int | None = None, limit: int | None = None) -> list[dict]:
        """끝난 기록, 새것부터."""
        rows = self._rows("SELECT r.id, r.uid, r.symbol, r.side, r.entry, r.entry_ms, r.exit, r.exit_ms, r.by_time, r.why, r.after, n.nick "
                          "FROM club_records r JOIN club_nicks n ON n.uid = r.uid WHERE r.state = 'shown' AND r.exit_ms IS NOT NULL "
                          "ORDER BY r.exit_ms DESC, r.id DESC LIMIT ?", (limit or self.c.list_limit,))
        t = {u: self.tally(u) for u in {r["uid"] for r in rows}}
        for r in rows:
            u = r.pop("uid")
            r["mine"], r["staff"], r["tally"] = viewer is not None and u == viewer, u == 0, t[u]
            r["pct"], r["by_time"] = change_pct(r["side"], r["entry"], r["exit"]), bool(r["by_time"])
        return rows

    def finished(self) -> int:
        return self._rows("SELECT COUNT(*) n FROM club_records WHERE state = 'shown' AND exit_ms IS NOT NULL")[0]["n"]

    def mine(self, uid: int, prices) -> dict:
        rows = self._rows("SELECT id, symbol, side, entry, entry_ms, why FROM club_records WHERE uid = ? AND exit_ms IS NULL ORDER BY id DESC", (uid,))
        px = prices([r["symbol"] for r in rows])
        for r in rows:
            p = px.get(r["symbol"])
            r |= {"price": p, "pct": change_pct(r["side"], r["entry"], p) if p else None}      # 시세가 없으면 비워 둔다
        return {"nick": self.nick(uid), "open": rows, "tally": self.tally(uid)}

    # ---- 신고와 관리 ------------------------------------------------------------------
    def report(self, uid: int, kind: str, target: int, reason: str) -> bool:
        """신고를 받는다. 처리하지 않은 신고가 기준 수에 이르러 가려졌으면 True."""
        if kind not in KINDS:
            raise ClubError("신고할 글을 찾을 수 없습니다")
        reason = (reason or "").strip()[:self.c.report_chars]
        extra = " AND exit_ms IS NOT NULL" if kind == "record" else ""
        with self._lock:
            r = self.db.execute(f"SELECT uid FROM {KINDS[kind]} WHERE id = ? AND state = 'shown'{extra}", (target,)).fetchone()
            if r is None:
                raise ClubError("신고할 글을 찾을 수 없습니다")
            if r["uid"] == uid:
                raise ClubError("내 글은 신고할 수 없습니다")
            if self._today("club_reports", uid, "created_ms") >= self.c.reports_per_day:
                raise ClubError("오늘은 더 신고할 수 없습니다. 급하면 아래 연락처로 알려 주세요")
            try:
                self.db.execute("INSERT INTO club_reports (kind, target, uid, reason, created_ms) VALUES (?,?,?,?,?)", (kind, target, uid, reason, self._clock()))
            except sqlite3.IntegrityError:
                self.db.rollback()
                raise ClubError("이미 신고한 글입니다") from None
            n = self.db.execute("SELECT COUNT(*) FROM club_reports WHERE kind = ? AND target = ? AND handled = 0", (kind, target)).fetchone()[0]
            hide = n >= self.c.report_hide
            if hide:
                self.db.execute(f"UPDATE {KINDS[kind]} SET state = 'hidden' WHERE id = ?", (target,))
            self.db.commit()
        return hide

    def set_state(self, kind: str, target: int, shown: bool) -> None:
        """관리자: 가리기 · 다시 보이기. 어느 쪽이든 쌓인 신고는 처리한 것으로 한다. 본인이 지운 댓글은 되살리지 않는다."""
        if kind not in KINDS:
            raise ClubError("없는 글입니다")
        with self._lock:
            cur = self.db.execute(f"UPDATE {KINDS[kind]} SET state = ? WHERE id = ? AND state != 'deleted'", ("shown" if shown else "hidden", target))
            self.db.execute("UPDATE club_reports SET handled = 1 WHERE kind = ? AND target = ?", (kind, target))
            self.db.commit()
        if cur.rowcount != 1:
            raise ClubError("없는 글입니다")

    def admin_list(self, limit: int = 200) -> list[dict]:
        """관리자 표: 댓글과 기록을 섞어, 처리하지 않은 신고가 있는 것부터 새것 순."""
        rep: dict[tuple, list[dict]] = {}
        for r in self._rows("SELECT kind, target, reason FROM club_reports WHERE handled = 0"):
            rep.setdefault((r["kind"], r["target"]), []).append(r)
        out = [r | {"kind": "comment"} for r in self._rows(
            "SELECT c.id, c.uid, n.nick, c.story, c.text, c.created_ms ms, c.state FROM club_comments c JOIN club_nicks n ON n.uid = c.uid "
            "WHERE c.state != 'deleted' ORDER BY c.id DESC LIMIT ?", (limit,))]
        for r in self._rows("SELECT r.*, n.nick FROM club_records r JOIN club_nicks n ON n.uid = r.uid WHERE r.exit_ms IS NOT NULL ORDER BY r.exit_ms DESC LIMIT ?", (limit,)):
            out.append({"kind": "record", "id": r["id"], "uid": r["uid"], "nick": r["nick"], "state": r["state"], "ms": r["exit_ms"], "symbol": r["symbol"],
                        "side": r["side"], "pct": change_pct(r["side"], r["entry"], r["exit"]), "text": " / ".join(x for x in (r["why"], r["after"]) if x)})
        for r in out:
            got = rep.get((r["kind"], r["id"]), [])
            r["reports"], r["reasons"] = len(got), [x["reason"] for x in got if x["reason"]]
        return sorted(out, key=lambda r: (-r["reports"], -r["ms"]))
