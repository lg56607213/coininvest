"""가격 도달 알림(app.live.levels). 시세는 모의 데이터이고 전송은 모의(sender)로 대신한다."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.common.actor import scope
from app.live.levels import LevelError, PriceAlertBook, payload
from app.live.state import H1

from conftest import T0
from test_live_agent import SYM, _agent, kline, ticker
from test_push import EP, KEYS, Sent, _svc

LONG = {"symbol": SYM, "side": "long", "lo": 99, "hi": 101, "stop": 95, "note": "7점 구간"}


def _row(price, stale=False):
    return {SYM: {"price": price, "stale": stale}}


@pytest.fixture
def book(cfg, tmp_path):
    b = PriceAlertBook(cfg.live.price_alerts, tmp_path / "l.sqlite")
    yield b
    b.close()


def test_zone_fires_once_and_blocks_same_side_for_a_while(book, cfg):
    book.replace([LONG], T0)
    assert book.check(_row(103), {}, T0 + 1) == []
    assert book.check(_row(100, stale=True), {}, T0 + 2) == []            # 끊긴 시세로는 판단하지 않는다
    assert [a["done_price"] for a in book.check(_row(100.5), {}, T0 + 3)] == [100.5]
    assert book.check(_row(100.5), {}, T0 + 4) == [] and book.recent()[0]["state"] == "fired"
    r = book.replace([LONG, LONG | {"side": "short", "stop": 110}], T0 + 5)
    assert r["skipped"] == [f"{SYM} long"] and [a["side"] for a in r["items"]] == ["short"]
    later = T0 + 5 + int(cfg.live.price_alerts.realert_hours * H1)
    assert len(book.replace([LONG], later)["items"]) == 1


def test_stop_passed_first_or_expired_ends_silently(book):
    book.replace([LONG], T0)
    assert book.check(_row(94), {}, T0 + 1) == [] and book.recent()[0]["state"] == "broken"
    assert book.check(_row(100), {}, T0 + 2) == []
    book.replace([LONG | {"side": "short", "stop": 105, "hours": 1}], T0)
    assert book.check(_row(100), {}, T0 + H1) == [] and book.recent()[0]["state"] == "expired"


def test_hourly_close_uses_only_bars_closed_after_registration(book):
    book.replace([{"symbol": SYM, "side": "long", "mode": "close_above", "lo": 102, "stop": 95}], T0)
    assert book.check(_row(103), {SYM: (T0, 103.0)}, T0 + 1) == []       # 등록 전에 마감한 봉
    assert book.check(_row(103), {SYM: (T0 + H1, 101.9)}, T0 + H1 + 1) == []
    assert len(book.check(_row(101.5), {SYM: (T0 + H1 + 5, 102.0)}, T0 + H1 + 9)) == 1


def test_bad_input_changes_nothing(book):
    book.replace([LONG], T0)
    for bad in ({"side": "buy"}, {"mode": "x"}, {"lo": 102}, {"lo": None}, {"stop": 100}, {"hi": float("nan")},
                {"hours": 0}, {"hours": 1000}, {"note": "상승 확률 70%"}, {"note": "지금 매수하세요"}, {"note": "가" * 201}):
        with pytest.raises(LevelError):
            book.replace([LONG | bad], T0)
    with pytest.raises(LevelError):
        book.replace([LONG] * 21, T0)
    assert len(book.active()) == 1


def test_each_member_sees_only_own(book):
    book.replace([LONG], T0)
    with scope(7):
        assert book.active() == [] and book.recent() == []
        assert not book.cancel(1)
        book.replace([LONG], T0)
    assert len(book.active()) == 1 and book.cancel(1) and book.active() == []
    assert [a["uid"] for a in book.check(_row(100), {}, T0 + 1)] == [7]


def test_api_and_push(cfg, tmp_path):
    s, a = Sent(), _agent(cfg)
    app = create_app(a, start_agent=False, push=_svc(cfg, tmp_path, s))
    c = TestClient(app)
    c.post("/api/push/subscribe", json={"endpoint": EP, "keys": KEYS})
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    assert c.put("/api/price-alerts", json={"items": [LONG | {"symbol": "NOPEUSDT"}]}).status_code == 422
    assert c.put("/api/price-alerts", json={"items": [LONG | {"stop": 120}]}).status_code == 422
    r = c.put("/api/price-alerts", json={"items": [LONG]}).json()
    assert r["items"][0]["where"] == "99~101"
    assert app.state.level_check() == 1 and app.state.level_check() == 0
    d = s.log[-1][1]
    assert d["title"] == "AAA 롱 · 정한 가격 도달" and "지금 100" in d["body"] and "깨지는 가격 95" in d["body"] and d["url"] == f"/#/s/{SYM}"
    assert c.get("/api/price-alerts").json()["recent"][0]["state"] == "fired" and len(s.log) == 1
    # 종류를 끄면 보내지 않는다
    assert c.post("/api/alerts/kind", json={"kind": "level", "on": False}).status_code == 200
    c.put("/api/price-alerts", json={"items": [LONG | {"side": "short", "stop": 105}]})
    assert app.state.level_check() == 1 and len(s.log) == 1


def test_confirmed_hour_bar_from_stream_reaches_the_alert(cfg, tmp_path):
    a = _agent(cfg)
    app = create_app(a, start_agent=False, push=_svc(cfg, tmp_path, Sent()))
    app.state.levels.replace([{"symbol": SYM, "side": "short", "mode": "close_below", "hi": 98, "stop": 105, "hours": 3}], T0 + 60_000)
    now = T0 + H1 + 1000
    a.state.apply(ticker(ts=now, lastPrice="97"), now)
    a.tick(now)
    assert app.state.level_check(now) == 0
    a.state.apply(kline("60", T0, 5.0, confirm=True, close=97.5), now)
    assert app.state.level_check(now) == 1


def test_short_spike_between_checks_is_not_missed(book):
    book.replace([LONG | {"side": "short", "lo": 110, "hi": 112, "stop": 120}], T0)
    assert book.check(_row(100), {}, T0 + 1, {SYM: (99, 111)}) == []       # 등록 뒤 첫 확인: 등록 전 가격일 수 있어 쓰지 않는다
    assert book.check(_row(100), {}, T0 + 2, {SYM: (99, 109.9)}) == []
    a = book.check(_row(100), {}, T0 + 3, {SYM: (99, 111)})[0]
    assert a["touch"] == 111 and a["done_price"] == 100
    assert "111까지 잠깐 닿음 · 지금 100" in payload(a, "00:00")["body"]


def test_spike_through_zone_and_stop_still_alerts(book):
    book.replace([LONG], T0)
    book.check(_row(103), {}, T0 + 1)
    a = book.check(_row(94), {}, T0 + 2, {SYM: (94, 103)})[0]
    assert a["touch"] == 101 and a["done_price"] == 94


def test_stream_spike_reaches_the_phone(cfg, tmp_path):
    s, a = Sent(), _agent(cfg)
    app = create_app(a, start_agent=False, push=_svc(cfg, tmp_path, s))
    app.state.levels.replace([LONG | {"side": "short", "lo": 110, "hi": 112, "stop": 120}], T0)
    now = T0 + 1000
    for i, px in enumerate(("100", "111", "100")):
        a.state.apply(ticker(ts=now + i, lastPrice=px), now + i)
        if i == 0:
            a.tick(now)
            assert app.state.level_check(now) == 0
    a.tick(now + 5)
    assert app.state.level_check(now + 20_000) == 1
    assert a.state.get(SYM).take_span() is None


def test_other_levels_of_the_same_coin_survive_after_one_fires(book):
    low = LONG | {"side": "short", "lo": 90, "hi": 95, "stop": None}
    close = {"symbol": SYM, "side": "short", "mode": "close_below", "hi": 98}
    book.replace([LONG | {"side": "short", "stop": None}, low], T0)
    assert len(book.check(_row(100), {}, T0 + 1)) == 1
    r = book.replace([LONG | {"side": "short", "stop": None, "lo": 98, "hi": 99.5}, low, close], T0 + 2)
    assert r["skipped"] == [f"{SYM} short"]                                # 울린 구간과 겹치는 것만 막는다
    assert [a["mode"] for a in r["items"]] == ["zone", "close_below"]


def test_wick_seen_only_in_the_bar_still_alerts(cfg, tmp_path):
    """체결가 알림에는 안 찍히고 3분봉 고가에만 남은 꼬리(12/28 00:43 MAGMA)."""
    s, a = Sent(), _agent(cfg)
    app = create_app(a, start_agent=False, push=_svc(cfg, tmp_path, s))
    near, far = ({"symbol": SYM, "side": "short", "lo": lo, "hi": hi} for lo, hi in ((103, 104), (106, 108)))
    now = T0 + 1000

    def bar(start, high, low, at, interval="3"):
        m = kline(interval, start, 5.0, ts=at)
        m["data"][0] |= {"high": str(high), "low": str(low)}
        a.state.apply(m, at)

    a.state.apply(ticker(ts=now, lastPrice="100"), now)
    bar(T0, 110, 99, now)                                                  # 켜진 뒤 처음 받은 봉: 언제 찍힌 고가인지 몰라 쓰지 않는다
    app.state.levels.replace([near, far], T0)
    a.tick(now)
    assert app.state.level_check(now) == 0
    bar(T0, 110, 99, now + 1000)                                           # 넓어지지 않았으면 그대로
    a.tick(now + 1000)
    assert app.state.level_check(now + 1000) == 0
    bar(T0 + 180_000, 105, 99, now + 180_000)                              # 새 봉의 꼬리 105: 가까운 구간만 울린다
    a.state.apply(ticker(ts=now + 180_000, lastPrice="100"), now + 180_000)
    a.tick(now + 180_000)
    assert app.state.level_check(now + 180_000) == 1
    bar(T0 + 180_000, 107, 99, now + 181_000)
    a.tick(now + 181_000)
    assert app.state.level_check(now + 181_000) == 1
