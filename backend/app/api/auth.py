"""자체 비밀번호 잠금 (운영 서버용). 비밀번호 원문은 어디에도 저장하지 않는다.

- 환경변수 COIN_RADAR_PASSWORD_HASH(pbkdf2_sha256$반복$salt$hash)와 COIN_RADAR_SESSION_SECRET 가 있을 때만 켜진다.
  없으면(로컬 PC, 127.0.0.1) 잠금 없이 동작한다.
- 로그인하면 서명 쿠키를 session_days 동안 유지한다.
- 같은 IP 가 max_failures 번 틀리면 lockout_min 분 차단, 전체 실패가 global_max_failures_per_hour 를 넘으면 전체 차단.
해시 만들기: echo -n '<비밀번호>' | python -m app.api.auth hash
"""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import sys
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs

from app.common.config import AuthCfg

ENV_HASH = "COIN_RADAR_PASSWORD_HASH"
ENV_SECRET = "COIN_RADAR_SESSION_SECRET"
# 로그인 없이 열리는 경로: 로그인 화면과, 홈 화면 아이콘 설치에 필요한 파일(비밀 정보 없음)
OPEN_PATHS = {"/login", "/favicon.ico", "/manifest.webmanifest", "/sw.js"}
OPEN_PREFIXES = ("/static/icons/",)


def hash_password(pw: str, iterations: int = 300_000, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    d = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${d.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, it, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


@dataclass
class Auth:
    cfg: AuthCfg
    pw_hash: str | None
    secret: bytes | None
    clock: Callable[[], float] = time.time
    _fail: dict = field(default_factory=dict)        # ip -> (연속 실패 수, 차단 해제 시각)
    _global: list = field(default_factory=list)      # 최근 1시간 실패 시각

    @classmethod
    def from_env(cls, cfg: AuthCfg) -> "Auth":
        h, s = os.environ.get(ENV_HASH), os.environ.get(ENV_SECRET)
        return cls(cfg, h or None, s.encode() if s else None)

    @property
    def enabled(self) -> bool:
        return bool(self.pw_hash and self.secret)

    # ---- 세션 쿠키
    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        exp = int(self.clock()) + self.cfg.session_days * 86400
        return f"{exp}.{self._sign(str(exp))}"

    def valid(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        exp, sig = token.split(".", 1)
        return exp.isdigit() and hmac.compare_digest(sig, self._sign(exp)) and int(exp) > self.clock()

    # ---- 로그인 시도 제한
    def locked(self, ip: str) -> bool:
        now = self.clock()
        self._global = [t for t in self._global if now - t < 3600]
        if len(self._global) >= self.cfg.global_max_failures_per_hour:
            return True
        return self._fail.get(ip, (0, 0.0))[1] > now

    def attempt(self, ip: str, pw: str) -> bool:
        if self.locked(ip):
            return False
        if verify_password(pw, self.pw_hash):
            self._fail.pop(ip, None)
            return True
        now = self.clock()
        n = self._fail.get(ip, (0, 0.0))[0] + 1
        until = now + self.cfg.lockout_min * 60 if n >= self.cfg.max_failures else 0.0
        self._fail[ip] = (0 if until else n, until)
        self._global.append(now)
        return False


def _cookies(scope) -> dict[str, str]:
    for k, v in scope.get("headers", []):
        if k == b"cookie":
            out = {}
            for part in v.decode("latin-1").split(";"):
                if "=" in part:
                    a, b = part.strip().split("=", 1)
                    out[a] = b
            return out
    return {}


def client_ip(headers, fallback: str) -> str:
    return headers.get("cf-connecting-ip") or fallback


class AuthMiddleware:
    """순수 ASGI 미들웨어(SSE 스트림을 감싸지 않고 통과시킨다)."""

    def __init__(self, app, auth: Auth):
        self.app, self.auth = app, auth

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or not self.auth.enabled or scope["path"] in OPEN_PATHS
                or scope["path"].startswith(OPEN_PREFIXES)):
            return await self.app(scope, receive, send)
        if self.auth.valid(_cookies(scope).get(self.auth.cfg.cookie_name)):
            return await self.app(scope, receive, send)
        if scope["path"].startswith("/api/"):
            body = '{"detail":"로그인이 필요합니다"}'.encode()
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json; charset=utf-8")]})
        else:
            body = b""
            await send({"type": "http.response.start", "status": 303, "headers": [(b"location", b"/login")]})
        await send({"type": "http.response.body", "body": body})


def parse_form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}


def login_page(msg: str = "") -> str:
    m = f'<p class="err">{html.escape(msg)}</p>' if msg else ""
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Coin Radar · 로그인</title>
<meta name="theme-color" content="#151a21"><link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/static/icons/icon-192.png">
<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Coin Radar">
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1115;color:#e6e8ec;
font:16px/1.5 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif}}
form{{width:min(320px,88vw);display:grid;gap:12px}}
h1{{font-size:20px;margin:0 0 4px}}
input{{font:inherit;padding:12px;border-radius:8px;border:1px solid #2c313a;background:#171a20;color:inherit;
letter-spacing:.2em}}
button{{font:inherit;padding:12px;border:0;border-radius:8px;background:#3b82f6;color:#fff;cursor:pointer}}
.err{{color:#f87171;margin:0;font-size:14px}}
</style></head><body><form method="post" action="/login">
<h1>Coin Radar</h1>{m}
<input name="password" type="password" inputmode="numeric" autocomplete="current-password"
 placeholder="비밀번호" autofocus required>
<button type="submit">들어가기</button></form></body></html>"""


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args[:1] != ["hash"]:
        print("사용법: echo -n '<비밀번호>' | python -m app.api.auth hash", file=sys.stderr)
        return 2
    pw = sys.stdin.read()
    if not pw:
        print("비밀번호가 비어 있습니다", file=sys.stderr)
        return 1
    print(hash_password(pw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
