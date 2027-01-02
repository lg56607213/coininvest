"""로그인 잠금 (운영 서버용). 비밀번호 원문은 어디에도 저장하지 않는다.

회원 계정(app.api.accounts)이 붙으면 아이디+비밀번호로 로그인하고, 쿠키에 회원 번호를 담는다.
처음 켤 때 환경변수의 기존 사이트 비밀번호(해시)가 관리자 계정의 비밀번호가 된다.

- 환경변수 COIN_RADAR_PASSWORD_HASH(pbkdf2_sha256$반복$salt$hash)와 COIN_RADAR_SESSION_SECRET 가 있을 때만 켜진다.
  없으면(로컬 PC, 127.0.0.1) 잠금 없이 동작한다.
- 로그인하면 서명 쿠키를 session_days 동안 유지한다. 비밀번호를 바꾸거나 정지되면 그 회원의 쿠키는 모두 무효가 된다.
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
from urllib.parse import parse_qs, quote

from app.common.actor import ACTOR
from app.common.config import AuthCfg, SiteCfg

ENV_HASH = "COIN_RADAR_PASSWORD_HASH"
ENV_SECRET = "COIN_RADAR_SESSION_SECRET"
ENV_ADMIN = "COIN_RADAR_ADMIN_ID"
ENV_TOOL = "COIN_RADAR_TOOL_TOKEN"            # 운영자 도구 주소(/api/tool/…)의 비밀값. 서버 환경 파일에만 둔다. 없으면 그 주소는 닫혀 있다
# 로그인 없이 열리는 경로: 로그인·가입·찾기 화면과, 홈 화면 아이콘 설치에 필요한 파일(비밀 정보 없음)
OPEN_PATHS = {"/login", "/signup", "/signup/code", "/signup/phone", "/find", "/logout", "/favicon.ico", "/manifest.webmanifest", "/sw.js",
              "/terms", "/privacy", "/refund",              # 약관·방침은 누구나 본다
              "/robots.txt", "/sitemap.xml",                # 검색로봇이 읽는 파일
              "/about",                                    # 운영 회사 안내
              "/quiz", "/api/quiz",                        # 차트 퀴즈(누구나)와 점수 세기
              "/learn",                                    # 기법 이야기(공부 글, 누구나)
              "/guide",                                    # 더 잘 이용하기(AI에게 묻는 법, 누구나)
              "/records",                                  # 회원 기록(끝난 것만, 별명으로)
              "/intro",                                    # 서비스 소개(로그인하지 않은 방문자가 / 에 오면 같은 화면을 본다)
              "/api/tool/paper", "/api/tool/paper/place", "/api/tool/paper/accounts", "/api/tool/paper/requests", "/api/tool/paper/share", "/api/tool/paper/signals",   # 운영자 도구(모의 투자 장부). 같은 비밀값을 확인한다
              "/api/tool/scan-pack",                       # 운영자 도구(종목 훑기 자료). 로그인 대신 서버 환경의 비밀값(ENV_TOOL)을 확인한다
              "/api/billing/notify"}                        # 결제 서버가 "이 주문을 확인하라"고 알리는 주소(확인 없이는 아무것도 주지 않는다)
# 이용 기간이 끝난 회원에게도 열리는 경로: 결제 화면과 그 화면이 쓰는 것, 내 계정
FREE_PATHS = {"/subscribe", "/api/me", "/api/me/password", "/api/notices"}
FREE_PREFIXES = ("/api/billing", "/api/club/", "/static/")
FOOTER = ""
AGREE_SOCIAL = '<p class="dim" style="margin-top:10px">{names}로 시작하면 <a href="/terms">이용약관</a>과 <a href="/privacy">개인정보처리방침</a>에 동의한 것으로 봅니다.</p>'                                                 # 서버 화면 아래 사업자 정보(app.api.pages.footer 가 채운다)
ADMIN_PREFIXES = ("/admin", "/api/admin/")
OPEN_PREFIXES = ("/static/icons/", "/auth/", "/learn/")           # /auth/ = 간편 로그인 시작·돌아오는 주소
# 홈페이지 주소(site.home_hosts)에서도 그대로 여는 경로. 나머지 화면은 이용 화면 주소(site.app_url)로 보낸다.
# /auth/ = 구글·카카오에 등록한 돌아오는 주소, /api/ = 결제 서버 통보와 관리자 화면이 쓰는 주소, /admin = 관리자 페이지
HOME_PATHS = {"/", "/intro", "/about", "/robots.txt", "/sitemap.xml", "/learn", "/quiz", "/guide", "/records", "/terms", "/privacy", "/refund", "/favicon.ico", "/manifest.webmanifest", "/sw.js", "/admin"}
HOME_PREFIXES = ("/static/", "/api/", "/auth/", "/learn/")


def host_of(headers) -> str:
    """요청의 Host(소문자, 포트 없이). headers 는 ASGI scope 의 목록이거나 dict 같은 것."""
    if isinstance(headers, (list, tuple)):
        v = next((v.decode("latin-1") for k, v in headers if k == b"host"), "")
    else:
        v = headers.get("host", "")
    return v.split(":")[0].strip().lower()


def safe_next(v: str | None) -> str:
    """로그인 뒤 돌아갈 경로. 이 사이트 안의 경로만 받는다(다른 사이트로 보내는 주소는 버린다)."""
    v = (v or "").strip()
    return v if v.startswith("/") and not v.startswith(("//", "/\\")) and "\n" not in v and "\r" not in v and len(v) <= 200 else "/"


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
    accounts: object | None = None                   # app.api.accounts.Accounts (없으면 비밀번호 하나로 잠그는 옛 방식)
    billing: object | None = None                    # app.api.billing.Billing (있으면 이용 기간이 끝난 회원을 결제 화면으로 보낸다)
    site: SiteCfg = field(default_factory=SiteCfg)   # 홈페이지 주소와 이용 화면 주소 나누기
    _fail: dict = field(default_factory=dict)        # ip -> (연속 실패 수, 차단 해제 시각)
    _global: list = field(default_factory=list)      # 최근 1시간 실패 시각

    @classmethod
    def from_env(cls, cfg: AuthCfg) -> "Auth":
        h, s = os.environ.get(ENV_HASH), os.environ.get(ENV_SECRET)
        return cls(cfg, h or None, s.encode() if s else None)

    @property
    def enabled(self) -> bool:
        return bool(self.pw_hash and self.secret)

    # ---- 주소 나누기
    def is_home(self, host: str) -> bool:
        return bool(self.site.app_url) and host in self.site.home_hosts

    def is_app(self, host: str) -> bool:
        return bool(self.site.app_url) and host == self.site.app_url.split("://")[-1].split("/")[0].lower()

    def app_prefix(self, host: str) -> str:
        """홈페이지 주소에서 이용 화면으로 보낼 때 앞에 붙일 주소. 이미 이용 화면 주소(또는 로컬)이면 빈 문자열."""
        return self.site.app_url.rstrip("/") if self.is_home(host) else ""

    def cookie_domain(self, host: str) -> str | None:
        d = self.site.cookie_domain
        return d if d and (host == d.lstrip(".") or host.endswith("." + d.lstrip("."))) else None

    # ---- 세션 쿠키
    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, uid: int = 0, sver: int = 0) -> str:
        exp = int(self.clock()) + self.cfg.session_days * 86400
        payload = f"{uid}.{sver}.{exp}"
        return f"{payload}.{self._sign(payload)}"

    def parse(self, token: str | None) -> tuple[int, int] | None:
        """(회원 번호, 로그인 판) 또는 None. 서명이 틀리거나 기한이 지났으면 None."""
        parts = (token or "").split(".")
        if len(parts) != 4 or not all(x.isdigit() for x in parts[:3]):
            return None
        uid, sver, exp, sig = parts
        if not hmac.compare_digest(sig, self._sign(f"{uid}.{sver}.{exp}")) or int(exp) <= self.clock():
            return None
        return int(uid), int(sver)

    def valid(self, token: str | None) -> bool:
        return self.parse(token) is not None

    def user(self, token: str | None) -> dict | None:
        """쿠키의 주인. 계정이 없거나 정지 상태이거나, 비밀번호를 바꾼 뒤의 옛 쿠키면 None."""
        got = self.parse(token)
        if got is None or self.accounts is None:
            return None
        u = self.accounts.get(got[0])
        return u if u and u["status"] == "active" and u["sver"] == got[1] else None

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
        return self.note(ip, verify_password(pw, self.pw_hash))

    def attempt_user(self, ip: str, username: str, pw: str) -> tuple[dict | None, str]:
        if self.locked(ip):
            return None, "잠시 후 다시 시도하세요 (여러 번 틀려 잠김)"
        u, msg = self.accounts.login(username, pw)
        self.note(ip, u is not None or msg != self.accounts.BAD)      # 비밀번호가 맞았으면(정지 등) 틀린 횟수로 세지 않는다
        return u, msg

    def note(self, ip: str, ok: bool) -> bool:
        """시도 결과를 적는다(로그인·아이디 찾기·재설정 요청 공통). 틀린 횟수가 쌓이면 잠근다."""
        if ok:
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
        if scope["type"] != "http" or not self.auth.enabled:
            return await self.app(scope, receive, send)
        path, host = scope["path"], host_of(scope.get("headers", []))
        home, app_url = self.auth.is_home(host), self.auth.site.app_url.rstrip("/")
        if home and path not in HOME_PATHS and not path.startswith(HOME_PREFIXES) and scope.get("method") in ("GET", "HEAD"):
            q = scope.get("query_string", b"").decode("latin-1")      # 홈페이지 주소로 온 이용 화면 요청은 이용 화면 주소로
            return await self._redirect(send, f"{app_url}{path}" + (f"?{q}" if q else ""))
        if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
            return await self.app(scope, receive, send)
        if home and path == "/":                    # 홈페이지 주소의 첫 화면은 로그인했어도 소개 화면(server.index)
            scope.setdefault("state", {})["guest"] = True
            return await self.app(scope, receive, send)
        token = _cookies(scope).get(self.auth.cfg.cookie_name)
        if self.auth.accounts is None:
            if self.auth.valid(token):
                return await self.app(scope, receive, send)
        elif (user := self.auth.user(token)) is not None:
            if scope["path"].startswith(ADMIN_PREFIXES) and user["role"] != "admin":
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json; charset=utf-8")]})
                return await send({"type": "http.response.body", "body": '{"detail":"관리자만 볼 수 있습니다"}'.encode()})
            path, bill = scope["path"], self.auth.billing
            if (bill is not None and path not in FREE_PATHS and not path.startswith(FREE_PREFIXES) and not bill.entitled(user)):
                if path.startswith("/api/"):
                    await send({"type": "http.response.start", "status": 402,
                                "headers": [(b"content-type", b"application/json; charset=utf-8")]})
                    return await send({"type": "http.response.body",
                                       "body": '{"detail":"이용 기간이 끝났습니다. 이용권을 결제해 주세요","subscribe":"/subscribe"}'.encode()})
                await send({"type": "http.response.start", "status": 303, "headers": [(b"location", b"/subscribe")]})
                return await send({"type": "http.response.body", "body": b""})
            scope.setdefault("state", {})["user"] = user
            if not path.startswith("/static/"):
                self.auth.accounts.touch(user["id"])        # 마지막 접속 시각(몇 분에 한 번만 적는다)
            tok = ACTOR.set(user)
            try:
                return await self.app(scope, receive, send)
            finally:
                ACTOR.reset(tok)
        if path == "/" and not self.auth.is_app(host):   # 로그인 전 첫 화면은 서비스 소개(server.index 가 guest 를 보고 고른다)
            scope.setdefault("state", {})["guest"] = True
            return await self.app(scope, receive, send)
        if path.startswith("/api/"):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json; charset=utf-8")]})
            return await send({"type": "http.response.body", "body": '{"detail":"로그인이 필요합니다"}'.encode()})
        nxt = "" if path == "/" else "?next=" + quote(path, safe="/")     # 로그인한 뒤 가려던 화면으로 돌아온다
        await self._redirect(send, f"{app_url if home else ''}/login{nxt}")

    @staticmethod
    async def _redirect(send, location: str) -> None:
        await send({"type": "http.response.start", "status": 303, "headers": [(b"location", location.encode("latin-1"))]})
        await send({"type": "http.response.body", "body": b""})


def parse_form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}


_CSS = """
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f1115;color:#e6e8ec;
font:16px/1.5 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif}
main{width:min(340px,88vw);padding:24px 0}
form{display:grid;gap:10px;margin:0 0 22px}
h1{font-size:20px;margin:0 0 14px}h2{font-size:15px;margin:0 0 2px;color:#aab2c0}
label{font-size:13px;color:#aab2c0;display:grid;gap:4px}
input{font:inherit;padding:11px 12px;border-radius:8px;border:1px solid #2c313a;background:#171a20;color:inherit}
button{font:inherit;padding:12px;border:0;border-radius:8px;background:#3b82f6;color:#fff;cursor:pointer}
a{color:#7fb0ff;text-decoration:none}.links{display:flex;gap:16px;font-size:14px;flex-wrap:wrap}
.err{color:#f87171;margin:0 0 10px;font-size:14px}.ok{color:#4ade80;margin:0 0 10px;font-size:14px}
.dim{color:#8b93a1;font-size:13px;margin:0 0 12px}
main.wide{width:min(720px,92vw)}
label.agree{display:flex;gap:8px;align-items:flex-start;font-size:13px;color:#c5cbd6;margin:4px 0 12px}label.agree input{width:auto;margin:2px 0 0}
label.agree a,.doc a,footer a{color:#7cb7ff}
.doc h2{font-size:16px;margin:22px 0 6px;color:#e6e8ec}.doc p,.doc li{font-size:14px;color:#c5cbd6}.doc ul{padding-left:18px;margin:6px 0}
.doc table{border-collapse:collapse;width:100%;font-size:13px;color:#c5cbd6}.doc th,.doc td{border:1px solid #2c313a;padding:6px 8px;text-align:left;vertical-align:top}
footer{margin-top:28px;padding-top:14px;border-top:1px solid #2c313a;font-size:12px;color:#8b93a1}footer p{margin:0 0 6px}
.card{border:1px solid #2c313a;border-radius:10px;padding:14px;margin:0 0 14px}.card h2{margin:0 0 8px}
.big{font-size:18px;margin:0 0 6px}.big.err{color:#f87171}
.grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(92px,1fr));gap:8px}.card button{width:100%;font-size:14px}
button.ghost{background:#171a20;border:1px solid #2c313a;color:#aab2c0}
.row{display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-bottom:1px solid #20242b}
.social{display:grid;gap:10px;margin:0 0 22px}
.pv{display:flex;gap:8px}.pv input{flex:1;min-width:0}.pv button{white-space:nowrap;padding:11px 12px}.pv button:disabled{opacity:.6;cursor:default}
.social a{display:block;text-align:center;padding:12px;border-radius:8px;font-weight:600}
.social .google{background:#fff;color:#1f1f1f}.social .kakao{background:#fee500;color:#191919}
.or{display:flex;align-items:center;gap:10px;color:#8b93a1;font-size:13px;margin:0 0 14px}
.or::before,.or::after{content:"";flex:1;border-top:1px solid #2c313a}
"""


def _page(title: str, body: str, wide: bool = False, canonical: str = "") -> str:
    """canonical 이 있는 화면(약관 등)만 검색에 나오게 한다. 로그인 · 가입 · 결제 화면은 검색에서 뺀다."""
    seo = f'<link rel="canonical" href="{html.escape(canonical)}">' if canonical else '<meta name="robots" content="noindex">'
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} | 코인인베스트</title>{seo}
<meta name="theme-color" content="#151a21"><link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/static/icons/icon-192.png">
<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="코인인베스트">
<style>{_CSS}</style></head><body><main{' class="wide"' if wide else ''}>{body}{FOOTER}</main></body></html>"""


def _msg(msg: str, ok: bool = False) -> str:
    return f'<p class="{"ok" if ok else "err"}">{html.escape(msg)}</p>' if msg else ""


def _val(form: dict | None, k: str) -> str:
    return html.escape((form or {}).get(k, ""), quote=True)


def _social(social, verb: str) -> str:
    """간편 로그인 버튼. social = [(제공자 id, 화면 이름)] — 앱 키가 등록된 제공자만 넘어온다."""
    if not social:
        return ""
    links = "".join(f'<a class="{html.escape(p)}" href="/auth/{html.escape(p)}">{html.escape(n)}로 {verb}</a>' for p, n in social)
    return f'<p class="or">또는</p><div class="social">{links}</div>'


def _agree_social(social) -> str:
    """동의 안내에는 지금 켜져 있는 간편 로그인만 적는다(버튼이 없는 제공자를 적지 않는다)."""
    return AGREE_SOCIAL.format(names=html.escape("·".join(n for _, n in social))) if social else ""


def login_page(msg: str = "", accounts: bool = False, ok: bool = False, form: dict | None = None, social=(), next: str = "") -> str:
    nxt = f'<input type="hidden" name="next" value="{html.escape(safe_next(next), quote=True)}">' if next and safe_next(next) != "/" else ""
    if not accounts:                                       # 계정 없이 비밀번호 하나로 잠그는 옛 방식
        return _page("로그인", f"""<form method="post" action="/login"><h1>코인인베스트</h1>{_msg(msg)}
<input name="password" type="password" autocomplete="current-password" placeholder="비밀번호" autofocus required>
<button type="submit">들어가기</button></form>""")
    return _page("로그인", f"""<h1>코인인베스트</h1>{_msg(msg, ok)}<form method="post" action="/login">
{nxt}<label>아이디<input name="username" autocomplete="username" autocapitalize="none" value="{_val(form, 'username')}" autofocus required></label>
<label>비밀번호<input name="password" type="password" autocomplete="current-password" required></label>
<button type="submit">로그인</button></form>{_social(social, "로그인")}
<p class="links"><a href="/signup">회원가입</a><a href="/find">아이디·비밀번호 찾기</a><a href="/intro">홈페이지</a></p>""")


def _phone_fields(form: dict | None, verify: bool) -> str:
    """휴대폰 번호 칸. verify = 문자 인증이 켜져 있다 → [인증번호 받기]와 인증번호 칸이 붙는다."""
    phone = f'<input name="phone" id="phone" type="tel" inputmode="numeric" autocomplete="tel" value="{_val(form, "phone")}" required>'
    if not verify:
        return f"<label>휴대폰 번호{phone}</label>"
    return f"""<label>휴대폰 번호<span class="pv">{phone}<button type="button" id="sendCode" class="ghost">인증번호 받기</button></span></label>
<p class="dim" id="codeMsg" hidden></p>
<label>인증번호<input name="code" id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="8" value="{_val(form, "code")}" required></label>
<script>
(() => {{
  const b = document.getElementById("sendCode"), m = document.getElementById("codeMsg");
  let left = 0, timer = null;
  const tick = () => {{ b.disabled = left > 0; b.textContent = left > 0 ? `다시 받기 (${{left}}초)` : "인증번호 받기"; if (left <= 0) clearInterval(timer); left--; }};
  b.addEventListener("click", async () => {{
    b.disabled = true; m.hidden = false; m.className = "dim"; m.textContent = "보내는 중…";
    try {{
      const r = await fetch("/signup/code", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ phone: document.getElementById("phone").value }}) }});
      const d = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(d.detail || "문자를 보내지 못했습니다");
      m.className = "ok"; m.textContent = `문자로 인증번호를 보냈습니다. ${{d.ttl_min}}분 안에 입력해 주세요.`;
      left = d.resend_sec; clearInterval(timer); tick(); timer = setInterval(tick, 1000); document.getElementById("code").focus();
    }} catch (e) {{ m.className = "err"; m.textContent = e.message; b.disabled = false; }}
  }});
}})();
</script>"""


def signup_page(msg: str = "", form: dict | None = None, social=(), verify: bool = False) -> str:
    why = ("이름과 휴대폰 번호는 본인 확인(가입 때 문자 인증, 아이디·비밀번호 찾기)에만 씁니다(번호는 끝 4자리만 남깁니다)." if verify
           else "이름과 휴대폰 번호는 아이디·비밀번호를 찾을 때 본인 확인에만 씁니다(번호는 끝 4자리만 남깁니다).")
    return _page("회원가입", f"""<h1>회원가입</h1>{_msg(msg)}
<p class="dim">가입하면 바로 쓸 수 있습니다. {why}</p>
<form method="post" action="/signup">
<label>아이디 (영문 소문자·숫자)<input name="username" autocomplete="username" autocapitalize="none" value="{_val(form, 'username')}" required></label>
<label>비밀번호<input name="password" type="password" autocomplete="new-password" required></label>
<label>비밀번호 확인<input name="password2" type="password" autocomplete="new-password" required></label>
<label>이름<input name="name" autocomplete="name" value="{_val(form, 'name')}" required></label>
{_phone_fields(form, verify)}
<label class="agree"><input type="checkbox" name="agree" value="1" required{' checked' if _val(form, 'agree') else ''}> <span>(필수) <a href="/terms" target="_blank">이용약관</a>과 <a href="/privacy" target="_blank">개인정보처리방침</a>에 동의하며 만 14세 이상입니다</span></label>
<button type="submit">가입하기</button></form>{_social(social, "시작하기")}{_agree_social(social)}
<p class="links"><a href="/login">로그인 화면으로</a></p>""")


def phone_page(label: str, msg: str = "", form: dict | None = None) -> str:
    """간편 로그인으로 처음 들어온 사람: 휴대폰 문자 인증을 마치면 가입이 끝난다."""
    return _page("휴대폰 인증", f"""<h1>휴대폰 인증</h1>{_msg(msg)}
<p class="dim">{html.escape(label)} 계정을 확인했습니다. 휴대폰 문자 인증을 마치면 가입이 끝나고 바로 쓸 수 있습니다. 번호는 본인 확인에만 쓰며 끝 4자리만 남깁니다.</p>
<form method="post" action="/signup/phone">
{_phone_fields(form, True)}
<button type="submit">인증하고 시작하기</button></form>
<p class="links"><a href="/login">로그인 화면으로</a></p>""")


def find_page(msg: str = "", ok: bool = False, form: dict | None = None) -> str:
    return _page("아이디·비밀번호 찾기", f"""<h1>아이디·비밀번호 찾기</h1>{_msg(msg, ok)}
<form method="post" action="/find"><h2>아이디 찾기</h2><input type="hidden" name="what" value="id">
<label>이름<input name="name" autocomplete="name" value="{_val(form, 'name')}" required></label>
<label>휴대폰 번호<input name="phone" type="tel" inputmode="numeric" autocomplete="tel" value="{_val(form, 'phone')}" required></label>
<button type="submit">아이디 찾기</button></form>
<form method="post" action="/find"><h2>비밀번호 다시 정하기</h2><input type="hidden" name="what" value="pw">
<p class="dim">가입 때 적은 정보가 맞으면 요청이 관리자에게 가고, 관리자가 승인한 뒤부터 새 비밀번호로 로그인됩니다.</p>
<label>아이디<input name="username" autocomplete="username" autocapitalize="none" value="{_val(form, 'username')}" required></label>
<label>이름<input name="name" autocomplete="name" value="{_val(form, 'name')}" required></label>
<label>휴대폰 번호<input name="phone" type="tel" inputmode="numeric" autocomplete="tel" value="{_val(form, 'phone')}" required></label>
<label>새 비밀번호<input name="password" type="password" autocomplete="new-password" required></label>
<label>새 비밀번호 확인<input name="password2" type="password" autocomplete="new-password" required></label>
<button type="submit">재설정 요청</button></form>
<p class="links"><a href="/login">로그인 화면으로</a></p>""")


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
