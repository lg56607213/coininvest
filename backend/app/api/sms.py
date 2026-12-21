"""가입 때 휴대폰 문자 인증(2026-12-21 지시).

가입 화면에서 [인증번호 받기] → 그 번호로 숫자 인증번호를 문자로 보낸다 → 가입할 때 인증번호가 맞아야 계정이 만들어진다.
간편 로그인(구글·카카오)으로 처음 들어온 사람도 같은 인증을 거친 뒤에 계정이 만들어진다.

- 문자 발송 키는 서버 환경변수에만 둔다(ENV_KEY / ENV_SECRET / ENV_FROM). 하나라도 없으면 이 기능은 꺼지고 지금까지처럼 인증 없이 가입된다.
- 번호와 인증번호는 그대로 저장하지 않는다(서버 비밀값으로 만든 MAC 만 남긴다).
- 요금 보호: 같은 번호 다시 받기 간격, 번호별 하루 횟수, IP별 시간당 횟수, 전체 시간당 횟수를 넘으면 보내지 않는다.
- 발송은 SOLAPI REST API(`live.server.auth.phone_verify.api_url`)를 쓴다. 인증 헤더 형식은 SOLAPI 문서의
  `HMAC-SHA256 ApiKey=…, Date=…, salt=…, signature=HMAC-SHA256(date+salt)` 그대로다.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx

from app.common.config import PhoneVerifyCfg

log = logging.getLogger(__name__)

ENV_KEY = "COIN_RADAR_SMS_API_KEY"
ENV_SECRET = "COIN_RADAR_SMS_API_SECRET"
ENV_FROM = "COIN_RADAR_SMS_FROM"              # 문자 업체에 등록한 발신번호(숫자만)
MOBILE = re.compile(r"01[016789]\d{7,8}")
HOUR_MS, DAY_MS = 3_600_000, 86_400_000


class SmsError(Exception):
    """화면에 그대로 보여 줄 수 있는 안내."""


def _now() -> int:
    return int(time.time() * 1000)


class SolapiSender:
    def __init__(self, key: str, secret: str, sender: str, url: str, timeout: float):
        self.key, self.secret, self.sender, self.url, self.timeout = key, secret, sender, url, timeout

    def _auth(self) -> str:
        date, salt = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), secrets.token_hex(16)
        sig = hmac.new(self.secret.encode(), (date + salt).encode(), hashlib.sha256).hexdigest()
        return f"HMAC-SHA256 ApiKey={self.key}, Date={date}, salt={salt}, signature={sig}"

    async def send(self, to: str, text: str) -> None:
        fail = SmsError("문자를 보내지 못했습니다. 잠시 후 다시 시도해 주세요")
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                r = await http.post(self.url, headers={"Authorization": self._auth()},
                                    json={"messages": [{"to": to, "from": self.sender, "text": text}]})
            body = r.json() if r.content else {}
        except (httpx.HTTPError, ValueError):
            log.warning("sms: send failed (network)")
            raise fail from None
        if r.status_code >= 300 or body.get("failedMessageList"):
            failed = (body.get("failedMessageList") or [{}])[0]
            log.warning("sms: send refused: %s %s", r.status_code, body.get("errorCode") or failed.get("statusCode") or "")     # 번호·본문은 남기지 않는다
            raise fail


class PhoneVerify:
    def __init__(self, cfg: PhoneVerifyCfg, db_path: Path, mac: Callable[[str], str], norm: Callable[[str], str],
                 sender=None, env=None, clock=_now):
        """mac = 서버 비밀값으로 만드는 MAC, norm = 번호를 숫자만 남기고 검사하는 함수(둘 다 app.api.accounts 의 것)."""
        self.c, self._mac, self._norm, self._clock = cfg, mac, norm, clock
        if sender is None:
            env = os.environ if env is None else env
            key, sec, frm = ((env.get(k) or "").strip() for k in (ENV_KEY, ENV_SECRET, ENV_FROM))
            sender = SolapiSender(key, sec, re.sub(r"\D", "", frm), cfg.api_url, cfg.timeout_sec) if key and sec and frm else None
        self.sender = sender
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS phone_codes (
              id INTEGER PRIMARY KEY AUTOINCREMENT, phone_mac TEXT NOT NULL, code_mac TEXT NOT NULL, ip_mac TEXT NOT NULL DEFAULT '',
              created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, tries INTEGER NOT NULL DEFAULT 0, verified_ms INTEGER, used_ms INTEGER);
            CREATE INDEX IF NOT EXISTS phone_codes_phone ON phone_codes (phone_mac, id);
        """)
        self.db.commit()

    @property
    def enabled(self) -> bool:
        return bool(self.c.enabled and self.sender is not None)

    def _mobile(self, phone: str) -> str:
        p = self._norm(phone)
        if not MOBILE.fullmatch(p):
            raise SmsError("문자를 받을 수 있는 휴대폰 번호(010…)를 적어 주세요")
        return p

    def _key(self, p: str) -> str:
        return self._mac("verify:" + p)

    def _code_mac(self, p: str, code: str) -> str:
        return self._mac(f"code:{p}:{code}")

    async def request(self, phone: str, ip: str = "") -> dict:
        """인증번호를 만들어 문자로 보낸다. 돌려주는 값: 다시 받을 수 있을 때까지 초, 유효 시간(분)."""
        if not self.enabled:
            raise SmsError("지금은 문자 인증을 쓸 수 없습니다")
        p, now = self._mobile(phone), self._clock()
        key, ip_mac = self._key(p), self._mac("ip:" + ip) if ip else ""
        code = "".join(secrets.choice("0123456789") for _ in range(self.c.code_len))
        with self._lock:
            n = lambda where, *a: self.db.execute(f"SELECT COUNT(*) FROM phone_codes WHERE {where}", a).fetchone()[0]     # noqa: E731
            last = self.db.execute("SELECT MAX(created_ms) FROM phone_codes WHERE phone_mac = ?", (key,)).fetchone()[0]
            if last and now - last < self.c.resend_sec * 1000:
                raise SmsError(f"{int((self.c.resend_sec * 1000 - (now - last)) / 1000) + 1}초 뒤에 다시 받을 수 있습니다")
            if n("phone_mac = ? AND created_ms > ?", key, now - DAY_MS) >= self.c.max_per_phone_per_day:
                raise SmsError("이 번호로 오늘 받을 수 있는 횟수를 넘었습니다. 내일 다시 시도해 주세요")
            if ip_mac and n("ip_mac = ? AND created_ms > ?", ip_mac, now - HOUR_MS) >= self.c.max_per_ip_per_hour:
                raise SmsError("인증번호 요청이 너무 많습니다. 잠시 후 다시 시도해 주세요")
            if n("created_ms > ?", now - HOUR_MS) >= self.c.max_per_hour:
                log.warning("sms: hourly cap reached")
                raise SmsError("지금 인증 요청이 몰려 잠시 받지 않습니다. 조금 뒤에 다시 시도해 주세요")
            cur = self.db.execute("INSERT INTO phone_codes (phone_mac, code_mac, ip_mac, created_ms, expires_ms) VALUES (?,?,?,?,?)",
                                  (key, self._code_mac(p, code), ip_mac, now, now + int(self.c.code_ttl_min * 60_000)))
            self.db.commit()
        try:
            await self.sender.send(p, self.c.text.format(code=code, min=f"{self.c.code_ttl_min:g}"))
        except SmsError:
            with self._lock:                                 # 못 보낸 것은 횟수에 넣지 않는다
                self.db.execute("DELETE FROM phone_codes WHERE id = ?", (cur.lastrowid,))
                self.db.commit()
            raise
        return {"resend_sec": self.c.resend_sec, "ttl_min": self.c.code_ttl_min}

    def check(self, phone: str, code: str) -> None:
        """인증번호가 맞는지 본다. 틀리면 SmsError. 한 번 맞으면 verified_ttl_min 동안은 같은 번호로 다시 통과한다(다른 칸을 고쳐 다시 낼 때)."""
        p, now = self._mobile(phone), self._clock()
        code = re.sub(r"\D", "", code or "")
        with self._lock:
            r = self.db.execute("SELECT id, code_mac, expires_ms, tries, verified_ms FROM phone_codes "
                                "WHERE phone_mac = ? AND used_ms IS NULL ORDER BY id DESC LIMIT 1", (self._key(p),)).fetchone()
            if r is None:
                raise SmsError("휴대폰 인증번호를 먼저 받아 주세요")
            rid, code_mac, expires, tries, verified = r
            ok = bool(code) and hmac.compare_digest(code_mac, self._code_mac(p, code))
            if verified:
                if ok and now - verified <= self.c.verified_ttl_min * 60_000:
                    return
                raise SmsError("인증한 지 오래됐거나 인증번호가 다릅니다. 인증번호를 다시 받아 주세요")
            if now > expires:
                raise SmsError("인증번호 시간이 지났습니다. 다시 받아 주세요")
            if tries >= self.c.max_tries:
                raise SmsError("여러 번 틀렸습니다. 인증번호를 다시 받아 주세요")
            if not ok:
                self.db.execute("UPDATE phone_codes SET tries = tries + 1 WHERE id = ?", (rid,))
                self.db.commit()
                raise SmsError("인증번호가 맞지 않습니다")
            self.db.execute("UPDATE phone_codes SET verified_ms = ? WHERE id = ?", (now, rid))
            self.db.commit()

    def consume(self, phone: str) -> None:
        """가입이 끝났다 → 이 번호의 인증번호는 다시 쓸 수 없다."""
        with self._lock:
            self.db.execute("UPDATE phone_codes SET used_ms = ? WHERE phone_mac = ? AND used_ms IS NULL", (self._clock(), self._key(self._norm(phone))))
            self.db.execute("DELETE FROM phone_codes WHERE created_ms < ?", (self._clock() - 30 * DAY_MS,))     # 오래된 기록은 지운다
            self.db.commit()
