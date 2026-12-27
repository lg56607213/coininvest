"""휴대폰·브라우저 푸시 알림(Web Push). 화면을 닫아 두어도 추적 알림이 온다.

- 서버 키(VAPID)는 처음 켤 때 스스로 만들어 data/state 에 둔다(외부 가입·발급 없음, 저장소에 올리지 않음).
- 구독(기기)은 events.sqlite 의 push_subs 표. 푸시 서비스가 "없는 구독"(404·410)이라 답하면 숨김 처리한다.
- 구독 주소는 설정의 allowed_hosts(구글·애플·모질라·MS 푸시 서버)만 받는다. 서버가 임의 주소로 요청하지 않게 한다.
- 알림 문구는 관측 사실만 적고 매매 지시를 쓰지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from app.common.config import PushCfg
from app.common.actor import uid
from app.common.timeutil import now_ms

log = logging.getLogger(__name__)
Sender = Callable[[dict, str], int]          # (구독 정보, 본문) → HTTP 상태


def host_allowed(endpoint: str, allowed: list[str]) -> bool:
    u = urlsplit(endpoint)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == a or host.endswith("." + a) for a in allowed)


KINDS = {"watch": "추적 알림", "advice": "AI조언 알림", "cond": "사용자조건 알림", "level": "가격 도달 알림"}     # 화면 [알림]에서 종류별로 켜고 끈다(서버 전체)


def kind_of(rule: str) -> str | None:
    return next((k for k in KINDS if rule.startswith(k + "_")), None)


def for_all(rule: str) -> bool:
    """추적·AI조언·조건 알림은 모든 기기로, 레이더 신호는 켠 기기로만 보낸다."""
    return rule.startswith(("watch_", "advice_", "cond_"))


def event_payload(ev: dict, labels: dict) -> dict:
    sym = ev["symbol"]
    base = sym[:-4] if sym.endswith("USDT") else sym
    return {"title": f"{base} · {labels.get(ev['rule'], ev['rule']).replace('추적: ', '')}",
            "body": f"{ev['message']}\n(관측값, 매매 권유 아님)",
            "url": "/#/advice" if ev["rule"].startswith("advice_") else f"/#/s/{sym}", "tag": f"{sym}:{ev['rule']}"}


class PushService:
    def __init__(self, cfg: PushCfg, db_path: Path, key_path: Path, sender: Sender | None = None):
        self.c, self.key_path = cfg, key_path
        self._sender = sender
        self._vapid = None
        self.public_key: str | None = None
        self.error: str | None = None
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self._lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS push_subs (
            endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL, radar INTEGER NOT NULL DEFAULT 0,
            label TEXT, created_ms INTEGER NOT NULL, last_ok_ms INTEGER, disabled_ms INTEGER, last_error TEXT)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS push_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, title TEXT NOT NULL, body TEXT, url TEXT, tag TEXT,
            radar INTEGER NOT NULL DEFAULT 0, sent INTEGER, failed INTEGER)""")      # sent NULL = 기록 기능 전의 신호로 채운 줄
        self.db.execute("CREATE TABLE IF NOT EXISTS push_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for t in ("push_subs", "push_log"):               # 회원별: 어느 회원의 기기·알림인지(회원제 이전 것은 대표 관리자 0)
            if "uid" not in {r[1] for r in self.db.execute(f"PRAGMA table_info({t})")}:
                self.db.execute(f"ALTER TABLE {t} ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")
        self.db.commit()
        if cfg.enabled:
            try:
                self._load_keys()
            except Exception as e:                      # 키를 못 만들면 푸시만 끄고 나머지는 계속 돈다
                log.exception("push keys unavailable")
                self.error = f"푸시 키를 준비하지 못했습니다({type(e).__name__})"

    # ---- 서버 키 -----------------------------------------------------------
    def _load_keys(self) -> None:
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid02, b64urlencode   # RFC 8292 방식(애플 푸시가 요구)
        if self.key_path.exists():
            self._vapid = Vapid02.from_pem(self.key_path.read_bytes())
        else:
            self._vapid = Vapid02()
            self._vapid.generate_keys()
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            self.key_path.write_bytes(self._vapid.private_pem())
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
        raw = self._vapid.public_key.public_bytes(serialization.Encoding.X962,
                                                  serialization.PublicFormat.UncompressedPoint)
        self.public_key = b64urlencode(raw)

    @property
    def ready(self) -> bool:
        return self.c.enabled and (self._sender is not None or self._vapid is not None)

    # ---- 구독 ---------------------------------------------------------------
    def subscribe(self, endpoint: str, p256dh: str, auth: str, radar: bool = False, label: str = "") -> None:
        if not host_allowed(endpoint, self.c.allowed_hosts):
            raise ValueError("지원하지 않는 푸시 서버 주소입니다")
        with self._lock:
            # 한 기기는 마지막으로 알림을 켠 회원의 것이 된다
            self.db.execute("""INSERT INTO push_subs (endpoint, p256dh, auth, radar, label, created_ms, uid) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth, radar = excluded.radar,
                label = excluded.label, uid = excluded.uid, disabled_ms = NULL, last_error = NULL""",
                            (endpoint, p256dh, auth, int(radar), label[:60], now_ms(), uid()))
            self.db.commit()

    def unsubscribe(self, endpoint: str) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE push_subs SET disabled_ms = ? WHERE endpoint = ? AND disabled_ms IS NULL AND uid = ?",
                                  (now_ms(), endpoint, uid()))
            self.db.commit()
        return cur.rowcount > 0

    def subs(self, owner: int | None = None) -> list[dict]:
        """켜져 있는 기기. owner 를 주면 그 회원 것만, 없으면 전부."""
        with self._lock:
            cur = self.db.execute("SELECT endpoint, p256dh, auth, radar, label, created_ms, last_ok_ms, last_error, uid "
                                  "FROM push_subs WHERE disabled_ms IS NULL AND (? IS NULL OR uid = ?) ORDER BY created_ms", (owner, owner))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def status(self, endpoint: str | None = None) -> dict:
        subs = self.subs(uid())
        mine = next((s for s in subs if s["endpoint"] == endpoint), None)
        return {"enabled": self.ready, "public_key": self.public_key, "error": self.error, "devices": len(subs),
                "subscribed": mine is not None, "radar": bool(mine and mine["radar"])}

    # ---- 전송 ---------------------------------------------------------------
    def _post(self, sub: dict, body: str) -> int:
        if self._sender:
            return self._sender(sub, body)
        from pywebpush import WebPushException, webpush
        try:
            r = webpush({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}, data=body,
                        vapid_private_key=self._vapid, vapid_claims={"sub": self.c.subject},
                        ttl=self.c.ttl_sec, timeout=self.c.timeout_sec, headers={"Urgency": "high"})
            return r.status_code
        except WebPushException as e:
            return e.response.status_code if e.response is not None else 0

    # ---- 알림 종류별 켜기·끄기 ------------------------------------------------
    @staticmethod
    def _kk(kind: str, owner: int) -> str:
        return f"{owner}:kind_{kind}" if owner else f"kind_{kind}"

    def kinds(self, owner: int | None = None) -> dict[str, bool]:
        owner = uid() if owner is None else owner
        with self._lock:
            saved = dict(self.db.execute("SELECT key, value FROM push_settings").fetchall())
        return {k: saved.get(self._kk(k, owner), "1") == "1" for k in KINDS}

    def set_kind(self, kind: str, on: bool) -> dict[str, bool]:
        if kind not in KINDS:
            raise ValueError(f"알림 종류는 {' | '.join(KINDS)} 중 하나")
        with self._lock:
            self.db.execute("INSERT INTO push_settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (self._kk(kind, uid()), "1" if on else "0"))
            self.db.commit()
        return self.kinds()

    # ---- 보낸 알림 기록(알림 메뉴) ---------------------------------------------
    def log_add(self, ts: int, payload: dict, radar_only: bool, sent: int | None = None, failed: int | None = None,
                owner: int = 0) -> None:
        with self._lock:
            self.db.execute("INSERT INTO push_log(ts, title, body, url, tag, radar, sent, failed, uid) VALUES (?,?,?,?,?,?,?,?,?)",
                            (ts, payload.get("title") or "", payload.get("body"), payload.get("url"), payload.get("tag"),
                             int(radar_only), sent, failed, owner))
            self.db.commit()

    def log_count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM push_log").fetchone()[0]

    def log_recent(self, limit: int | None = None) -> list[dict]:
        """지금 회원의 기기에 전달된 알림만. 기록 기능 전의 줄(sent NULL)은 그때 켜져 있던 기기가 받을 수 있었던 것만 보여 준다."""
        with self._lock:
            cur = self.db.execute("""SELECT id, ts, title, body, url, tag, radar, sent, failed FROM push_log l
                WHERE l.uid = ? AND (l.sent > 0 OR (l.sent IS NULL AND EXISTS (SELECT 1 FROM push_subs s WHERE s.created_ms <= l.ts
                    AND s.uid = l.uid AND (s.disabled_ms IS NULL OR s.disabled_ms > l.ts) AND (l.radar = 0 OR s.radar = 1))))
                ORDER BY ts DESC, id DESC LIMIT ?""",
                                  (uid(), min(limit or self.c.log_limit, self.c.log_limit)))
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) | {"radar": bool(r[6])} for r in cur.fetchall()]

    def send(self, payload: dict, radar_only: bool = False, kind: str | None = None, owner: int | None = None,
             everyone: bool = False) -> dict:
        """한 회원(owner, 없으면 지금 회원)의 기기로 보낸다. everyone=True 면 모든 회원(레이더 신호처럼 같이 보는 것).
        radar_only=True 면 '레이더 신호도 받기'를 켠 기기만. kind 를 주면 그 종류를 꺼 둔 회원에게는 보내지 않는다.
        결과 건수(합계)를 돌려준다. 알림 기록은 회원마다 따로 남긴다."""
        total = {"sent": 0, "failed": 0, "removed": 0}
        if not self.ready:
            return total
        owners = sorted({s["uid"] for s in self.subs()}) if everyone else [uid() if owner is None else owner]
        for o in owners:
            if kind and not self.kinds(o).get(kind, True):
                continue
            out = self._send_to(o, payload, radar_only)
            for k in total:
                total[k] += out[k]
        return total

    def _send_to(self, owner: int, payload: dict, radar_only: bool) -> dict:
        out = {"sent": 0, "failed": 0, "removed": 0}
        body = json.dumps(payload, ensure_ascii=False)
        for sub in self.subs(owner):
            if radar_only and not sub["radar"]:
                continue
            try:
                code = self._post(sub, body)
            except Exception as e:
                log.warning("push send failed: %r", e)
                code = 0
            with self._lock:
                if 200 <= code < 300:
                    out["sent"] += 1
                    self.db.execute("UPDATE push_subs SET last_ok_ms = ?, last_error = NULL WHERE endpoint = ?",
                                    (now_ms(), sub["endpoint"]))
                elif code in (404, 410):               # 기기에서 알림을 껐거나 앱을 지움
                    out["removed"] += 1
                    self.db.execute("UPDATE push_subs SET disabled_ms = ?, last_error = ? WHERE endpoint = ?",
                                    (now_ms(), f"HTTP {code}", sub["endpoint"]))
                else:
                    out["failed"] += 1
                    self.db.execute("UPDATE push_subs SET last_error = ? WHERE endpoint = ?",
                                    (f"HTTP {code}" if code else "전송 실패", sub["endpoint"]))
                self.db.commit()
        self.log_add(now_ms(), payload, radar_only, out["sent"], out["failed"], owner)
        return out

    def send_events(self, events: list[dict], labels: dict) -> None:
        """새 신호 중 알림 대상만 보낸다. 추적·AI조언 알림은 그 회원의 모든 기기, 레이더 신호는 켠 기기(모든 회원)만."""
        for ev in events:
            if not ev.get("notify"):
                continue
            if for_all(ev["rule"]):
                self.send(event_payload(ev, labels), kind=kind_of(ev["rule"]), owner=ev.get("uid") or 0)
            else:
                self.send(event_payload(ev, labels), radar_only=True, everyone=True)

    def close(self) -> None:
        self.db.close()
