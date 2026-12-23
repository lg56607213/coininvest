"""투자일지: 회원 자신의 바이비트 거래(끝난 포지션)를 API 키로 가져와 기록하고 복기 메모를 붙인다. 키 보관도 여기서 한다.

2026-12-23 사용자 지시: "투자일지 … 본인 거래건에 대해 기록이 되고 복기", "일단 그럼 admin 인 내것만 만드는 건으로 먼저 해보자",
"아냐 그냥 주문까지 할 수 있게 구현해". CLAUDE.md '개인 거래 API 키 요청·저장 금지'의 예외(같은 날 지시)이며 아래를 지킨다.

- 이 모듈은 거래소에 GET(조회)만 보낸다. 주문은 app.live.trade 가 따로 맡고, 사람이 화면에서 누른 요청으로만 나간다.
- 출금·이체 권한이 있는 키는 설정(allow_wallet_key)이 허락할 때만 받는다. 이 코드는 출금·이체 요청을 만들지 않는다. 거래 권한 키는 설정이 허락할 때만, 서버 IP 에 묶인 것만 받는다. 읽기 전용 키는 그대로 받는다.
- 키와 비밀값은 암호화해 저장하고(Fernet), 기록·응답·오류 문구에 싣지 않는다. 화면에는 키의 끝 4자만 보인다.
- 숫자는 거래소가 준 값 그대로 적는다. 빠진 값은 0 으로 채우지 않고 None 으로 둔다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("live.journal")
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
BAD_TIME = 10002      # 바이비트: 요청 시각이 허용 범위 밖(내 시계가 어긋남)


class JournalError(Exception):
    """화면에 그대로 보여 줄 수 있는 한국어 오류. 키·비밀값은 담지 않는다."""


def _f(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _i(v) -> int | None:
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class BybitReader:
    """바이비트 V5 개인 자료 조회(GET 전용). 서명: timestamp + api_key + recv_window + queryString 의 HMAC-SHA256."""

    def __init__(self, api_key: str, api_secret: str, cfg, client: httpx.Client | None = None, now_ms: Callable[[], int] | None = None):
        self._key, self._secret, self.c = api_key, api_secret.encode(), cfg
        # IPv4 로만 나간다: 키를 서버의 IPv4 주소(server_ip)에 묶으므로, IPv6 로 나가면 거래소가 'IP 가 다르다'고 거절한다
        self._client = client or httpx.Client(base_url=cfg.base_url, timeout=cfg.timeout_sec, transport=httpx.HTTPTransport(local_address="0.0.0.0"))
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._skew = 0      # 거래소 시계 − 내 시계(ms). 시각이 어긋났다는 거절(BAD_TIME)을 받으면 한 번 맞춘다

    def _headers(self, payload: str) -> dict:
        ts, win = str(self._now() + self._skew), str(self.c.recv_window_ms)
        sign = hmac.new(self._secret, (ts + self._key + win + payload).encode(), hashlib.sha256).hexdigest()
        return {"X-BAPI-API-KEY": self._key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": win, "X-BAPI-SIGN": sign}

    def _sync_clock(self) -> None:
        try:
            t = self._client.get("/v5/market/time").json()
            self._skew = int(t["time"]) - self._now()
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass

    def _result(self, call, retry: bool = True) -> dict:
        """call 은 부를 때마다 새 시각으로 서명한 요청을 보낸다."""
        try:
            r = call()
        except httpx.HTTPError as e:
            raise JournalError(f"바이비트에 연결하지 못했습니다({type(e).__name__})") from None
        try:
            body = r.json()
        except ValueError:
            why = {401: "키가 맞지 않거나 지워진 키입니다", 403: "이 서버의 접속을 바이비트가 막았습니다(IP 제한·지역 제한·요청 과다)"}.get(r.status_code, "알 수 없는 답")
            raise JournalError(f"바이비트가 거절했습니다: {why} (HTTP {r.status_code})") from None
        if body.get("retCode") == BAD_TIME and retry:
            self._sync_clock()
            return self._result(call, False)
        if body.get("retCode") != 0:
            raise JournalError(f"바이비트가 거절했습니다: {body.get('retMsg') or '사유 없음'} (코드 {body.get('retCode')})")
        return body.get("result") or {}

    def _get(self, path: str, params: dict | None = None) -> dict:
        qs = urlencode(sorted((k, v) for k, v in (params or {}).items() if v is not None))
        return self._result(lambda: self._client.get(path + (f"?{qs}" if qs else ""), headers=self._headers(qs)))      # 다시 보낼 때 서명도 새로 한다

    def key_info(self) -> dict:
        return self._get("/v5/user/query-api")

    def closed_pnl(self, category: str, start_ms: int, end_ms: int) -> list[dict]:
        """[start_ms, end_ms] 에 닫힌 포지션. 한 번에 7일까지만 물을 수 있어 부르는 쪽이 구간을 나눈다."""
        out, cursor = [], None
        for _ in range(self.c.max_pages):
            res = self._get("/v5/position/closed-pnl", {"category": category, "startTime": start_ms, "endTime": end_ms,
                                                         "limit": self.c.page_limit, "cursor": cursor})
            out.extend(res.get("list") or [])
            cursor = res.get("nextPageCursor")
            if not cursor or not res.get("list"):
                return out
        raise JournalError("한 구간의 거래가 너무 많아 다 가져오지 못했습니다(쪽 수 한도)")


def key_summary(info: dict) -> dict:
    """키 정보에서 화면·판정에 쓰는 것만. secret 은 거래소도 돌려주지 않는다."""
    perms = {k: v for k, v in (info.get("permissions") or {}).items() if v}
    ro = _i(info.get("readOnly")) == 1
    return {"read_only": ro, "ips": [x for x in (info.get("ips") or []) if x and x != "*"],
            "deadline_day": _i(info.get("deadlineDay")), "expired_at": info.get("expiredAt") or None,
            "user_id": str(info.get("userID") or "") or None, "permissions": perms,
            "can_trade": not ro and "Order" in (perms.get("ContractTrade") or []),
            "can_move_money": not ro and bool(perms.get("Wallet"))}      # 출금·이체. 읽기 전용 키의 Wallet 은 조회일 뿐이다


def key_problem(info: dict, cfg) -> str | None:
    """이 키를 받을 수 없는 까닭(받을 수 있으면 None)."""
    if info["read_only"]:
        return None
    if info["can_move_money"] and not cfg.allow_wallet_key:
        return "출금·이체 권한이 있는 키는 받지 않습니다. 바이비트에서 '지갑' 권한을 빼고 다시 만들어 주세요"
    if not cfg.allow_trade_key:
        return "읽기 전용 키가 아닙니다. 바이비트에서 '읽기 전용'으로 새로 만들어 주세요"
    if cfg.trade_key_require_ip and cfg.server_ip not in info["ips"]:
        return f"거래 권한이 있는 키는 서버 IP({cfg.server_ip})에 묶인 것만 받습니다. 바이비트 키 설정에서 이 IP만 허용해 주세요"
    return None


def trade_row(category: str, x: dict) -> dict | None:
    """closed-pnl 한 줄 → 일지 한 줄. side 는 닫는 주문의 방향이라 Sell 이면 롱을 닫은 것이다."""
    oid, sym = str(x.get("orderId") or ""), str(x.get("symbol") or "")
    if not oid or not sym:
        return None
    side = {"Sell": "long", "Buy": "short"}.get(x.get("side"))
    return {"order_id": oid, "category": category, "symbol": sym, "side": side, "qty": _f(x.get("closedSize")),
            "entry": _f(x.get("avgEntryPrice")), "exit": _f(x.get("avgExitPrice")), "entry_value": _f(x.get("cumEntryValue")),
            "exit_value": _f(x.get("cumExitValue")), "pnl": _f(x.get("closedPnl")), "open_fee": _f(x.get("openFee")),
            "close_fee": _f(x.get("closeFee")), "leverage": _f(x.get("leverage")), "order_type": x.get("orderType") or None,
            "exec_type": x.get("execType") or None, "created_ms": _i(x.get("createdTime")), "closed_ms": _i(x.get("updatedTime"))}


COLS = ("order_id", "category", "symbol", "side", "qty", "entry", "exit", "entry_value", "exit_value", "pnl", "open_fee", "close_fee",
        "leverage", "order_type", "exec_type", "created_ms", "closed_ms")


def _agg(rows: list[dict]) -> dict:
    """끝난 건 묶음의 실측. 손익을 모르는 건(pnl None)은 세지 않고 unknown 으로 따로 알린다."""
    known = [r for r in rows if r["pnl"] is not None]
    wins, losses = [r["pnl"] for r in known if r["pnl"] > 0], [r["pnl"] for r in known if r["pnl"] < 0]
    fees = [(r["open_fee"] or 0) + (r["close_fee"] or 0) for r in known if r["open_fee"] is not None or r["close_fee"] is not None]
    avg_w = sum(wins) / len(wins) if wins else None
    avg_l = sum(losses) / len(losses) if losses else None
    return {"n": len(known), "unknown": len(rows) - len(known), "wins": len(wins), "losses": len(losses),
            "win_rate": round(len(wins) / len(known) * 100, 1) if known else None,
            "pnl_usdt": round(sum(r["pnl"] for r in known), 4), "fee_usdt": round(sum(fees), 4) if fees else None,
            "avg_win": round(avg_w, 4) if avg_w is not None else None, "avg_loss": round(avg_l, 4) if avg_l is not None else None,
            "payoff": round(avg_w / abs(avg_l), 2) if avg_w is not None and avg_l else None,
            "best": max((r["pnl"] for r in known), default=None), "worst": min((r["pnl"] for r in known), default=None)}


def stats(rows: list[dict]) -> dict:
    by_side, by_sym, by_day = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        by_side[r["side"] or "?"].append(r)
        by_sym[r["symbol"]].append(r)
        if r["closed_ms"]:
            by_day[datetime.fromtimestamp(r["closed_ms"] / 1000, KST).strftime("%Y-%m-%d")].append(r)
    sym = sorted(({"symbol": s} | _agg(v) for s, v in by_sym.items()), key=lambda a: a["pnl_usdt"])
    return {"total": _agg(rows), "by_side": {k: _agg(v) for k, v in by_side.items()}, "by_symbol": sym,
            "by_day": [{"day": d} | _agg(v) for d, v in sorted(by_day.items())],
            "reviewed": sum(1 for r in rows if r.get("note"))}


class Journal:
    def __init__(self, db_path: Path, cfg, secret: bytes | None = None,
                 reader_factory: Callable[[str, str], object] | None = None, now_ms: Callable[[], int] | None = None):
        self.c = cfg
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._factory = reader_factory or (lambda k, s: BybitReader(k, s, cfg))
        self._lock, self._sync_lock = threading.Lock(), threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = Fernet(self._cipher_key(db_path.parent / cfg.key_file, secret))
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("""CREATE TABLE IF NOT EXISTS journal_keys (
            uid INTEGER PRIMARY KEY, api_key_enc TEXT NOT NULL, secret_enc TEXT NOT NULL, key_tail TEXT NOT NULL,
            info TEXT NOT NULL DEFAULT '{}', added_ms INTEGER NOT NULL, last_sync_ms INTEGER, last_error TEXT)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS journal_trades (
            uid INTEGER NOT NULL, order_id TEXT NOT NULL, category TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT,
            qty REAL, entry REAL, exit REAL, entry_value REAL, exit_value REAL, pnl REAL, open_fee REAL, close_fee REAL, leverage REAL,
            order_type TEXT, exec_type TEXT, created_ms INTEGER, closed_ms INTEGER, available_at INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '', note_ms INTEGER,
            PRIMARY KEY (uid, order_id))""")
        self._con.execute("CREATE INDEX IF NOT EXISTS journal_trades_time ON journal_trades(uid, closed_ms)")
        self._con.commit()

    @staticmethod
    def _cipher_key(path: Path, secret: bytes | None) -> bytes:
        """서버 비밀값이 있으면 거기서 만든다(DB 파일만 새어 나가서는 풀 수 없다). 없으면(잠금 없는 PC) 옆 파일에 만들어 둔다."""
        if secret:
            return base64.urlsafe_b64encode(hashlib.sha256(b"coin-radar journal key v1:" + secret).digest())
        try:
            return path.read_bytes().strip()
        except FileNotFoundError:
            k = Fernet.generate_key()
            path.write_bytes(k)
            try:
                path.chmod(0o600)
            except OSError:
                pass
            return k

    # ---- 키 ------------------------------------------------------------------------
    def _row(self, uid: int):
        return self._con.execute("SELECT * FROM journal_keys WHERE uid = ?", (uid,)).fetchone()

    def secrets(self, uid: int) -> tuple[str, str]:
        """(키, 비밀값). 거래소 요청을 만들 때만 쓰고, 기록·응답에 싣지 않는다."""
        r = self._row(uid)
        if r is None:
            raise JournalError("바이비트 키가 등록되어 있지 않습니다")
        try:
            return self._fernet.decrypt(r["api_key_enc"].encode()).decode(), self._fernet.decrypt(r["secret_enc"].encode()).decode()
        except InvalidToken:
            raise JournalError("저장된 키를 풀 수 없습니다(서버 비밀값이 바뀜). 키를 다시 등록해 주세요") from None

    def _reader(self, uid: int):
        return self._factory(*self.secrets(uid))

    def status(self, uid: int) -> dict:
        r = self._row(uid)
        if r is None:
            return {"connected": False}
        return {"connected": True, "key_tail": r["key_tail"], "added_ms": r["added_ms"], "last_sync_ms": r["last_sync_ms"],
                "last_error": r["last_error"]} | json.loads(r["info"])

    def set_key(self, uid: int, api_key: str, api_secret: str) -> dict:
        """키를 거래소에 확인한 뒤 저장한다. 받을 수 없는 키(key_problem)는 저장하지 않는다."""
        api_key, api_secret = (api_key or "").strip(), (api_secret or "").strip()
        if not api_key or not api_secret:
            raise JournalError("API 키와 비밀값을 모두 넣어 주세요")
        info = key_summary(self._factory(api_key, api_secret).key_info())
        why = key_problem(info, self.c)
        if why:
            raise JournalError(why)
        enc = lambda s: self._fernet.encrypt(s.encode()).decode()      # noqa: E731
        with self._lock:
            self._con.execute("""INSERT INTO journal_keys (uid, api_key_enc, secret_enc, key_tail, info, added_ms) VALUES (?,?,?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET api_key_enc = excluded.api_key_enc, secret_enc = excluded.secret_enc, key_tail = excluded.key_tail,
                    info = excluded.info, added_ms = excluded.added_ms, last_error = NULL""",
                              (uid, enc(api_key), enc(api_secret), api_key[-4:], json.dumps(info, ensure_ascii=False), self._now()))
            self._con.commit()
        log.info("journal: key registered uid %s (read_only %s, ip bound %s)", uid, info["read_only"], bool(info["ips"]))
        return self.status(uid)

    def drop_key(self, uid: int) -> None:
        """키만 지운다. 이미 가져온 거래 기록과 메모는 남는다."""
        with self._lock:
            self._con.execute("DELETE FROM journal_keys WHERE uid = ?", (uid,))
            self._con.commit()
        log.info("journal: key removed uid %s", uid)

    def uids(self) -> list[int]:
        return [r[0] for r in self._con.execute("SELECT uid FROM journal_keys")]

    def refresh_info(self, uid: int) -> dict:
        """키 권한을 거래소에 다시 묻는다. 받을 수 없는 키로 바뀌었으면 JournalError."""
        info = key_summary(self._reader(uid).key_info())
        why = key_problem(info, self.c)
        with self._lock:
            self._con.execute("UPDATE journal_keys SET info = ?, last_error = COALESCE(?, last_error) WHERE uid = ?",
                              (json.dumps(info, ensure_ascii=False), why, uid))
            self._con.commit()
        if why:
            raise JournalError(why)
        return info

    # ---- 가져오기 ---------------------------------------------------------------------
    def sync(self, uid: int) -> dict:
        """마지막으로 가져온 뒤부터 지금까지 닫힌 포지션을 가져온다. 처음이면 backfill_days 만큼 거슬러 올라간다."""
        with self._sync_lock:
            now = self._now()
            try:
                reader = self._reader(uid)
                last = self._con.execute("SELECT MAX(closed_ms) FROM journal_trades WHERE uid = ?", (uid,)).fetchone()[0]
                start = (last - self.c.overlap_min * 60_000) if last else now - self.c.backfill_days * DAY_MS
                got, new = 0, 0
                for cat in self.c.categories:
                    s = start
                    while s < now:
                        e = min(s + self.c.window_days * DAY_MS, now)
                        rows = [t for x in reader.closed_pnl(cat, s, e) if (t := trade_row(cat, x))]
                        got += len(rows)
                        new += self._save(uid, rows, now)
                        s = e + 1      # 구간 양 끝이 모두 포함이라 겹치지 않게 1ms 뒤부터
                info = key_summary(reader.key_info())      # 만료까지 남은 날·IP 묶음·권한이 바뀌었는지 함께 본다
                err = key_problem(info, self.c)
            except JournalError as ex:
                self._mark(uid, now, str(ex), None)
                raise
            self._mark(uid, now, err, info)
            return {"fetched": got, "new": new}

    def _mark(self, uid: int, now: int, err: str | None, info: dict | None) -> None:
        with self._lock:
            if info is not None:
                self._con.execute("UPDATE journal_keys SET info = ? WHERE uid = ?", (json.dumps(info, ensure_ascii=False), uid))
            self._con.execute("UPDATE journal_keys SET last_sync_ms = ?, last_error = ? WHERE uid = ?", (now, err, uid))
            self._con.commit()

    def _save(self, uid: int, rows: list[dict], now: int) -> int:
        """같은 주문 번호는 값만 새로 적고 메모는 건드리지 않는다. 새로 들어온 건수를 돌려준다."""
        if not rows:
            return 0
        with self._lock:
            before = self._con.execute("SELECT COUNT(*) FROM journal_trades WHERE uid = ?", (uid,)).fetchone()[0]
            self._con.executemany(
                f"""INSERT INTO journal_trades (uid, {", ".join(COLS)}, available_at) VALUES (?, {", ".join("?" * len(COLS))}, ?)
                    ON CONFLICT(uid, order_id) DO UPDATE SET {", ".join(f"{c} = excluded.{c}" for c in COLS[1:])}""",
                [(uid, *(r[c] for c in COLS), now) for r in rows])
            self._con.commit()
            return self._con.execute("SELECT COUNT(*) FROM journal_trades WHERE uid = ?", (uid,)).fetchone()[0] - before

    # ---- 보기·복기 --------------------------------------------------------------------
    def trades(self, uid: int, since_ms: int | None = None) -> list[dict]:
        q, a = "SELECT * FROM journal_trades WHERE uid = ?", [uid]
        if since_ms is not None:
            q, a = q + " AND closed_ms >= ?", a + [since_ms]
        out = []
        for r in self._con.execute(q + " ORDER BY closed_ms DESC, order_id", a):
            d = {k: r[k] for k in r.keys() if k not in ("uid", "available_at")}
            ev, lev = d["entry_value"], d["leverage"]
            d["tags"] = [t for t in d["tags"].split(",") if t]
            d["ret_pct"] = round(d["pnl"] / ev * 100, 3) if d["pnl"] is not None and ev else None          # 포지션 금액 대비
            d["roi_pct"] = round(d["ret_pct"] * lev, 2) if d["ret_pct"] is not None and lev else None      # 증거금 대비(배율 반영, 어림)
            out.append(d)
        return out

    def view(self, uid: int, days: int | None = None) -> dict:
        now = self._now()
        rows = self.trades(uid, now - days * DAY_MS if days else None)
        return {"now": now, "status": self.status(uid), "days": days, "stats": stats(rows), "trades": rows[: self.c.list_max],
                "total_rows": len(rows), "server_ip": self.c.server_ip, "backfill_days": self.c.backfill_days,
                "sync_min": self.c.sync_min, "note_chars": self.c.note_chars, "tags": list(self.c.tags),
                "allow_trade_key": self.c.allow_trade_key}

    def set_note(self, uid: int, order_id: str, note: str, tags: list[str]) -> None:
        note = (note or "").strip()
        if len(note) > self.c.note_chars:
            raise JournalError(f"메모는 {self.c.note_chars}자까지 적을 수 있습니다")
        bad = [t for t in tags if t not in self.c.tags]
        if bad:
            raise JournalError(f"없는 분류: {', '.join(bad)}")
        with self._lock:
            n = self._con.execute("UPDATE journal_trades SET note = ?, tags = ?, note_ms = ? WHERE uid = ? AND order_id = ?",
                                  (note, ",".join(tags), self._now(), uid, order_id)).rowcount
            self._con.commit()
        if not n:
            raise JournalError("없는 거래입니다")
