"""손실 지킴이(app.live.guard) 테스트. 거래소에는 가지 않는다 — 가짜 응답으로 판단·알림·조회 전용만 확인한다."""
from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest

import app.live.guard as guard_mod
from app.common.config import GuardCfg
from app.live.guard import Guard, GuardReader, issues
from app.live.journal import Journal, JournalError

from test_billing import _setup
from test_journal import KEY, NOW, SECRET, Clock, FakeReader, _info

DAY = 86_400_000


def pos(sym="AAAUSDT", side="Buy", size="100", entry="10", mark="10", sl="", **kw):
    return {"symbol": sym, "side": side, "size": size, "avgPrice": entry, "markPrice": mark, "stopLoss": sl} | kw


def order(oid="O1", sym="BBBUSDT", side="Sell", price="2", qty="500", **kw):
    return {"orderId": oid, "symbol": sym, "side": side, "price": price, "qty": qty, "cumExecQty": "0", "reduceOnly": False, "triggerPrice": "", "stopLoss": ""} | kw


def snap(equity=1000.0, positions=(), orders=()):
    return {"equity": equity, "positions": list(positions), "orders": list(orders)}


class Fake:
    def __init__(self):
        self.now, self.fail, self.calls = snap(), None, 0

    def snapshot(self, category, settle):
        self.calls += 1
        if self.fail:
            raise JournalError(self.fail)
        return self.now


@pytest.fixture
def g(cfg, tmp_path):
    clock, fake = Clock(), Fake()
    clock.t = NOW - NOW % DAY + 3 * 3_600_000            # 한국 시간 12시
    j = Journal(tmp_path / "t.sqlite", cfg.live.journal, b"s", lambda k, s: FakeReader(_info()), clock)
    j.set_key(0, KEY, SECRET)
    b = Guard(tmp_path / "t.sqlite", GuardCfg(), j, lambda k, s: fake, clock)
    yield b, fake, clock
    b.close()


def test_off_by_default(cfg, g):
    assert cfg.live.journal.guard.enabled is False and cfg.live.journal.guard.day_loss_pct == 3
    b, fake, _ = g
    assert b.view(0)["on"] is False and b.uids() == [] and b.check(0) == []


def test_day_loss_warns_once_then_hits_once_and_resets_next_day(g):
    b, fake, clock = g
    b.set(0, True, 3, 8)
    assert b.check(0) == [] and b.view(0)["base_equity"] == 1000            # 첫 확인은 기준만 잡는다
    fake.now = snap(978)
    assert [p["tag"] for p in b.check(0)] == ["guard:loss"] and b.check(0) == []
    fake.now = snap(970)
    out = b.check(0)
    assert "넘었습니다" in out[0]["title"] and "-3.00%" in out[0]["body"] and b.check(0) == []
    fake.now = snap(990)
    b.check(0)
    fake.now = snap(960)
    assert b.check(0) == []                                                  # 되돌아왔다 다시 넘어도 하루 한 번
    clock.t += DAY
    assert b.check(0) == [] and b.view(0)["base_equity"] == 960              # 날이 바뀌면 그날 자산이 새 기준
    clock.t += 1
    fake.now = snap(930)
    assert "넘었습니다" in b.check(0)[0]["title"]


def test_day_starts_at_korean_midnight(g):
    b, fake, clock = g
    clock.t = NOW - NOW % DAY + 15 * 3_600_000 - 1                           # 23:59:59.999
    b.set(0, True, 3, 8)
    b.check(0)
    fake.now, clock.t = snap(900), clock.t + 1
    assert b.check(0) == [] and b.view(0)["base_equity"] == 900


def test_missing_equity_is_not_zero_and_rebase(g):
    b, fake, _ = g
    b.set(0, True, 3, 8)
    fake.now = snap(None)
    assert b.check(0) == [] and b.view(0)["base_equity"] is None and b.view(0)["last"]["loss_pct"] is None
    fake.now = snap(1000)
    b.check(0)
    fake.now = snap(None)
    assert b.check(0) == []
    fake.now = snap(500)                                                     # 절반을 출금한 날
    b.rebase(0)
    assert b.check(0) == [] and b.view(0)["base_equity"] == 500


def test_existing_positions_and_orders_are_reported_once_until_fixed(g):
    b, fake, _ = g
    fake.now = snap(1000, [pos()], [order()])
    b.set(0, True, 3, 8)
    out = b.check(0)
    assert len(out) == 1 and "2건" in out[0]["title"]
    assert "AAA 롱: 8% 자리 9.2, 자산의 8%" in out[0]["body"] and "BBB 숏 예약 2: 8% 자리 2.16, 자산의 8%" in out[0]["body"]
    assert b.check(0) == []
    fake.now = snap(1000, [pos(sl="9.2")], [])
    assert b.check(0) == [] and b.view(0)["last"]["issues"] == []
    fake.now = snap(1000, [pos()], [])
    assert "1건" in b.check(0)[0]["title"]                                    # 손절이 사라지면 다시 알린다


def test_stop_detection():
    def keys(**kw):
        return [(x["key"], x["qty"], x.get("partial")) for x in issues(snap(1000, **kw), 8)]
    half = order("S", "AAAUSDT", "Sell", "0", "50", reduceOnly=True, triggerPrice="9")
    assert keys(positions=[pos()], orders=[half]) == [("p|AAAUSDT|long", 50.0, True)]                        # 절반만 걸려 있다
    assert keys(positions=[pos()], orders=[half | {"qty": "100"}]) == []
    assert keys(positions=[pos()], orders=[half | {"qty": "100", "triggerPrice": "11"}]) == [("p|AAAUSDT|long", 100.0, False)]      # 익절은 손절이 아니다
    assert keys(positions=[pos(side="Sell")], orders=[half | {"side": "Buy", "qty": "100", "triggerPrice": "11"}]) == []
    assert keys(positions=[pos(size="0")]) == []
    assert keys(orders=[order(stopLoss="2.2")]) == [] and keys(orders=[order(reduceOnly=True)]) == []
    assert keys(orders=[order(cumExecQty="200")]) == [("o|O1", 300.0, None)]
    late = issues(snap(None, [pos(side="Sell", mark="12")]), 8)[0]
    assert late["passed"] and late["loss_pct"] is None and late["stop"] == pytest.approx(10.8)


def test_read_failure_alerts_once_and_recovers(g):
    b, fake, _ = g
    b.set(0, True, 3, 8)
    fake.fail = "바이비트에 연결하지 못했습니다(ConnectTimeout)"
    got = [len(b.check(0)) for _ in range(GuardCfg().fail_alert + 3)]
    assert sum(got) == 1 and got[GuardCfg().fail_alert - 1] == 1 and b.view(0)["last"]["error"]
    fake.fail = None
    b.check(0)
    assert b.view(0)["last"]["error"] is None


def test_bad_settings_and_missing_key(g):
    b, *_ = g
    for bad in ((0, 8), (3, 0), (float("nan"), 8), (3, 51), (float("inf"), 8)):
        with pytest.raises(JournalError):
            b.set(0, True, *bad)
    with pytest.raises(JournalError, match="키"):
        b.set(7, True, 3, 8)


def test_reads_only_and_never_touches_order_module(cfg):
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"retCode": 0, "result": {"list": [{"totalEquity": "12.5"}] if "wallet" in req.url.path else []}})
    r = GuardReader(KEY, SECRET, cfg.live.journal, httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(handler)))
    assert r.snapshot("linear", "USDT") == {"equity": 12.5, "positions": [], "orders": []}
    assert {m for m, _ in seen} == {"GET"} and len(seen) == 3
    tree = ast.parse(Path(guard_mod.__file__).read_text(encoding="utf-8"))
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any("trade" in m for m in mods if m)                           # 주문 모듈을 가져오지 않는다


def test_routes_closed_when_server_switch_is_off(cfg, tmp_path):
    admin, *_ = _setup(cfg, tmp_path)
    assert admin.app.state.guard is None and admin.get("/api/guard").status_code == 404


def test_routes(cfg, tmp_path):
    hdr = {"X-Requested-With": "coin-radar"}
    body = {"on": True, "day_loss_pct": 3, "stop_pct": 8}
    cfg.live.journal.guard.enabled = True
    admin, user, *_ = _setup(cfg, tmp_path)
    assert user.get("/api/guard").status_code == 404 and user.put("/api/guard", json=body, headers=hdr).status_code == 404
    assert admin.get("/api/guard").json()["on"] is False
    assert admin.put("/api/guard", json=body).status_code == 403                             # 화면 머리말이 없으면 거절
    assert admin.put("/api/guard", json=body, headers=hdr).status_code == 422                # 키가 없다
    st, fake = admin.app.state, Fake()
    st.journal._factory = lambda k, s: FakeReader(_info())
    st.journal.set_key(0, KEY, SECRET)
    st.guard._factory = lambda k, s: fake
    fake.now = snap(1000, [pos()])
    assert admin.put("/api/guard", json=body, headers=hdr).json()["on"] is True
    assert st.guard_check() == 1 and admin.get("/api/guard").json()["last"]["issues"][0]["symbol"] == "AAAUSDT"
    assert admin.post("/api/guard/rebase", headers=hdr).json()["base_equity"] is None
    assert admin.put("/api/guard", json=body | {"on": False}, headers=hdr).json()["last"] is None and st.guard_check() == 0
