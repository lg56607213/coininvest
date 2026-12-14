"""지금 요청을 보낸 회원. 로그인 미들웨어가 요청마다 넣고, 스레드로 넘어가는 작업(대기열)은 값을 들고 간다.

None = 회원 구분 없음(로컬 PC처럼 잠금이 꺼진 경우, 또는 서버가 스스로 돌리는 작업).
"""
from __future__ import annotations

from contextvars import ContextVar

ACTOR: ContextVar[dict | None] = ContextVar("actor", default=None)


def key_owner() -> str | None:
    """AI 사용료 키의 주인. None 이면 기본 키(대표 관리자·서버 자체 작업)."""
    a = ACTOR.get()
    return a.get("key_owner") if a else None
