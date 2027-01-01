"""회원 계정: 가입하면 바로 로그인(2026-12-17 지시로 관리자 승인 없음). 구글·카카오 간편 로그인. 아이디 찾기, 비밀번호 재설정 요청(관리자 승인 뒤 적용).

- 비밀번호 원문은 저장하지 않는다(pbkdf2 해시만). 휴대폰 번호도 원문을 두지 않고, 대조용 HMAC 과 끝 4자리만 둔다.
- 회원은 지우지 않는다. 정지는 상태만 바꾼다(되돌릴 수 있음).
- 간편 로그인 회원은 제공자가 준 고유 번호(표 `oauth_ids`)로만 알아본다. 비밀번호가 없어 아이디·비밀번호로는 로그인되지 않는다.
- 메일·문자 발송이 없으므로 본인 확인은 "가입 때 적은 이름 + 휴대폰 번호"와 관리자 승인으로 한다.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from app.api.auth import hash_password, verify_password
from app.common.config import AuthCfg

STATUS = {"pending": "승인 대기", "active": "사용 중", "rejected": "거절", "suspended": "정지"}
# 관리자가 할 수 있는 일 → (바꿀 수 있는 현재 상태, 새 상태)
ACTIONS = {"approve": (("pending", "rejected"), "active"), "reject": (("pending",), "rejected"),
           "suspend": (("active",), "suspended"), "restore": (("suspended",), "active")}
HOUR_MS = 3_600_000
COLS = ("id", "username", "name", "phone_tail", "role", "status", "created_ms", "decided_ms", "last_login_ms", "sver", "last_seen_ms", "source", "campaign")
LOGIN_KINDS = {"login": "아이디 로그인", "signup": "가입", "google": "구글 로그인", "kakao": "카카오 로그인"}


class AccountError(ValueError):
    """화면에 그대로 보여 줄 수 있는 한국어 안내."""


def _now() -> int:
    return int(time.time() * 1000)


class Accounts:
    BAD = "아이디 또는 비밀번호가 맞지 않습니다"

    def __init__(self, cfg: AuthCfg, db_path: Path, secret: bytes, clock=_now):
        self.c, self._secret, self._clock = cfg, secret, clock
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL, pw_hash TEXT NOT NULL,
              phone_mac TEXT, phone_tail TEXT, role TEXT NOT NULL DEFAULT 'user', status TEXT NOT NULL DEFAULT 'pending',
              created_ms INTEGER NOT NULL, decided_ms INTEGER, last_login_ms INTEGER, sver INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS pw_resets (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, pw_hash TEXT NOT NULL, created_ms INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending', decided_ms INTEGER);
            CREATE TABLE IF NOT EXISTS oauth_ids (
              provider TEXT NOT NULL, sub TEXT NOT NULL, user_id INTEGER NOT NULL, created_ms INTEGER NOT NULL,
              PRIMARY KEY (provider, sub));
            CREATE TABLE IF NOT EXISTS login_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL);
        """)
        if "last_seen_ms" not in {r[1] for r in self.db.execute("PRAGMA table_info(users)")}:
            self.db.execute("ALTER TABLE users ADD COLUMN last_seen_ms INTEGER")      # 마지막으로 화면을 쓴 시각(로그인 유지 중에도 갱신)
        for col in ("source", "campaign"):                  # 가입 경로(app.api.source). 기록을 시작하기 전 회원은 비어 있다
            if col not in {r[1] for r in self.db.execute("PRAGMA table_info(users)")}:
                self.db.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
        self._seen: dict[int, int] = {}                    # 회원 → 마지막 접속을 적은 시각(자주 쓰지 않게)
        # 승인제를 없앴다(2026-12-17): 승인을 기다리던 신청은 바로 쓸 수 있게 한다. 거절·정지는 그대로 둔다
        self.db.execute("UPDATE users SET status = 'active', decided_ms = ? WHERE status = 'pending'", (clock(),))
        self.db.commit()
        self._cache: dict[int, dict] = {}

    # ---- 입력 검사 -------------------------------------------------------------------
    def _username(self, v: str) -> str:
        v = (v or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{%d,%d}" % (self.c.username_min_len, self.c.username_max_len), v):
            raise AccountError(f"아이디는 영문 소문자·숫자·밑줄 {self.c.username_min_len}~{self.c.username_max_len}자입니다")
        return v

    def _password(self, v: str) -> str:
        if not (self.c.password_min_len <= len(v or "") <= self.c.password_max_len):
            raise AccountError(f"비밀번호는 {self.c.password_min_len}자 이상이어야 합니다")
        return v

    def _name(self, v: str) -> str:
        v = " ".join((v or "").split())
        if not (1 <= len(v) <= self.c.name_max_len):
            raise AccountError(f"이름은 1~{self.c.name_max_len}자입니다")
        return v

    @staticmethod
    def _phone(v: str) -> str:
        d = re.sub(r"[\s\-.]", "", v or "")
        if not re.fullmatch(r"\d{9,11}", d):
            raise AccountError("휴대폰 번호는 숫자 9~11자리입니다")
        return d

    def _mac(self, phone: str) -> str:
        return hmac.new(self._secret, b"phone:" + phone.encode(), hashlib.sha256).hexdigest()

    def _hash(self, pw: str) -> str:
        return hash_password(pw, iterations=self.c.password_iterations)

    # ---- 읽기 ------------------------------------------------------------------------
    def _row(self, where: str, args: tuple) -> dict | None:
        with self._lock:
            r = self.db.execute(f"SELECT {', '.join(COLS)} FROM users WHERE {where}", args).fetchone()
        return dict(zip(COLS, r)) if r else None

    def get(self, uid: int) -> dict | None:
        """로그인 확인용(요청마다 불린다). 상태가 바뀌면 캐시를 비운다."""
        u = self._cache.get(uid)
        if u is None:
            u = self._row("id = ?", (uid,))
            if u:
                u["uid"] = 0 if u["id"] == self.primary_admin_id() else u["id"]      # 기록의 주인 번호(대표 관리자 = 0)
                self._cache[uid] = u
        return u

    def primary_admin_id(self) -> int | None:
        with self._lock:
            r = self.db.execute("SELECT MIN(id) FROM users WHERE role = 'admin'").fetchone()
        return r[0] if r else None

    def uids(self) -> list[int]:
        """감시를 돌릴 회원들의 기록 번호(사용 중인 회원만)."""
        primary = self.primary_admin_id()
        with self._lock:
            ids = [r[0] for r in self.db.execute("SELECT id FROM users WHERE status = 'active' ORDER BY id")]
        return [0] + [i for i in ids if i != primary]

    def list(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute(f"SELECT {', '.join(COLS)} FROM users ORDER BY id").fetchall()
            via = dict(self.db.execute("SELECT user_id, provider FROM oauth_ids").fetchall())
        return [dict(zip(COLS, r)) | {"status_name": STATUS.get(r[5], r[5]), "via": via.get(r[0])} for r in rows]

    def resets(self, pending_only: bool = True) -> list[dict]:
        q = ("SELECT r.id, r.user_id, u.username, u.name, r.created_ms, r.status, r.decided_ms FROM pw_resets r "
             "JOIN users u ON u.id = r.user_id" + (" WHERE r.status = 'pending'" if pending_only else "") + " ORDER BY r.id DESC")
        with self._lock:
            rows = self.db.execute(q).fetchall()
        return [dict(zip(("id", "user_id", "username", "name", "created_ms", "status", "decided_ms"), r)) for r in rows]

    # ---- 쓰기 ------------------------------------------------------------------------
    def _exec(self, sql: str, args: tuple) -> sqlite3.Cursor:
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
        self._cache.clear()
        return cur

    def bootstrap_admin(self, username: str, pw_hash: str) -> dict:
        """관리자가 한 명도 없을 때만: 기존 사이트 비밀번호(해시)를 그대로 쓰는 관리자 계정을 만든다."""
        if self.primary_admin_id() is None:
            now = self._clock()
            self._exec("INSERT INTO users (username, name, pw_hash, role, status, created_ms, decided_ms) VALUES (?,?,?,?,?,?,?)",
                       (self._username(username), "관리자", pw_hash, "admin", "active", now, now))
        return self.get(self.primary_admin_id())

    TAKEN = "이미 가입된 휴대폰 번호입니다. 로그인하거나 아이디 찾기를 이용해 주세요"

    def phone_taken(self, phone: str) -> bool:
        with self._lock:
            return self.db.execute("SELECT 1 FROM users WHERE phone_mac = ? LIMIT 1", (self._mac(self._phone(phone)),)).fetchone() is not None

    def signup(self, username: str, password: str, name: str, phone: str, unique_phone: bool = False,
               source: tuple[str, str] | None = None) -> dict:
        """unique_phone = 휴대폰 인증이 켜져 있을 때: 이미 가입된 번호면 받지 않는다."""
        username, name, phone = self._username(username), self._name(name), self._phone(phone)
        pw_hash = self._hash(self._password(password))
        if unique_phone and self.phone_taken(phone):
            raise AccountError(self.TAKEN)
        self._room()
        now = self._clock()
        try:
            cur = self._exec("INSERT INTO users (username, name, pw_hash, phone_mac, phone_tail, status, created_ms, decided_ms, source, campaign) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?)", (username, name, pw_hash, self._mac(phone), phone[-4:], "active", now, now, *(source or (None, None))))
        except sqlite3.IntegrityError:
            raise AccountError("이미 쓰고 있는 아이디입니다") from None
        self._logged(cur.lastrowid, "signup")
        return self.get(cur.lastrowid)

    def _room(self) -> None:
        """승인 없이 바로 가입되므로, 짧은 시간에 가입이 몰리면 잠시 받지 않는다."""
        with self._lock:
            n = self.db.execute("SELECT COUNT(*) FROM users WHERE created_ms > ?", (self._clock() - HOUR_MS,)).fetchone()[0]
        if n >= self.c.max_signups_per_hour:
            raise AccountError("지금 가입이 몰려 잠시 받지 않습니다. 조금 뒤에 다시 시도해 주세요")

    def social_known(self, provider: str, sub: str) -> bool:
        """이 구글·카카오 계정으로 이미 가입한 회원이 있는가."""
        with self._lock:
            return self.db.execute("SELECT 1 FROM oauth_ids WHERE provider = ? AND sub = ?", (provider, str(sub or ""))).fetchone() is not None

    def social_login(self, provider: str, sub: str, name: str = "", phone: str | None = None, unique_phone: bool = False,
                     source: tuple[str, str] | None = None) -> tuple[dict | None, str]:
        """(회원, 안내). 구글·카카오가 확인해 준 고유 번호(sub)로 회원을 찾고, 처음이면 바로 가입시킨다.
        phone = 처음 가입할 때 문자 인증을 마친 번호(휴대폰 인증이 켜져 있을 때만 넘어온다)."""
        sub = str(sub or "")
        if not sub:
            return None, "간편 로그인 정보를 받지 못했습니다"
        with self._lock:
            r = self.db.execute("SELECT user_id FROM oauth_ids WHERE provider = ? AND sub = ?", (provider, sub)).fetchone()
        if r:
            u = self.get(r[0])
            if not u or u["status"] != "active":
                return None, "사용이 정지된 계정입니다" if u and u["status"] == "suspended" else "쓸 수 없는 계정입니다"
            self._logged(u["id"], provider)
            return self.get(u["id"]), ""
        try:
            phone = self._phone(phone) if phone else None
            if phone and unique_phone and self.phone_taken(phone):
                raise AccountError(self.TAKEN)
            self._room()
        except AccountError as e:
            return None, str(e)
        now = self._clock()
        name = " ".join((name or "").split())[: self.c.name_max_len] or "회원"
        mac, tail = (self._mac(phone), phone[-4:]) if phone else (None, None)
        with self._lock:                                   # 회원과 연결 기록을 한 번에 만든다(같은 사람이 동시에 두 번 들어와도 하나만)
            try:
                for _ in range(5):
                    username = f"{provider[:5]}_{secrets.token_hex(4)}"
                    if not self.db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                        break
                cur = self.db.execute("INSERT INTO users (username, name, pw_hash, phone_mac, phone_tail, status, created_ms, decided_ms, source, campaign) "
                                      "VALUES (?,?,?,?,?,?,?,?,?,?)", (username, name, "", mac, tail, "active", now, now, *(source or (None, None))))
                self.db.execute("INSERT INTO oauth_ids (provider, sub, user_id, created_ms) VALUES (?,?,?,?)",
                                (provider, sub, cur.lastrowid, now))
                self.db.execute("UPDATE users SET last_login_ms = ?, last_seen_ms = ? WHERE id = ?", (now, now, cur.lastrowid))
                self.db.execute("INSERT INTO login_log (user_id, ts, kind) VALUES (?,?,?)", (cur.lastrowid, now, "signup"))
                self.db.execute("INSERT INTO login_log (user_id, ts, kind) VALUES (?,?,?)", (cur.lastrowid, now, provider))
                self.db.commit()
            except sqlite3.IntegrityError:
                self.db.rollback()
                return None, "잠시 후 다시 시도해 주세요"
        self._cache.clear()
        return self.get(cur.lastrowid), ""

    def login(self, username: str, password: str) -> tuple[dict | None, str]:
        """(회원, 안내). 틀린 아이디와 틀린 비밀번호는 같은 안내를 준다. 비밀번호가 맞을 때만 정지 여부를 알려 준다."""
        bad = self.BAD
        uname = (username or "").strip().lower()
        with self._lock:
            r = self.db.execute("SELECT id, pw_hash FROM users WHERE username = ?", (uname,)).fetchone()
        if not r or not verify_password(password or "", r[1]):
            if not r:                                      # 없는 아이디도 같은 시간이 걸리게 한다
                verify_password(password or "", self._dummy())
            return None, bad
        u = self.get(r[0])
        if u["status"] != "active":
            return None, {"pending": "관리자 승인을 기다리는 중입니다", "rejected": "가입이 승인되지 않았습니다",
                          "suspended": "사용이 정지된 계정입니다"}.get(u["status"], bad)
        self._logged(u["id"], "login")
        return self.get(u["id"]), ""

    def _logged(self, uid: int, kind: str) -> None:
        """로그인 시각과 기록을 남긴다(관리자 화면 '접속')."""
        now = self._clock()
        with self._lock:
            self.db.execute("UPDATE users SET last_login_ms = ?, last_seen_ms = ? WHERE id = ?", (now, now, uid))
            self.db.execute("INSERT INTO login_log (user_id, ts, kind) VALUES (?,?,?)", (uid, now, kind))
            self.db.commit()
        self._seen[uid] = now
        self._cache.clear()

    def touch(self, uid: int) -> None:
        """로그인을 유지한 채 화면을 쓰는 회원의 마지막 접속 시각. seen_write_min 분에 한 번만 적는다."""
        now = self._clock()
        if now - self._seen.get(uid, 0) < self.c.seen_write_min * 60_000:
            return
        self._seen[uid] = now
        with self._lock:
            self.db.execute("UPDATE users SET last_seen_ms = ? WHERE id = ?", (now, uid))
            self.db.commit()

    def logins(self, limit: int | None = None) -> list[dict]:
        """최근 로그인 기록(새것부터)."""
        with self._lock:
            rows = self.db.execute("SELECT l.ts, l.kind, l.user_id, u.username, u.name FROM login_log l JOIN users u ON u.id = l.user_id "
                                   "ORDER BY l.id DESC LIMIT ?", (limit or self.c.login_log_limit,)).fetchall()
        return [{"ts": r[0], "kind": r[1], "kind_name": LOGIN_KINDS.get(r[1], r[1]), "user_id": r[2], "username": r[3], "name": r[4]} for r in rows]

    def _dummy(self) -> str:
        if not hasattr(self, "_dummy_hash"):
            self._dummy_hash = self._hash("-")
        return self._dummy_hash

    def _match(self, name: str, phone: str, username: str | None = None) -> list[dict]:
        try:
            mac, name = self._mac(self._phone(phone)), self._name(name)
        except AccountError:
            return []
        with self._lock:
            rows = self.db.execute("SELECT id, username, name FROM users WHERE phone_mac = ?", (mac,)).fetchall()
        return [{"id": i, "username": u} for i, u, n in rows
                if n == name and (username is None or u == (username or "").strip().lower())]

    def find_ids(self, name: str, phone: str) -> list[str]:
        """가입 때 적은 이름·휴대폰 번호가 맞는 아이디. 가운데를 가려서 돌려준다."""
        def mask(u: str) -> str:
            keep = max(2, len(u) // 2)
            return u[:keep] + "*" * (len(u) - keep)
        return [mask(m["username"]) for m in self._match(name, phone)]

    def request_reset(self, username: str, name: str, phone: str, new_password: str) -> bool:
        """맞는 회원이면 재설정 요청을 남긴다(관리자 승인 전에는 바뀌지 않는다). 맞았는지는 화면에 알리지 않는다."""
        pw_hash = self._hash(self._password(new_password))
        m = self._match(name, phone, username)
        if not m:
            return False
        uid = m[0]["id"]
        self._exec("UPDATE pw_resets SET status = 'replaced', decided_ms = ? WHERE user_id = ? AND status = 'pending'", (self._clock(), uid))
        self._exec("INSERT INTO pw_resets (user_id, pw_hash, created_ms) VALUES (?,?,?)", (uid, pw_hash, self._clock()))
        return True

    def decide(self, uid: int, action: str, actor_id: int | None = None) -> dict:
        if action not in ACTIONS:
            raise AccountError(f"할 수 없는 처리: {action}")
        u = self._row("id = ?", (uid,))
        if not u:
            raise KeyError(uid)
        frm, to = ACTIONS[action]
        if u["status"] not in frm:
            raise AccountError(f"지금 상태({STATUS.get(u['status'], u['status'])})에서는 할 수 없습니다")
        if u["role"] == "admin" or uid == actor_id:
            raise AccountError("관리자 계정은 여기서 바꿀 수 없습니다")
        self._exec("UPDATE users SET status = ?, decided_ms = ?, sver = sver + 1 WHERE id = ?", (to, self._clock(), uid))
        return self.get(uid)

    def decide_reset(self, rid: int, approve: bool) -> dict:
        with self._lock:
            r = self.db.execute("SELECT user_id, pw_hash, status FROM pw_resets WHERE id = ?", (rid,)).fetchone()
        if not r:
            raise KeyError(rid)
        if r[2] != "pending":
            raise AccountError("이미 처리한 요청입니다")
        if approve:                                        # 새 비밀번호 적용 + 기존 로그인은 모두 풀린다
            self._exec("UPDATE users SET pw_hash = ?, sver = sver + 1 WHERE id = ?", (r[1], r[0]))
        self._exec("UPDATE pw_resets SET status = ?, decided_ms = ?, pw_hash = '' WHERE id = ?",
                   ("approved" if approve else "rejected", self._clock(), rid))
        return {"id": rid, "status": "approved" if approve else "rejected"}

    def change_password(self, uid: int, old: str, new: str) -> dict:
        with self._lock:
            r = self.db.execute("SELECT pw_hash FROM users WHERE id = ?", (uid,)).fetchone()
        if not r or not verify_password(old or "", r[0]):
            raise AccountError("지금 비밀번호가 맞지 않습니다" if not r or r[0] else "간편 로그인 계정은 비밀번호가 없습니다")
        self._exec("UPDATE users SET pw_hash = ?, sver = sver + 1 WHERE id = ?", (self._hash(self._password(new)), uid))
        return self.get(uid)

    def set_admin_password(self, username: str, new: str) -> dict:
        """서버에서 직접 쓰는 비상용(관리자가 비밀번호를 잊었을 때). 화면에는 연결하지 않는다."""
        u = self._row("username = ? AND role = 'admin'", ((username or "").strip().lower(),))
        if not u:
            raise KeyError(username)
        self._exec("UPDATE users SET pw_hash = ?, sver = sver + 1 WHERE id = ?", (self._hash(self._password(new)), u["id"]))
        return self.get(u["id"])
