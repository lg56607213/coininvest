"""공개 REST 호출용 HTTP 클라이언트: 전역 호출 제한 + 지수 백오프/jitter 재시도.

인증 키를 받지 않는다. GET 공개 시장 데이터 전용.
"""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Callable

import httpx

from app.common.config import ApiCfg

log = logging.getLogger(__name__)


class RateLimitBanned(RuntimeError):
    """HTTP 403 (access too frequent): IP 차단. 작업 전체를 멈춰야 한다."""


class ApiError(RuntimeError):
    def __init__(self, ret_code: int, msg: str, path: str):
        super().__init__(f"{path} retCode={ret_code} {msg}")
        self.ret_code = ret_code


class RateLimiter:
    """스레드 안전 최소 간격 리미터 (초당 max_rps회)."""

    def __init__(self, max_rps: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._interval = 1.0 / max_rps
        self._next = 0.0
        self._lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            wait = self._next - now
            self._next = max(now, self._next) + self._interval
        if wait > 0:
            self._sleep(wait)


class PublicHttpClient:
    def __init__(self, cfg: ApiCfg, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg = cfg
        self._sleep = sleep
        self._limiter = RateLimiter(cfg.max_requests_per_sec, sleep=sleep)
        self._client = httpx.Client(base_url=cfg.base_url, timeout=cfg.timeout_sec,
                                    transport=transport,
                                    headers={"User-Agent": "coin-radar-lab/0.1"})
        self.request_count = 0
        self.retry_count = 0
        self._count_lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int) -> float:
        r = self.cfg.retry
        base = min(r.max_delay_sec, r.base_delay_sec * (2 ** (attempt - 1)))
        return base * (1 + random.uniform(-r.jitter_ratio, r.jitter_ratio))

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        """성공 시 JSON 전체(result, time 포함) 반환. 실패 시 예외."""
        attempts = self.cfg.retry.max_attempts
        last_err: Exception | None = None
        for attempt in range(1, attempts + 1):
            self._limiter.acquire()
            with self._count_lock:
                self.request_count += 1
            try:
                resp = self._client.get(path, params=params)
            except httpx.TransportError as e:
                last_err = e
                log.warning("network error %s %s (attempt %d): %s", path, params.get("symbol"), attempt, e)
            else:
                if resp.status_code == 403:
                    raise RateLimitBanned(f"HTTP 403 on {path}: {resp.text[:200]}")
                if resp.status_code >= 500 or resp.status_code == 429:
                    last_err = RuntimeError(f"HTTP {resp.status_code} on {path}")
                    log.warning("%s (attempt %d)", last_err, attempt)
                elif resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code} on {path}: {resp.text[:200]}")
                else:
                    body = resp.json()
                    code = int(body.get("retCode", -1))
                    if code == 0:
                        return body
                    if code in self.cfg.retryable_ret_codes:
                        last_err = ApiError(code, body.get("retMsg", ""), path)
                        log.warning("%s (attempt %d)", last_err, attempt)
                    else:
                        raise ApiError(code, body.get("retMsg", ""), path)
            if attempt < attempts:
                with self._count_lock:
                    self.retry_count += 1
                self._sleep(self._backoff(attempt))
        raise RuntimeError(f"retries exhausted for {path} {params}: {last_err}")
