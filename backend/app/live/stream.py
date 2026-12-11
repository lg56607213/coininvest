"""Bybit V5 공개 WebSocket 연결 (category=linear). 인증·주문 없음.

공식 문서·실측(2026-12-11):
  - 연결당 args 문자열 21,000자 한도 → chunk_topics 로 연결을 나눈다
  - 20초마다 {"op":"ping"} 권장 → 앱 수준 ping 을 보낸다(프로토콜 ping 은 끈다)
  - 구독 요청 하나에 잘못된 토픽이 섞이면 그 요청 전체가 실패한다(실측)
    → 실패한 묶음은 반으로 나눠 재구독하고, 끝까지 실패한 토픽만 failed_topics 에 남긴다
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from websockets.asyncio.client import connect

from app.common.config import LiveCfg
from app.common.timeutil import now_ms

log = logging.getLogger("live.stream")

MessageHandler = Callable[[dict[str, Any], int], None]


def build_topics(symbols: list[str], prefixes: list[str]) -> list[str]:
    return [f"{p}.{s}" for s in symbols for p in prefixes]


def args_chars(topics: list[str]) -> int:
    """JSON 배열로 직렬화했을 때의 문자 수(따옴표·쉼표·괄호 포함)."""
    return len(json.dumps(topics, separators=(",", ":")))


def chunk_topics(topics: list[str], max_chars: int) -> list[list[str]]:
    """연결별 args 문자열 길이가 max_chars 를 넘지 않게 나눈다. 순서 유지."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    size = 2  # []
    for t in topics:
        add = len(t) + 3  # "t",
        if len(t) + 4 > max_chars:
            raise ValueError(f"topic too long: {t}")
        if cur and size + add > max_chars:
            chunks.append(cur)
            cur, size = [], 2
        cur.append(t)
        size += add
    if cur:
        chunks.append(cur)
    return chunks


def symbol_of(topic: str) -> str:
    return topic.rsplit(".", 1)[-1]


@dataclass
class ConnStats:
    conn_no: int
    topics: int
    connected: bool = False
    connects: int = 0
    disconnects: int = 0
    msgs: int = 0
    last_msg_ms: int = 0
    last_error: str = ""
    failed_topics: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"conn_no": self.conn_no, "topics": self.topics, "connected": self.connected,
                "connects": self.connects, "disconnects": self.disconnects, "msgs": self.msgs,
                "last_msg_ms": self.last_msg_ms, "last_error": self.last_error,
                "failed_topics": self.failed_topics[:20], "failed_count": len(self.failed_topics)}


class StreamConnection:
    """토픽 묶음 하나를 맡는 연결. 끊기면 지수 백오프로 재연결하고 다시 구독한다."""

    def __init__(self, conn_no: int, topics: list[str], cfg: LiveCfg, on_message: MessageHandler,
                 on_connect: Callable[[int, list[str]], None] | None = None,
                 connect_fn: Callable[..., Any] = connect):
        self.conn_no = conn_no
        self.topics = topics
        self.cfg = cfg
        self.on_message = on_message
        self.on_connect = on_connect
        self._connect = connect_fn
        self.stats = ConnStats(conn_no, len(topics))
        self._stop = False
        self._req_seq = 0
        self._pending: dict[str, list[str]] = {}

    def stop(self) -> None:
        self._stop = True

    async def run(self) -> None:
        delay = 1.0
        while not self._stop:
            try:
                async with self._connect(self.cfg.ws_url, ping_interval=None, open_timeout=20,
                                         close_timeout=5, max_size=2 ** 22) as ws:
                    self.stats.connected = True
                    self.stats.connects += 1
                    delay = 1.0
                    log.info("conn %d connected (%d topics)", self.conn_no, len(self.topics))
                    if self.on_connect:
                        self.on_connect(self.conn_no, self.topics)
                    self._pending.clear()
                    self.stats.failed_topics = []
                    await self._subscribe(ws, self.topics)
                    pinger = asyncio.create_task(self._pinger(ws))
                    try:
                        await self._recv_loop(ws)
                    finally:
                        pinger.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # 네트워크 오류·타임아웃·서버 종료 → 재연결
                self.stats.last_error = f"{type(e).__name__}: {e}"[:300]
                log.warning("conn %d error: %s", self.conn_no, self.stats.last_error)
            if self.stats.connected:
                self.stats.disconnects += 1
            self.stats.connected = False
            if self._stop:
                break
            await asyncio.sleep(delay * (1 + random.uniform(0, 0.3)))
            delay = min(delay * 2, self.cfg.reconnect_max_delay_sec)

    async def _subscribe(self, ws, topics: list[str]) -> None:
        batch = max(1, self.cfg.subscribe_batch)
        for i in range(0, len(topics), batch):
            await self._send_sub(ws, topics[i:i + batch])

    async def _send_sub(self, ws, topics: list[str]) -> None:
        self._req_seq += 1
        req_id = f"c{self.conn_no}-{self._req_seq}"
        self._pending[req_id] = topics
        await ws.send(json.dumps({"req_id": req_id, "op": "subscribe", "args": topics}))

    async def _pinger(self, ws) -> None:
        while True:
            await asyncio.sleep(self.cfg.ping_interval_sec)
            await ws.send(json.dumps({"op": "ping"}))

    async def _recv_loop(self, ws) -> None:
        while not self._stop:
            raw = await asyncio.wait_for(ws.recv(), self.cfg.recv_timeout_sec)
            recv = now_ms()
            self.stats.msgs += 1
            self.stats.last_msg_ms = recv
            msg = json.loads(raw)
            if "topic" in msg:
                self.on_message(msg, recv)
            elif msg.get("op") == "subscribe":
                await self._on_sub_ack(ws, msg)

    async def _on_sub_ack(self, ws, msg: dict) -> None:
        topics = self._pending.pop(msg.get("req_id", ""), None)
        if msg.get("success") or topics is None:
            return
        if len(topics) == 1:
            self.stats.failed_topics.append(topics[0])
            log.warning("conn %d subscribe failed: %s (%s)", self.conn_no, topics[0], msg.get("ret_msg"))
            return
        mid = len(topics) // 2
        await self._send_sub(ws, topics[:mid])
        await self._send_sub(ws, topics[mid:])
