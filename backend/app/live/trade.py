"""바이비트 주문(USDT 무기한): 사람이 화면에서 확인하고 누른 주문만 거래소로 보낸다.

2026-12-23 사용자 지시 "아냐 그냥 주문까지 할 수 있게 구현해", "그러면 호가창까지 보여줘야 되는 거야" — CLAUDE.md '주문 코드 작성 금지'의 예외. 지키는 것:

- **자동 주문 없음.** 이 모듈을 부르는 곳은 로그인한 사람의 화면 요청(/api/trade/*)뿐이다. AI 조언·모의 투자·조건 포착·운영자 도구는 부르지 않는다.
- 주문은 두 걸음이다. preview 가 수량·금액을 계산해 확인표(token)를 주고, place 는 그 확인표에 적힌 주문만 그대로 보낸다(확인한 것과 다른 주문이 나가지 않는다).
- 한 번에 낼 수 있는 금액(max_order_usdt)과 배율(max_leverage)에 상한이 있다. 정리(reduce only) 주문은 금액 상한을 받지 않는다(빠져나오는 길은 막지 않는다).
- 출금·이체 요청은 만들지 않는다. 그런 권한이 있는 키는 app.live.journal 이 받지 않는다.
- 보낸 요청과 거래소의 답은 모두 trade_log 에 남긴다. 키·비밀값은 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import threading
import time
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

import httpx

from app.live.journal import BybitReader, Journal, JournalError, _f, _i

log = logging.getLogger("live.trade")
SIDES = {"long": "Buy", "short": "Sell"}
SAME_LEVERAGE = "110043"      # 바이비트: 배율이 이미 그 값이다(오류가 아니다)


class TradeError(JournalError):
    """화면에 그대로 보여 줄 수 있는 한국어 오류."""


class BybitTrader(BybitReader):
    """조회에 더해 주문·취소·손절가 설정(POST). 서명: timestamp + api_key + recv_window + jsonBody."""

    def _post(self, path: str, body: dict) -> dict:
        raw = json.dumps({k: v for k, v in body.items() if v is not None}, separators=(",", ":"))
        return self._result(lambda: self._client.post(path, content=raw, headers=self._headers(raw) | {"Content-Type": "application/json"}))

    def wallet(self) -> dict:
        return (self._get("/v5/account/wallet-balance", {"accountType": "UNIFIED"}).get("list") or [{}])[0]

    def positions(self, category: str, settle: str, symbol: str | None = None) -> list[dict]:
        p = {"category": category, "symbol": symbol} if symbol else {"category": category, "settleCoin": settle, "limit": 200}
        return self._get("/v5/position/list", p).get("list") or []

    def open_orders(self, category: str, settle: str) -> list[dict]:
        return self._get("/v5/order/realtime", {"category": category, "settleCoin": settle, "limit": 50}).get("list") or []

    def instrument(self, category: str, symbol: str) -> dict | None:
        x = self._get("/v5/market/instruments-info", {"category": category, "symbol": symbol}).get("list") or []
        return x[0] if x else None

    def set_leverage(self, category: str, symbol: str, lev: str) -> None:
        self._post("/v5/position/set-leverage", {"category": category, "symbol": symbol, "buyLeverage": lev, "sellLeverage": lev})

    def create_order(self, body: dict) -> dict:
        return self._post("/v5/order/create", body)

    def cancel_order(self, category: str, symbol: str, order_id: str) -> dict:
        return self._post("/v5/order/cancel", {"category": category, "symbol": symbol, "orderId": order_id})

    def trading_stop(self, body: dict) -> dict:
        return self._post("/v5/position/trading-stop", body)


class OrderBook:
    """호가창(공개 자료, 키 없음). 화면이 1초마다 물어도 거래소에는 ttl 에 한 번만 간다."""

    def __init__(self, cfg, base_url: str, timeout: float, client: httpx.Client | None = None, now_ms: Callable[[], int] | None = None):
        self.c = cfg
        self._client = client or httpx.Client(base_url=base_url, timeout=timeout)
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._cache: dict[str, tuple[int, dict]] = {}

    def get(self, symbol: str) -> dict:
        symbol, now = symbol.upper(), self._now()
        hit = self._cache.get(symbol)
        if hit and now - hit[0] < self.c.book_ttl_ms:
            return hit[1]
        try:
            body = self._client.get("/v5/market/orderbook", params={"category": self.c.category, "symbol": symbol, "limit": self.c.book_depth}).json()
        except (httpx.HTTPError, ValueError) as e:
            raise TradeError(f"호가를 받지 못했습니다({type(e).__name__})") from None
        if body.get("retCode") != 0:
            raise TradeError(f"호가를 받지 못했습니다: {body.get('retMsg')}")
        r = body.get("result") or {}
        side = lambda rows: [[float(p), float(q)] for p, q in rows or []]      # noqa: E731
        out = {"symbol": symbol, "ts": _i(r.get("ts")), "bids": side(r.get("b")), "asks": side(r.get("a"))}      # bids 높은 값부터, asks 낮은 값부터
        self._cache[symbol] = (now, out)
        return out


def _d(v) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def _step(v: Decimal, step: Decimal | None) -> Decimal:
    """step 의 배수로 내림(수량·가격을 거래소 단위에 맞춘다). 올리지 않는다 — 말한 것보다 큰 주문이 나가지 않게."""
    return (v / step).to_integral_value(ROUND_DOWN) * step if step and step > 0 else v


def _s(v: Decimal) -> str:
    return format(v.normalize(), "f")


def position_view(x: dict) -> dict | None:
    size = _f(x.get("size"))
    if not size:
        return None
    return {"symbol": x.get("symbol"), "side": {"Buy": "long", "Sell": "short"}.get(x.get("side")), "size": size,
            "entry": _f(x.get("avgPrice")), "value": _f(x.get("positionValue")), "mark": _f(x.get("markPrice")), "liq": _f(x.get("liqPrice")),
            "leverage": _f(x.get("leverage")), "upnl": _f(x.get("unrealisedPnl")), "tp": _f(x.get("takeProfit")) or None,
            "sl": _f(x.get("stopLoss")) or None, "idx": _i(x.get("positionIdx")) or 0}


def order_view(x: dict) -> dict:
    return {"order_id": x.get("orderId"), "symbol": x.get("symbol"), "side": {"Buy": "long", "Sell": "short"}.get(x.get("side")),
            "type": x.get("orderType"), "price": _f(x.get("price")), "qty": _f(x.get("qty")), "filled": _f(x.get("cumExecQty")),
            "reduce_only": bool(x.get("reduceOnly")), "trigger": _f(x.get("triggerPrice")) or None, "stop_type": x.get("stopOrderType") or None,
            "status": x.get("orderStatus"), "created_ms": _i(x.get("createdTime"))}


class Trader:
    def __init__(self, db_path: Path, cfg, journal: Journal, client_factory: Callable[[str, str], object] | None = None,
                 now_ms: Callable[[], int] | None = None):
        self.c, self.j = cfg, journal
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._factory = client_factory or (lambda k, s: BybitTrader(k, s, journal.c))
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}       # 확인표 → 보낼 주문(잠깐만 들고 있다)
        self._inst: dict[str, tuple[int, dict]] = {}
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("""CREATE TABLE IF NOT EXISTS trade_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, ts INTEGER NOT NULL, action TEXT NOT NULL, symbol TEXT NOT NULL,
            request TEXT NOT NULL, ok INTEGER NOT NULL, result TEXT NOT NULL)""")
        self._con.commit()

    # ---- 공통 ----------------------------------------------------------------------
    def can_trade(self, uid: int) -> bool:
        st = self.j.status(uid)
        return bool(self.c.enabled and st.get("connected") and st.get("can_trade") and (self.j.c.allow_wallet_key or not st.get("can_move_money")))

    def _client(self, uid: int) -> BybitTrader:
        if not self.c.enabled:
            raise TradeError("주문 기능이 꺼져 있습니다")
        st = self.j.status(uid)
        if not st.get("connected"):
            raise TradeError("바이비트 키가 등록되어 있지 않습니다")
        if not st.get("can_trade") or (st.get("can_move_money") and not self.j.c.allow_wallet_key):
            raise TradeError("등록된 키로는 주문할 수 없습니다(읽기 전용이거나 받을 수 없는 권한). 계약 거래 권한만 있는 키를 등록해 주세요")
        return self._factory(*self.j.secrets(uid))

    def _reader(self, uid: int) -> BybitTrader:
        return self._factory(*self.j.secrets(uid))

    def _log(self, uid: int, action: str, symbol: str, req: dict, ok: bool, res) -> None:
        with self._lock:
            self._con.execute("INSERT INTO trade_log (uid, ts, action, symbol, request, ok, result) VALUES (?,?,?,?,?,?,?)",
                              (uid, self._now(), action, symbol, json.dumps(req, ensure_ascii=False), int(ok),
                               res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)))
            self._con.commit()
        log.info("trade: uid %s %s %s %s", uid, action, symbol, "ok" if ok else f"failed: {res}")

    def _do(self, uid: int, action: str, symbol: str, req: dict, call):
        try:
            res = call()
        except JournalError as e:
            self._log(uid, action, symbol, req, False, str(e))
            raise TradeError(str(e)) from None
        self._log(uid, action, symbol, req, True, res)
        return res

    def _instrument(self, cl: BybitTrader, symbol: str) -> dict:
        now = self._now()
        hit = self._inst.get(symbol)
        if hit and now - hit[0] < self.c.instruments_ttl_sec * 1000:
            return hit[1]
        x = cl.instrument(self.c.category, symbol)
        if not x or x.get("status") != "Trading":
            raise TradeError(f"{symbol} 은(는) 지금 거래할 수 없는 종목입니다")
        self._inst[symbol] = (now, x)
        return x

    # ---- 보기 ----------------------------------------------------------------------
    def account(self, uid: int) -> dict:
        """잔고·열린 포지션·걸려 있는 주문(조회만). 읽기 전용 키로도 된다."""
        cl = self._reader(uid)
        w = cl.wallet()
        pos = [p for x in cl.positions(self.c.category, self.c.settle_coin) if (p := position_view(x))]
        return {"now": self._now(), "can_trade": self.can_trade(uid),
                "wallet": {"equity": _f(w.get("totalEquity")), "available": _f(w.get("totalAvailableBalance")),
                           "balance": _f(w.get("totalWalletBalance")), "upnl": _f(w.get("totalPerpUPL")),
                           "margin_used": _f(w.get("totalInitialMargin"))},
                "positions": pos, "orders": [order_view(x) for x in cl.open_orders(self.c.category, self.c.settle_coin)],
                "limits": {"max_order_usdt": self.c.max_order_usdt, "max_leverage": self.c.max_leverage, "confirm_sec": self.c.confirm_ttl_sec}}

    def history(self, uid: int, limit: int | None = None) -> list[dict]:
        return [dict(r) for r in self._con.execute(
            "SELECT id, ts, action, symbol, request, ok, result FROM trade_log WHERE uid = ? ORDER BY id DESC LIMIT ?",
            (uid, limit or self.c.history_max))]

    # ---- 주문: 미리 보기 → 보내기 -------------------------------------------------------
    def preview(self, uid: int, o: dict, last_price: float | None) -> dict:
        """주문을 거래소 단위에 맞춰 계산하고 확인표를 준다. 아직 아무것도 보내지 않는다."""
        cl = self._client(uid)
        symbol, side, kind = str(o.get("symbol") or "").upper(), o.get("side"), o.get("type") or "market"
        if side not in SIDES or kind not in ("market", "limit"):
            raise TradeError("방향(롱·숏)과 주문 방식(시장가·지정가)을 골라 주세요")
        ins = self._instrument(cl, symbol)
        lot, pf = ins.get("lotSizeFilter") or {}, ins.get("priceFilter") or {}
        tick, qstep = _d(pf.get("tickSize")), _d(lot.get("qtyStep"))
        price = _d(o.get("price")) if kind == "limit" else _d(last_price)
        if price is None or price <= 0:
            raise TradeError("지정가를 넣어 주세요" if kind == "limit" else "지금 가격을 알 수 없어 수량을 계산하지 못했습니다(실시간 값 지연)")
        if kind == "limit":
            price = _step(price, tick)
        amount, qty = _d(o.get("amount_usdt")), _d(o.get("qty"))
        if (amount is None) == (qty is None):
            raise TradeError("금액(USDT)이나 수량 가운데 하나만 넣어 주세요")
        qty = _step(amount / price if qty is None else qty, qstep)
        notional = qty * price
        min_q, min_n = _d(lot.get("minOrderQty")), _d(lot.get("minNotionalValue"))
        max_q = _d(lot.get("maxMktOrderQty") if kind == "market" else lot.get("maxOrderQty"))
        if qty <= 0 or (min_q and qty < min_q) or (min_n and notional < min_n):
            raise TradeError(f"주문이 너무 작습니다(최소 수량 {lot.get('minOrderQty')}, 최소 금액 {lot.get('minNotionalValue')} USDT)")
        if max_q and qty > max_q:
            raise TradeError(f"한 번에 낼 수 있는 수량({max_q})을 넘습니다")
        if float(notional) > self.c.max_order_usdt:
            raise TradeError(f"한 번에 낼 수 있는 금액({self.c.max_order_usdt:,.0f} USDT)을 넘습니다. 나눠서 내거나 설정의 상한을 바꿔야 합니다")
        lev = _d(o.get("leverage"))
        if lev is not None:
            top = min(Decimal(str(self.c.max_leverage)), _d((ins.get("leverageFilter") or {}).get("maxLeverage")) or Decimal(str(self.c.max_leverage)))
            if lev < 1 or lev > top:
                raise TradeError(f"배율은 1 ~ {top} 사이로 넣어 주세요")
        tp, sl = (_step(v, tick) if (v := _d(o.get(k))) else None for k in ("take_profit", "stop_loss"))
        up = side == "long"
        if tp is not None and (tp > price) != up:
            raise TradeError("익절가가 진입가의 반대쪽에 있습니다")
        if sl is not None and (sl < price) != up:
            raise TradeError("손절가가 진입가의 반대쪽에 있습니다")
        hedge = any((_i(p.get("positionIdx")) or 0) in (1, 2) for p in cl.positions(self.c.category, self.c.settle_coin, symbol))
        body = {"category": self.c.category, "symbol": symbol, "side": SIDES[side], "orderType": "Market" if kind == "market" else "Limit",
                "qty": _s(qty), "price": _s(price) if kind == "limit" else None, "timeInForce": "GTC" if kind == "limit" else None,
                "positionIdx": (1 if up else 2) if hedge else 0, "reduceOnly": False,
                "takeProfit": _s(tp) if tp is not None else None, "stopLoss": _s(sl) if sl is not None else None,
                "tpslMode": "Full" if tp is not None or sl is not None else None, "orderLinkId": "cr-" + secrets.token_hex(12)}
        risk = float(abs(price - sl) * qty) if sl is not None else None
        view = {"symbol": symbol, "side": side, "type": kind, "price": float(price), "price_is_estimate": kind == "market",
                "qty": float(qty), "notional_usdt": round(float(notional), 2), "leverage": float(lev) if lev is not None else None,
                "margin_usdt": round(float(notional / lev), 2) if lev else None, "take_profit": float(tp) if tp is not None else None,
                "stop_loss": float(sl) if sl is not None else None, "risk_usdt": round(risk, 2) if risk is not None else None,
                "fee_est_usdt": round(float(notional) * self.c.fee_pct / 100, 2), "hedge_mode": hedge}
        token = secrets.token_urlsafe(18)
        now = self._now()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if v["until"] > now}
            self._pending[token] = {"uid": uid, "body": body, "leverage": _s(lev) if lev is not None else None, "view": view,
                                    "until": now + self.c.confirm_ttl_sec * 1000}
        return view | {"token": token, "expires_sec": self.c.confirm_ttl_sec}

    def place(self, uid: int, token: str) -> dict:
        """확인표에 적힌 주문을 그대로 보낸다. 확인표는 한 번만 쓸 수 있다."""
        with self._lock:
            p = self._pending.pop(token, None)
        if p is None or p["uid"] != uid or p["until"] < self._now():
            raise TradeError("확인 시간이 지났습니다. 주문 내용을 다시 확인해 주세요")
        cl, body = self._client(uid), p["body"]
        if p["leverage"]:
            try:
                cl.set_leverage(body["category"], body["symbol"], p["leverage"])
            except JournalError as e:
                if SAME_LEVERAGE not in str(e):
                    self._log(uid, "leverage", body["symbol"], {"leverage": p["leverage"]}, False, str(e))
                    raise TradeError(f"배율을 바꾸지 못해 주문을 보내지 않았습니다 — {e}") from None
        res = self._do(uid, "order", body["symbol"], {k: v for k, v in body.items() if v is not None}, lambda: cl.create_order(body))
        return {"order_id": res.get("orderId"), "sent": p["view"]}

    # ---- 정리·취소·손절가 ---------------------------------------------------------------
    def _position(self, cl: BybitTrader, symbol: str, side: str) -> dict | None:
        return next((x for x in cl.positions(self.c.category, self.c.settle_coin, symbol)
                     if (v := position_view(x)) and v["side"] == side), None)

    def close(self, uid: int, symbol: str, side: str, frac: float = 1.0) -> dict:
        """열린 포지션을 시장가로 정리한다(줄이기만 하는 주문). frac 은 정리할 비율."""
        cl, symbol = self._client(uid), symbol.upper()
        pos = self._position(cl, symbol, side)
        if pos is None or not 0 < frac <= 1:
            raise TradeError("정리할 포지션이 없습니다")
        size = _d(pos["size"])
        qty = size if frac >= 1 else _step(size * Decimal(str(frac)), _d((self._instrument(cl, symbol).get("lotSizeFilter") or {}).get("qtyStep")))
        if qty <= 0:
            raise TradeError("정리할 수량이 최소 단위보다 작습니다")
        body = {"category": self.c.category, "symbol": symbol, "side": SIDES["short" if side == "long" else "long"], "orderType": "Market",
                "qty": _s(qty), "positionIdx": _i(pos.get("positionIdx")) or 0, "reduceOnly": True, "orderLinkId": "cr-" + secrets.token_hex(12)}
        return {"order_id": self._do(uid, "close", symbol, body, lambda: cl.create_order(body)).get("orderId"), "qty": float(qty)}

    def cancel(self, uid: int, symbol: str, order_id: str) -> dict:
        cl, symbol = self._client(uid), symbol.upper()
        self._do(uid, "cancel", symbol, {"order_id": order_id}, lambda: cl.cancel_order(self.c.category, symbol, order_id))
        return {"order_id": order_id}

    def set_stops(self, uid: int, symbol: str, side: str, take_profit: float | None, stop_loss: float | None) -> dict:
        """열린 포지션 전체의 익절가·손절가. None 은 그대로 두고 0 은 지운다(거래소 규칙)."""
        cl, symbol = self._client(uid), symbol.upper()
        pos = self._position(cl, symbol, side)
        if pos is None:
            raise TradeError("손절가를 걸 포지션이 없습니다")
        tick = _d((self._instrument(cl, symbol).get("priceFilter") or {}).get("tickSize"))
        fit = lambda v: None if v is None else "0" if v == 0 else _s(_step(_d(v), tick))      # noqa: E731
        body = {"category": self.c.category, "symbol": symbol, "tpslMode": "Full", "positionIdx": _i(pos.get("positionIdx")) or 0,
                "takeProfit": fit(take_profit), "stopLoss": fit(stop_loss)}
        if body["takeProfit"] is None and body["stopLoss"] is None:
            raise TradeError("익절가나 손절가를 넣어 주세요")
        self._do(uid, "stops", symbol, {k: v for k, v in body.items() if v is not None}, lambda: cl.trading_stop(body))
        return {"take_profit": body["takeProfit"], "stop_loss": body["stopLoss"]}
