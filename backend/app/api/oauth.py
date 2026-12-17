"""간편 로그인(구글·카카오). 표준 OAuth 2.0 인가 코드 방식만 쓴다(추가 라이브러리 없음).

- 앱 키는 서버 환경변수에만 둔다. 없는 제공자는 꺼져 있고 로그인 화면에 버튼도 나오지 않는다.
    COIN_RADAR_GOOGLE_CLIENT_ID / COIN_RADAR_GOOGLE_CLIENT_SECRET
    COIN_RADAR_KAKAO_CLIENT_ID(REST API 키) / COIN_RADAR_KAKAO_CLIENT_SECRET(카카오 콘솔에서 켰을 때만)
    COIN_RADAR_PUBLIC_URL(예: https://www.coininvest.co.kr) — 돌아올 주소의 앞부분. 없으면 요청 주소에서 만든다
- 받아 오는 것은 제공자의 회원 고유 번호와 이름(별명)뿐이다. 메일·전화번호·친구 목록은 요청하지 않고, 받은 토큰도 저장하지 않는다.
- 돌아올 주소(각 콘솔에 등록): <PUBLIC_URL>/auth/google/callback, <PUBLIC_URL>/auth/kakao/callback
"""
from __future__ import annotations

import os
from urllib.parse import urlencode

import httpx

ENV_PUBLIC_URL = "COIN_RADAR_PUBLIC_URL"
PROVIDERS = {
    "google": {"label": "구글", "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
               "token": "https://oauth2.googleapis.com/token", "userinfo": "https://openidconnect.googleapis.com/v1/userinfo",
               "scope": "openid profile", "secret_required": True},
    # 카카오는 동의 항목을 콘솔에서 정하므로 scope 를 보내지 않는다(별명 동의가 없어도 로그인은 된다)
    "kakao": {"label": "카카오", "authorize": "https://kauth.kakao.com/oauth/authorize",
              "token": "https://kauth.kakao.com/oauth/token", "userinfo": "https://kapi.kakao.com/v2/user/me",
              "scope": "", "secret_required": False},
}


class OAuthError(Exception):
    """화면에 그대로 보여 줄 수 있는 한국어 안내."""


class OAuth:
    def __init__(self, timeout_sec: float, env: dict | None = None):
        env = os.environ if env is None else env
        self.timeout = timeout_sec
        self.public_url = (env.get(ENV_PUBLIC_URL) or "").rstrip("/")
        self._keys: dict[str, tuple[str, str]] = {}
        for p, spec in PROVIDERS.items():
            cid = (env.get(f"COIN_RADAR_{p.upper()}_CLIENT_ID") or "").strip()
            sec = (env.get(f"COIN_RADAR_{p.upper()}_CLIENT_SECRET") or "").strip()
            if cid and (sec or not spec["secret_required"]):
                self._keys[p] = (cid, sec)

    def providers(self) -> list[tuple[str, str]]:
        """켜진 제공자 [(id, 화면 이름)]."""
        return [(p, PROVIDERS[p]["label"]) for p in PROVIDERS if p in self._keys]

    def enabled(self, provider: str) -> bool:
        return provider in self._keys

    def authorize_url(self, provider: str, redirect_uri: str, state: str) -> str:
        spec, (cid, _) = PROVIDERS[provider], self._keys[provider]
        q = {"response_type": "code", "client_id": cid, "redirect_uri": redirect_uri, "state": state}
        if spec["scope"]:
            q["scope"] = spec["scope"]
        return f"{spec['authorize']}?{urlencode(q)}"

    async def identity(self, provider: str, code: str, redirect_uri: str) -> tuple[str, str]:
        """인가 코드 → (제공자의 회원 고유 번호, 이름). 토큰은 이 함수 밖으로 나가지 않는다."""
        spec, (cid, sec) = PROVIDERS[provider], self._keys[provider]
        form = {"grant_type": "authorization_code", "client_id": cid, "redirect_uri": redirect_uri, "code": code}
        if sec:
            form["client_secret"] = sec
        fail = OAuthError(f"{spec['label']} 로그인을 확인하지 못했습니다. 다시 시도해 주세요")
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as http:
                r = await http.post(spec["token"], data=form)
                token = r.json().get("access_token") if r.status_code == 200 else None
                if not token:
                    raise fail
                r = await http.get(spec["userinfo"], headers={"Authorization": f"Bearer {token}"})
                if r.status_code != 200:
                    raise fail
                me = r.json()
        except (httpx.HTTPError, ValueError):
            raise fail from None
        return parse_identity(provider, me)


def parse_identity(provider: str, me: dict) -> tuple[str, str]:
    if provider == "google":
        sub, name = me.get("sub"), me.get("name") or me.get("given_name") or ""
    else:
        acct = me.get("kakao_account") or {}
        sub = me.get("id")
        name = (acct.get("profile") or {}).get("nickname") or (me.get("properties") or {}).get("nickname") or ""
    if sub in (None, ""):
        raise OAuthError(f"{PROVIDERS[provider]['label']} 로그인 정보를 받지 못했습니다")
    return str(sub), str(name)
