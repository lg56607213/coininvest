"""지금 누구의 일을 하고 있는가(회원 구분).

로그인 미들웨어가 요청마다 넣고, 스레드로 넘어가는 작업(대기열)은 값을 들고 간다.
서버가 스스로 도는 감시는 회원마다 scope(uid) 안에서 돈다.

uid 0 = 대표 관리자. 잠금이 꺼진 PC(회원 구분 없음)와 회원제 이전의 기록도 모두 0 이다.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

ACTOR: ContextVar[dict | None] = ContextVar("actor", default=None)
PRIVATE_RULES = ("watch_", "advice_", "cond_")       # 회원 한 사람의 신호(추적·AI조언·조건). 나머지(레이더)는 모두가 같이 본다


def uid() -> int:
    a = ACTOR.get()
    return int(a.get("uid") or 0) if a else 0


def key_owner() -> str | None:
    """AI 사용료 키의 주인. None 이면 기본 키(대표 관리자)."""
    u = uid()
    return f"u{u}" if u else None


def private(rule: str) -> bool:
    return rule.startswith(PRIVATE_RULES)


@contextmanager
def scope(u: int):
    tok = ACTOR.set({"uid": int(u)})
    try:
        yield
    finally:
        ACTOR.reset(tok)
