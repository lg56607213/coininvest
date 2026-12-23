"""투자일지(app.live.journal)와 주문(app.live.trade) 테스트. 거래소에는 가지 않는다 — 가짜 응답으로 서명·키 판정·저장·주문 계산만 확인한다."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
import time

import httpx
import pytest

from app.live.journal import BybitReader, Journal, JournalError, key_summary, stats, trade_row
from app.live.feed import Book, TradeFeed, auth_message
from app.live.trade import BybitTrader, OrderBook, TradeError, Trader

from test_billing import _setup

NOW = 1_800_000_000_000
KEY, SECRET = "KEYKEYKEY1234", "s3cr3t-value"
IP = "52.78.87.215"


def _info(read_only=1, wallet=(), contract=("Order", "Position"), ips=(IP,)):
    return {"readOnly": read_only, "permissions": {"ContractTrade": list(contract), "Wallet": list(wallet), "Spot": []},
            "ips": list(ips), "deadlineDay": 80, "expiredAt": "2027-03-01T00:00:00Z", "userID": 777, "secret": ""}


def _pnl(oid, sym="BTCUSDT", side="Sell", pnl="12.5", t=NOW - 3_600_000):
    return {"orderId": oid, "symbol": sym, "side": side, "closedSize": "0.01", "avgEntryPrice": "45000", "avgExitPrice": "46250",
            "cumEntryValue": "450", "cumExitValue": "462.5", "closedPnl": pnl, "openFee": "0.2475", "closeFee": "0.254", "leverage": "10",
            "orderType": "Market", "execType": "Trade", "createdTime": str(t), "updatedTime": str(t)}


class FakeReader:
    """거래소 대신 답하는 가짜. 부른 구간을 적어 둔다."""

    def __init__(self, info, rows=()):
        self.info, self.rows, self.calls = info, list(rows), []

    def key_info(self):
        return self.info

    def closed_pnl(self, category, start, end):
        self.calls.append((category, start, end))
        return [r for r in self.rows if start <= int(r["updatedTime"]) <= end]


def _journal(cfg, tmp_path, reader, secret=b"server-secret"):
    return Journal(tmp_path / "j.sqlite", cfg.live.journal, secret, lambda k, s: reader, lambda: NOW)


def test_signature_matches_bybit_rule(cfg):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["h"], seen["body"] = str(req.url), req.headers, req.content.decode()
        return httpx.Response(200, json={"retCode": 0, "result": {"list": [], "orderId": "o1"}})

    client = httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(handler))
    r = BybitTrader(KEY, SECRET, cfg.live.journal, client, lambda: NOW)
    r.closed_pnl("linear", 1, 2)
    qs = seen["url"].split("?", 1)[1]
    want = hmac.new(SECRET.encode(), f"{NOW}{KEY}{cfg.live.journal.recv_window_ms}{qs}".encode(), hashlib.sha256).hexdigest()
    assert seen["h"]["x-bapi-sign"] == want and seen["h"]["x-bapi-api-key"] == KEY and "cursor" not in qs      # 빈 값은 보내지 않는다
    r.create_order({"category": "linear", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Market", "qty": "0.01", "price": None})
    want = hmac.new(SECRET.encode(), f"{NOW}{KEY}{cfg.live.journal.recv_window_ms}{seen['body']}".encode(), hashlib.sha256).hexdigest()
    assert seen["h"]["x-bapi-sign"] == want and "price" not in json.loads(seen["body"])


def test_exchange_error_never_leaks_key(cfg):
    client = httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"retCode": 10003, "retMsg": "API key is invalid."})))
    with pytest.raises(JournalError) as e:
        BybitReader(KEY, SECRET, cfg.live.journal, client, lambda: NOW).key_info()
    assert "10003" in str(e.value) and KEY not in str(e.value) and SECRET not in str(e.value)


def test_key_rules(cfg, tmp_path):
    c = cfg.live.journal
    c.trade_key_require_ip = True
    j = _journal(cfg, tmp_path, FakeReader(_info(read_only=0, ips=())))
    with pytest.raises(JournalError, match="서버 IP"):
        j.set_key(0, KEY, SECRET)                                    # 거래 권한 키는 서버 IP 에 묶여 있어야 한다
    c.allow_trade_key = False
    j = _journal(cfg, tmp_path, FakeReader(_info(read_only=0)))
    with pytest.raises(JournalError, match="읽기 전용"):
        j.set_key(0, KEY, SECRET)
    assert j.status(0) == {"connected": False}                       # 거절된 키는 저장되지 않는다
    c.allow_trade_key = True
    w = _journal(cfg, tmp_path, FakeReader(_info(read_only=0, wallet=("Withdraw",))))
    c.allow_wallet_key = False
    with pytest.raises(JournalError, match="출금"):
        w.set_key(0, KEY, SECRET)
    c.allow_wallet_key = True                                        # 허락하면 받는다. 그래도 서버 IP 에 묶인 것만
    assert w.set_key(0, KEY, SECRET)["can_move_money"]
    w.drop_key(0)
    with pytest.raises(JournalError, match="서버 IP"):
        _journal(cfg, tmp_path, FakeReader(_info(read_only=0, wallet=("Withdraw",), ips=()))).set_key(0, KEY, SECRET)
    st = j.set_key(0, KEY, SECRET)
    assert st["can_trade"] and not st["read_only"] and st["key_tail"] == KEY[-4:]
    ro = _journal(cfg, tmp_path, FakeReader(_info(read_only=1, wallet=("AccountTransfer",), ips=())))
    st = ro.set_key(5, KEY, SECRET)                                  # 읽기 전용 키는 IP 를 묶지 않아도, 지갑 '조회' 권한이 있어도 받는다
    assert st["read_only"] and not st["can_trade"] and not st["can_move_money"] and st["deadline_day"] == 80


def test_key_is_encrypted_at_rest(cfg, tmp_path):
    j = _journal(cfg, tmp_path, FakeReader(_info()))
    j.set_key(0, KEY, SECRET)
    raw = (tmp_path / "j.sqlite").read_bytes()
    assert KEY.encode() not in raw and SECRET.encode() not in raw and j.secrets(0) == (KEY, SECRET)
    assert KEY not in json.dumps(j.view(0)) and SECRET not in json.dumps(j.view(0))
    other = _journal(cfg, tmp_path, FakeReader(_info()), secret=b"changed")      # 서버 비밀값이 바뀌면 풀리지 않는다(틀린 키로 요청하지 않는다)
    with pytest.raises(JournalError, match="다시 등록"):
        other.secrets(0)


def test_sync_windows_dedupe_and_notes(cfg, tmp_path):
    c = cfg.live.journal
    rd = FakeReader(_info(), [_pnl("a", pnl="12.5"), _pnl("b", side="Buy", pnl="-30", t=NOW - 20 * 86_400_000), _pnl("c", sym="ETHUSDT", pnl="")])
    j = _journal(cfg, tmp_path, rd)
    j.set_key(0, KEY, SECRET)
    assert j.sync(0) == {"fetched": 3, "new": 3}
    assert all(e - s <= c.window_days * 86_400_000 for _, s, e in rd.calls) and rd.calls[0][1] == NOW - c.backfill_days * 86_400_000
    j.set_note(0, "a", "추격해서 들어감", [c.tags[1]])
    rd.calls.clear()
    rd.rows[0]["closedPnl"] = "13.0"                                 # 거래소 값이 바뀌어 다시 와도
    assert j.sync(0) == {"fetched": 2, "new": 0} and rd.calls[0][1] == NOW - 3_600_000 - c.overlap_min * 60_000
    v = j.view(0)
    a = next(t for t in v["trades"] if t["order_id"] == "a")
    assert a["pnl"] == 13.0 and a["note"] == "추격해서 들어감" and a["tags"] == [c.tags[1]] and a["side"] == "long"      # 메모는 남는다
    assert a["ret_pct"] == pytest.approx(13 / 450 * 100, abs=1e-3) and a["roi_pct"] == pytest.approx(13 / 450 * 1000, abs=1e-2)
    t = v["stats"]["total"]
    assert (t["n"], t["unknown"], t["wins"], t["losses"], t["win_rate"]) == (2, 1, 1, 1, 50.0)       # 손익을 모르는 건은 0 으로 세지 않는다
    assert t["pnl_usdt"] == -17.0 and t["payoff"] == pytest.approx(13 / 30, abs=0.01) and v["stats"]["reviewed"] == 1
    assert v["stats"]["by_side"]["short"]["pnl_usdt"] == -30 and j.view(0, days=7)["stats"]["total"]["n"] == 1
    with pytest.raises(JournalError):
        j.set_note(0, "a", "x", ["없는 분류"])
    with pytest.raises(JournalError):
        j.set_note(0, "zzz", "x", [])
    assert j.view(9)["trades"] == []                                 # 남의 기록은 보이지 않는다
    j.drop_key(0)
    assert j.status(0) == {"connected": False} and len(j.view(0)["trades"]) == 3      # 키를 지워도 기록은 남는다


def test_sync_failure_is_recorded(cfg, tmp_path):
    class Broken(FakeReader):
        def closed_pnl(self, *a):
            raise JournalError("바이비트가 거절했습니다: ip mismatch (코드 10010)")
    j = _journal(cfg, tmp_path, Broken(_info()))
    j.set_key(0, KEY, SECRET)
    with pytest.raises(JournalError):
        j.sync(0)
    assert "10010" in j.status(0)["last_error"] and j.status(0)["last_sync_ms"] == NOW


def test_trade_row_and_summary_shapes():
    assert trade_row("linear", {"orderId": "", "symbol": "X"}) is None
    r = trade_row("linear", _pnl("z", side="Buy"))
    assert r["side"] == "short" and r["qty"] == 0.01 and r["closed_ms"] == NOW - 3_600_000
    assert key_summary({"readOnly": 0, "permissions": {"Wallet": ["Withdraw"]}})["can_move_money"]
    assert stats([])["total"]["win_rate"] is None


# ---- 주문 ------------------------------------------------------------------------------
INS = {"symbol": "BTCUSDT", "status": "Trading", "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001", "maxOrderQty": "100",
       "maxMktOrderQty": "50", "minNotionalValue": "5"}, "priceFilter": {"tickSize": "0.1"}, "leverageFilter": {"maxLeverage": "20"}}


class FakeTrader:
    def __init__(self, positions=()):
        self.pos, self.sent, self.lev, self.fail = list(positions), [], [], None

    def instrument(self, cat, sym):
        return INS if sym == "BTCUSDT" else None

    def positions(self, cat, settle, symbol=None):
        return [p for p in self.pos if not symbol or p["symbol"] == symbol]

    def wallet(self):
        return {"totalEquity": "5000", "totalAvailableBalance": "4000", "totalWalletBalance": "4900", "totalPerpUPL": "100", "totalInitialMargin": "900"}

    def open_orders(self, cat, settle):
        return [{"orderId": "L1", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Limit", "price": "44000", "qty": "0.01", "cumExecQty": "0",
                 "orderStatus": "New", "createdTime": str(NOW)}]

    def set_leverage(self, cat, sym, lev):
        self.lev.append(lev)
        if self.fail:
            raise JournalError(self.fail)

    def create_order(self, body):
        self.sent.append(("order", body))
        return {"orderId": "NEW1"}

    def cancel_order(self, cat, sym, oid):
        self.sent.append(("cancel", oid))
        return {"orderId": oid}

    def trading_stop(self, body):
        self.sent.append(("stops", body))
        return {}


class Clock:
    t = NOW

    def __call__(self):
        return self.t


def _trader(cfg, tmp_path, info=None, positions=()):
    fake, clock = FakeTrader(positions), Clock()
    j = Journal(tmp_path / "t.sqlite", cfg.live.journal, b"s", lambda k, s: FakeReader(info or _info(read_only=0)), clock)
    j.set_key(0, KEY, SECRET)
    return Trader(tmp_path / "t.sqlite", cfg.live.journal.trading, j, lambda k, s: fake, clock), fake, clock


def test_preview_then_place_sends_exactly_what_was_shown(cfg, tmp_path):
    tr, fake, _ = _trader(cfg, tmp_path)
    p = tr.preview(0, {"symbol": "btcusdt", "side": "long", "type": "limit", "price": 45000.07, "amount_usdt": 1000, "leverage": 10,
                       "take_profit": 47000, "stop_loss": 44000}, 45100.0)
    assert p["price"] == 45000.0 and p["qty"] == 0.022 and p["notional_usdt"] == 990.0      # 가격·수량은 거래소 단위로 내림
    assert p["margin_usdt"] == 99.0 and p["risk_usdt"] == 22.0 and not p["price_is_estimate"]
    assert fake.sent == [] and fake.lev == []                                              # 미리 보기는 아무것도 보내지 않는다
    out = tr.place(0, p["token"])
    body = fake.sent[0][1]
    assert out["order_id"] == "NEW1" and fake.lev == ["10"]
    assert (body["side"], body["orderType"], body["qty"], body["price"], body["takeProfit"], body["stopLoss"]) == ("Buy", "Limit", "0.022", "45000", "47000", "44000")
    assert body["reduceOnly"] is False and body["positionIdx"] == 0 and body["orderLinkId"].startswith("cr-")
    with pytest.raises(TradeError, match="다시 확인"):
        tr.place(0, p["token"])                                                            # 확인표는 한 번만 쓸 수 있다
    assert len(fake.sent) == 1
    h = tr.history(0)
    assert h[0]["action"] == "order" and h[0]["ok"] == 1 and KEY not in json.dumps(h) and SECRET not in json.dumps(h)


def test_preview_guards(cfg, tmp_path):
    tr, fake, clock = _trader(cfg, tmp_path)
    c = cfg.live.journal.trading
    base = {"symbol": "BTCUSDT", "side": "short", "type": "market", "amount_usdt": 500}
    for bad, msg in [({"amount_usdt": c.max_order_usdt + 1000}, "넘습니다"), ({"amount_usdt": 1}, "너무 작습니다"), ({"leverage": 21}, "배율"),
                     ({"stop_loss": 44000}, "손절가"), ({"take_profit": 46000}, "익절가"), ({"qty": 0.01}, "하나만"), ({"side": "up"}, "방향"),
                     ({"symbol": "NOPEUSDT"}, "거래할 수 없는")]:
        with pytest.raises(TradeError, match=msg):
            tr.preview(0, base | bad, 45000.0)
    with pytest.raises(TradeError, match="지금 가격"):
        tr.preview(0, base, None)                                                          # 실시간 값이 없으면 시장가 수량을 어림하지 않는다
    p = tr.preview(0, base, 45000.0)
    assert p["price_is_estimate"] and p["qty"] == 0.011
    clock.t += (c.confirm_ttl_sec + 1) * 1000
    with pytest.raises(TradeError, match="확인 시간"):
        tr.place(0, p["token"])
    p = tr.preview(0, base, 45000.0)
    with pytest.raises(TradeError):
        tr.place(7, p["token"])                                                            # 남의 확인표로는 못 보낸다
    p = tr.preview(0, base | {"leverage": 5}, 45000.0)
    fake.fail = "바이비트가 거절했습니다: x (코드 10001)"
    with pytest.raises(TradeError, match="주문을 보내지 않았습니다"):
        tr.place(0, p["token"])
    assert fake.sent == []                                                                 # 배율을 못 바꾸면 주문도 나가지 않는다
    p = tr.preview(0, base | {"leverage": 5}, 45000.0)
    fake.fail = "바이비트가 거절했습니다: leverage not modified (코드 110043)"
    assert tr.place(0, p["token"])["order_id"] == "NEW1"                                   # 이미 그 배율이면 그대로 보낸다


def test_read_only_key_cannot_order_but_can_view(cfg, tmp_path):
    tr, fake, _ = _trader(cfg, tmp_path, info=_info(read_only=1))
    with pytest.raises(TradeError, match="주문할 수 없습니다"):
        tr.preview(0, {"symbol": "BTCUSDT", "side": "long", "amount_usdt": 100}, 45000.0)
    a = tr.account(0)
    assert not a["can_trade"] and a["wallet"]["equity"] == 5000 and a["orders"][0]["order_id"] == "L1" and a["positions"] == []
    cfg.live.journal.trading.enabled = False
    tr2, _, _ = _trader(cfg, tmp_path)
    with pytest.raises(TradeError, match="꺼져"):
        tr2.preview(0, {"symbol": "BTCUSDT", "side": "long", "amount_usdt": 100}, 45000.0)


def test_close_cancel_stops(cfg, tmp_path):
    pos = {"symbol": "BTCUSDT", "side": "Sell", "size": "0.035", "avgPrice": "45000", "positionValue": "1575", "markPrice": "44800",
           "leverage": "10", "unrealisedPnl": "7", "takeProfit": "", "stopLoss": "46000", "positionIdx": 2, "liqPrice": ""}
    tr, fake, _ = _trader(cfg, tmp_path, positions=[pos])
    a = tr.account(0)["positions"][0]
    assert (a["side"], a["size"], a["sl"], a["tp"], a["liq"], a["idx"]) == ("short", 0.035, 46000.0, None, None, 2)
    with pytest.raises(TradeError):
        tr.close(0, "BTCUSDT", "long")                                                     # 반대쪽 포지션은 없다
    r = tr.close(0, "BTCUSDT", "short", 0.5)
    body = fake.sent[-1][1]
    assert r["qty"] == 0.017 and (body["side"], body["reduceOnly"], body["positionIdx"], body["orderType"]) == ("Buy", True, 2, "Market")
    assert tr.close(0, "BTCUSDT", "short")["qty"] == 0.035
    assert tr.cancel(0, "btcusdt", "L1") == {"order_id": "L1"} and fake.sent[-1] == ("cancel", "L1")
    assert tr.set_stops(0, "BTCUSDT", "short", 43000.07, 0) == {"take_profit": "43000", "stop_loss": "0"}      # 0 은 지우기
    with pytest.raises(TradeError):
        tr.set_stops(0, "BTCUSDT", "short", None, None)
    hedge = tr.preview(0, {"symbol": "BTCUSDT", "side": "long", "amount_usdt": 100}, 45000.0)
    assert hedge["hedge_mode"]
    con = sqlite3.connect(tmp_path / "t.sqlite")
    assert [r[0] for r in con.execute("SELECT action FROM trade_log ORDER BY id")] == ["close", "close", "cancel", "stops"]


def test_order_book_cache(cfg):
    n = {"calls": 0}

    def handler(req):
        n["calls"] += 1
        return httpx.Response(200, json={"retCode": 0, "result": {"s": "BTCUSDT", "b": [["45000", "1.5"]], "a": [["45000.1", "2"]], "ts": NOW}})
    clock = Clock()
    ob = OrderBook(cfg.live.journal.trading, "https://x.test", 5, httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(handler)), clock)
    b = ob.get("btcusdt")
    assert b["bids"] == [[45000.0, 1.5]] and b["asks"] == [[45000.1, 2.0]] and ob.get("BTCUSDT") is b and n["calls"] == 1
    clock.t += cfg.live.journal.trading.book_ttl_ms + 1
    ob.get("BTCUSDT")
    assert n["calls"] == 2


def test_routes_admin_only_and_orders_need_screen_header(cfg, tmp_path, monkeypatch):
    admin, user, *_ = _setup(cfg, tmp_path)
    assert admin.get("/api/me").json()["journal"] is True and admin.get("/api/me").json()["trade"] is True
    assert user.get("/api/me").json()["journal"] is False and user.get("/api/me").json()["trade"] is False
    for path in ("/api/journal", "/api/trade/account", "/api/trade/book?symbol=BTCUSDT", "/api/trade/history"):
        assert user.get(path).status_code == 404                                           # 회원에게는 없는 주소
    hdr = {"X-Requested-With": "coin-radar"}
    assert user.post("/api/trade/place", json={"token": "x"}, headers=hdr).status_code == 404
    assert user.put("/api/journal/key", json={"api_key": "a", "api_secret": "b"}).status_code == 404
    token = "t" * 40
    monkeypatch.setenv("COIN_RADAR_TOOL_TOKEN", token)
    from fastapi.testclient import TestClient
    guest = TestClient(admin.app, follow_redirects=False)
    assert guest.post("/api/trade/place", json={"token": "x"}, headers=hdr | {"X-Tool-Token": token}).status_code != 200      # 운영자 도구 비밀값으로는 주문 주소를 못 쓴다
    v = admin.get("/api/journal").json()
    assert v["status"] == {"connected": False} and v["trades"] == [] and v["trade_open"] is True and v["server_ip"] == IP
    assert admin.post("/api/trade/place", json={"token": "x"}).status_code == 403            # 화면이 붙이는 머리말이 없으면 거절(다른 사이트의 몰래 요청 방지)
    assert admin.post("/api/trade/place", json={"token": "x"}, headers=hdr).status_code == 422   # 키가 없으니 주문 불가
    j = admin.app.state.journal
    j._factory = lambda k, s: FakeReader(_info(read_only=1), [_pnl("a", t=int(time.time() * 1000) - 3_600_000)])      # 서버는 진짜 시계로 기간을 잡는다
    r = admin.put("/api/journal/key", json={"api_key": KEY, "api_secret": SECRET})
    assert r.status_code == 200 and KEY not in r.text and SECRET not in r.text
    v = r.json()
    assert v["status"]["connected"] and v["status"]["read_only"] and len(v["trades"]) == 1    # 등록하면 바로 가져온다
    assert admin.put("/api/journal/note", json={"order_id": "a", "note": "메모", "tags": []}).json() == {"ok": True}
    assert admin.get("/api/journal?days=7").json()["trades"][0]["note"] == "메모"
    assert admin.post("/api/trade/preview", json={"symbol": "BTCUSDT", "side": "long", "amount_usdt": 100}, headers=hdr).status_code == 422   # 읽기 전용 키로는 주문 불가
    assert admin.delete("/api/journal/key").json()["status"] == {"connected": False}


# ---- 실시간 통로 --------------------------------------------------------------------------
def test_book_snapshot_then_delta():
    b = Book("BTCUSDT")
    delta = {"type": "delta", "ts": 2, "data": {"s": "BTCUSDT", "b": [["99", "0"], ["98.5", "3"]], "a": [["101", "0.5"]], "u": 7}}
    assert b.apply(delta) is False                                                         # 처음 깔리기 전의 고침은 버린다
    assert b.apply({"type": "snapshot", "ts": 1, "data": {"s": "BTCUSDT", "b": [["100", "1"], ["99", "2"]], "a": [["101", "1"], ["102", "4"]], "u": 5}})
    assert b.apply({"type": "delta", "data": {"s": "ETHUSDT", "b": [["1", "1"]]}}) is False
    assert b.apply(delta)
    v = b.view(2)
    assert v["bids"] == [[100.0, 1.0], [98.5, 3.0]] and v["asks"] == [[101.0, 0.5], [102.0, 4.0]] and v["ts"] == 2      # 수량 0 은 삭제, 있는 값은 고침, 없는 값은 넣음
    assert b.apply({"type": "delta", "ts": 3, "data": {"s": "BTCUSDT", "b": [["50", "1"]], "a": [], "u": 1}}) and b.view(5)["bids"] == [[50.0, 1.0]]   # u=1 은 전체 다시 깔기


def test_ws_auth_signature():
    m = auth_message(KEY, SECRET, NOW, 10_000)
    want = hmac.new(SECRET.encode(), f"GET/realtime{NOW + 10_000}".encode(), hashlib.sha256).hexdigest()
    assert m == {"op": "auth", "args": [KEY, NOW + 10_000, want]}


class FakeWS:
    def __init__(self, msgs):
        self.q, self.sent = asyncio.Queue(), []
        for m in msgs:
            self.q.put_nowait(json.dumps(m))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        return await self.q.get()


def test_feed_pushes_book_and_account_on_private_event(cfg):
    c = cfg.live.journal.trading
    c.ws_book_push_ms, c.ws_account_fallback_sec = 20, 999
    pub = FakeWS([{"topic": "orderbook.50.BTCUSDT", "type": "snapshot", "ts": 1, "data": {"s": "BTCUSDT", "b": [["100", "1"]], "a": [["101", "2"]], "u": 2}}])
    prv = FakeWS([{"success": True, "op": "auth"}, {"success": True, "op": "subscribe"}])
    seen = {}

    def conn(url, **kw):
        seen[url] = kw
        return prv if "private" in url else pub
    calls = {"n": 0}

    def account():
        calls["n"] += 1
        return {"n": calls["n"]}

    async def go():
        out, gen = [], TradeFeed(c, "wss://pub.test", conn, lambda: NOW).run("btcusdt", (KEY, SECRET), account)
        async for ev in gen:
            out.append(ev)
            if ev[0] == "account" and ev[1]["n"] == 1:
                prv.q.put_nowait(json.dumps({"topic": "execution", "data": [{"symbol": "BTCUSDT"}]}))     # 체결 소식이 오면
            if ev[0] == "account" and ev[1]["n"] == 2:
                break
        await gen.aclose()
        return out
    out = asyncio.run(asyncio.wait_for(go(), 5))
    names = [e[0] for e in out]
    assert "book" in names and names.count("account") == 2                                 # 곧바로 계좌를 다시 읽어 보낸다(주기 조회를 기다리지 않는다)
    assert next(e[1] for e in out if e[0] == "book")["bids"] == [[100.0, 1.0]]
    assert any(e[0] == "status" and e[1]["private"] and e[1]["book"] for e in out)
    assert pub.sent[0] == {"op": "subscribe", "args": ["orderbook.50.BTCUSDT"]}
    assert prv.sent[0]["op"] == "auth" and prv.sent[1] == {"op": "subscribe", "args": ["order", "position", "execution", "wallet"]}
    import socket
    assert all(kw["family"] == socket.AF_INET for kw in seen.values())                     # 키를 묶은 IPv4 주소로만 나간다


def test_feed_reports_rejected_auth_and_keeps_book(cfg):
    c = cfg.live.journal.trading
    c.ws_book_push_ms, c.ws_account_fallback_sec = 20, 999
    pub = FakeWS([{"topic": "orderbook.50.BTCUSDT", "type": "snapshot", "ts": 1, "data": {"s": "BTCUSDT", "b": [["100", "1"]], "a": [], "u": 2}}])
    prv = FakeWS([{"success": False, "ret_msg": "invalid api key"}])

    async def go():
        out, gen = [], TradeFeed(c, "wss://pub.test", lambda url, **kw: prv if "private" in url else pub, lambda: NOW).run("BTCUSDT", (KEY, SECRET), lambda: {})
        async for ev in gen:
            out.append(ev)
            if any(e[0] == "book" for e in out) and any(e[0] == "status" and e[1]["error"] for e in out):
                break
        await gen.aclose()
        return out
    out = asyncio.run(asyncio.wait_for(go(), 5))
    err = next(e[1]["error"] for e in out if e[0] == "status" and e[1]["error"])
    assert "invalid api key" in err and KEY not in err and SECRET not in err and len(prv.sent) == 1      # 거절되면 구독하지 않고, 호가는 계속 온다
