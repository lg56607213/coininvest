"""시간 유틸. 저장은 UTC epoch millisecond, 표시는 KST."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000


def now_ms() -> int:
    return int(time.time() * 1000)


def floor_to(ts_ms: int, step_ms: int) -> int:
    return ts_ms - (ts_ms % step_ms)


def ceil_to(ts_ms: int, step_ms: int) -> int:
    r = ts_ms % step_ms
    return ts_ms if r == 0 else ts_ms + (step_ms - r)


def fmt_utc(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def fmt_kst(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=KST).strftime("%Y-%m-%d %H:%M KST")
