"""주문 화면의 실시간 통로: 호가(공개 웹소켓)와 내 계정 변동(개인 웹소켓)을 받아 화면으로 흘려 준다.

2026-12-23 사용자 지시 "바이비트 주문이나 변동은 실시간으로 진행되야되는데". 화면이 열려 있는 동안만 붙고, 닫으면 끊는다.

- 호가: orderbook.{depth}.{symbol} 의 snapshot 으로 새로 깔고 delta 로 고친다(수량 0 = 그 가격 삭제).
- 계정: 개인 통로의 order·position·execution·wallet 소식이 오면 곧바로 계좌(잔고·포지션·걸린 주문)를 다시 읽어 보낸다.
  소식의 내용을 이어 붙여 상태를 꾸미지 않는다 — 화면에 보이는 값은 언제나 거래소에 방금 물어본 값이다.
- 이 모듈은 거래소에 인증·구독·핑만 보낸다. 주문은 보내지 않는다.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import socket
import time
from typing import AsyncIterator, Callable

from websockets.asyncio.client import connect

log = logging.getLogger("live.feed")
PRIVATE_TOPICS = ["order", "position", "execution", "wallet"]


def auth_message(api_key: str, api_secret: str, now_ms: int, ttl_ms: int) -> dict:
    """개인 통로 인증: 'GET/realtime' + 만료 시각을 비밀값으로 서명한다."""
    expires = now_ms + ttl_ms
    sign = hmac.new(api_secret.encode(), f"GET/realtime{expires}".encode(), hashlib.sha256).hexdigest()
    return {"op": "auth", "args": [api_key, expires, sign]}


class Book:
    """한 종목의 호가. 가격(문자열) → 수량."""

    def __init__(self, symbol: str):
        self.symbol, self.bids, self.asks, self.ts, self.ready = symbol, {}, {}, None, False

    def apply(self, msg: dict) -> bool:
        d = msg.get("data") or {}
        if d.get("s") != self.symbol:
            return False
        if msg.get("type") == "snapshot" or d.get("u") == 1:      # u == 1: 거래소가 다시 깔아 주는 전체 자료
            self.bids, self.asks, self.ready = {}, {}, True
        elif not self.ready:
            return False                                          # 처음 깔리기 전의 고침은 버린다
        for side, rows in ((self.bids, d.get("b")), (self.asks, d.get("a"))):
            for p, q in rows or []:
                if float(q) == 0:
                    side.pop(p, None)
                else:
                    side[p] = q
        self.ts = msg.get("ts")
        return True

    def view(self, depth: int) -> dict:
        bids = sorted(((float(p), float(q)) for p, q in self.bids.items()), reverse=True)[:depth]
        asks = sorted((float(p), float(q)) for p, q in self.asks.items())[:depth]
        return {"symbol": self.symbol, "ts": self.ts, "bids": [list(x) for x in bids], "asks": [list(x) for x in asks]}


class TradeFeed:
    def __init__(self, cfg, public_url: str, connect_fn: Callable = connect, now_ms: Callable[[], int] | None = None):
        self.c, self.public_url, self._connect = cfg, public_url, connect_fn
        self._now = now_ms or (lambda: int(time.time() * 1000))

    async def _socket(self, url: str, hello: Callable, on_msg: Callable[[dict], None], state: dict, name: str) -> None:
        """붙고 → hello(인증·구독) → 받는 대로 on_msg. 끊기면 다시 붙는다. state[name] 에 붙어 있는지 적는다."""
        delay = 1.0
        while True:
            try:
                # IPv4 로만 붙는다: 키를 서버의 IPv4 주소에 묶으므로 IPv6 로 붙으면 개인 통로 인증이 거절된다
                async with self._connect(url, ping_interval=None, open_timeout=15, close_timeout=3, family=socket.AF_INET) as ws:
                    await hello(ws)
                    state[name], delay = True, 1.0
                    state["touch"].set()
                    last_ping = time.monotonic()
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), self.c.ws_ping_sec)
                        except TimeoutError:
                            raw = None
                        if time.monotonic() - last_ping >= self.c.ws_ping_sec:
                            await ws.send(json.dumps({"op": "ping"}))
                            last_ping = time.monotonic()
                        if raw is not None:
                            on_msg(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except PermissionError as e:                          # 인증 거절: 다시 해도 같으니 그만둔다(화면은 주기 조회로 돈다)
                state[name], state["error"] = False, str(e)
                state["touch"].set()
                return
            except Exception as e:
                log.warning("feed %s: %s: %s", name, type(e).__name__, str(e)[:200])
            state[name] = False
            state["touch"].set()
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.c.ws_retry_max_sec)

    async def run(self, symbol: str, secrets: tuple[str, str] | None, account: Callable[[], dict]) -> AsyncIterator[tuple[str, dict]]:
        """(이름, 자료) 를 끝없이 낸다: book(호가) · account(계좌) · status(통로 상태). account 는 계좌를 읽어 오는 함수(막히는 호출)."""
        symbol = symbol.upper()
        book = Book(symbol)
        st = {"touch": asyncio.Event(), "book": False, "private": False, "error": None, "book_dirty": False, "acct_dirty": True}

        async def hello_book(ws):
            book.ready = False
            await ws.send(json.dumps({"op": "subscribe", "args": [f"orderbook.{self.c.ws_book_depth}.{symbol}"]}))

        def on_book(msg: dict) -> None:
            if "topic" in msg and book.apply(msg):
                st["book_dirty"] = True

        async def hello_private(ws):
            await ws.send(json.dumps(auth_message(*secrets, self._now(), self.c.ws_auth_ttl_ms)))
            ack = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if not ack.get("success"):
                raise PermissionError(f"실시간 통로 인증이 거절됐습니다: {ack.get('ret_msg') or '사유 없음'}")
            await ws.send(json.dumps({"op": "subscribe", "args": PRIVATE_TOPICS}))

        def on_private(msg: dict) -> None:
            if msg.get("topic") in PRIVATE_TOPICS:
                st["acct_dirty"] = True
                st["touch"].set()

        tasks = [asyncio.create_task(self._socket(self.public_url, hello_book, on_book, st, "book"))]
        if secrets:
            tasks.append(asyncio.create_task(self._socket(self.c.ws_private_url, hello_private, on_private, st, "private")))
        try:
            last_acct, shown = 0.0, None
            while True:
                try:
                    await asyncio.wait_for(st["touch"].wait(), self.c.ws_book_push_ms / 1000)
                except TimeoutError:
                    pass
                st["touch"].clear()
                status = {"book": st["book"], "private": st["private"], "error": st["error"]}
                if status != shown:
                    shown = status
                    yield "status", status
                if st["book_dirty"]:
                    st["book_dirty"] = False
                    yield "book", book.view(self.c.book_depth)
                now = time.monotonic()
                if secrets and (st["acct_dirty"] or now - last_acct >= self.c.ws_account_fallback_sec):
                    st["acct_dirty"], last_acct = False, now
                    try:
                        yield "account", await asyncio.to_thread(account)
                    except Exception as e:                        # JournalError 포함: 화면에 사유를 보여 주고 계속 돈다
                        yield "fail", {"message": str(e)[:300]}
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
