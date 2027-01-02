"""리버모어식 모의투자(app.live.livermore) 테스트. 가짜 봉 · 가짜 가격 · 모의 장부만 쓴다. 거래소 주문 없음."""
from __future__ import annotations

import inspect

import pytest

from app.live import livermore
from app.live.livermore import H1, Livermore, pivot
from app.live.paper import PaperBook, PaperError

from test_billing import _setup

T0 = 1_800_000_000_000 // H1 * H1
BTC = "BTCUSDT"


class Clock:
    t = T0 + 20_000

    def __call__(self) -> int:
        return self.t


def _bars(n: int, last: float, base: float = 100.0, vol: float = 2e6, last_vol: float = 1e7, hour: int = T0) -> list[tuple]:
    """base 에서 횡보하다 마지막 봉만 last 로 끝나는 1시간봉. 마지막 하루는 거래대금이 늘어난다."""
    out = [(hour - H1 * i, base * 1.01, base * 0.99, base, last_vol if i <= 24 else vol) for i in range(n, 0, -1)]
    return out[:-1] + [(hour - H1, max(last, base), min(last, base), last, last_vol)]


def _make(cfg, tmp_path):
    clock = Clock()
    book = PaperBook(tmp_path / "p.sqlite", cfg.live.paper, clock)
    c = cfg.live.paper.livermore
    return Livermore(tmp_path / "p.sqlite", c, book, clock), book, clock, c


def _enter(lv, c, last=103.0, btc=101.0):
    n = c.pivot_hours + 1
    return lv.plan(T0, {BTC: _bars(n, btc), "AAAUSDT": _bars(n, last)}, {"AAAUSDT": last, BTC: btc})


def test_pivot_uses_only_earlier_bars_and_needs_enough(cfg):
    c = cfg.live.paper.livermore
    f = pivot(_bars(c.pivot_hours + 1, 103.0), c)
    assert f["side"] == 1 and f["high"] == pytest.approx(101.0) and f["vol_x"] > c.vol_x        # 기준선에 마지막 봉 자신은 들어가지 않는다
    assert pivot(_bars(c.pivot_hours + 1, 100.5), c)["side"] == 0 and pivot(_bars(c.pivot_hours + 1, 97.0), c)["side"] == -1
    assert pivot(_bars(c.pivot_hours, 103.0), c) is None


def test_starts_small_adds_only_in_profit_and_trails(cfg, tmp_path):
    lv, book, clock, c = _make(cfg, tmp_path)
    t, = _enter(lv, c)
    first, eq = t["fill_price"], book.c.start_equity_usdt
    full = eq * c.full_pct / 100
    assert t["side"] == "long" and t["qty"] * first == pytest.approx(full * c.parts[0]) and t["stop"] == pytest.approx(first * (1 - c.stop_pct / 100))
    with pytest.raises(PaperError):
        book.add(t["id"], 1, first * 0.99)                                                 # 손해일 때는 더할 수 없다
    assert lv.step({"AAAUSDT": first * 0.95}) == []
    p = first * 1.051
    assert [e["what"] for e in lv.step({"AAAUSDT": p})] == ["add2"]
    t, = book.batch("livermore")
    assert t["qty"] * t["fill_price"] == pytest.approx(full * (c.parts[0] + c.parts[1])) and first < t["fill_price"] < p * 1.001
    assert t["stop"] == pytest.approx(p * (1 + c.slip_pct / 100) * (1 - c.stop_pct / 100))
    assert lv.step({"AAAUSDT": p}) == []                                                   # 같은 가격에서 두 번 더하지 않는다
    assert [e["what"] for e in lv.step({"AAAUSDT": first * 1.16})] == ["add3", "add4"]       # 두 칸을 건너뛰면 둘 다 더한다
    lv.step({"AAAUSDT": first * 1.5})
    lv.step({"AAAUSDT": first * 1.4})
    t, = book.batch("livermore")
    assert t["stop"] == pytest.approx(first * 1.5 * (1 - c.trail_pct / 100)) and t["margin_usdt"] == pytest.approx(full / c.leverage, rel=0.01)
    ev, = book.step({"AAAUSDT": first * 1.27})
    t = ev["trade"]
    assert ev["what"] == "trail" and t["status"] == "closed" and t["realized_usdt"] > 0
    adds = [x for x in t["legs"] if x["reason"] == "add"]
    cost = t["qty"] * t["fill_price"]
    out = first * 1.27 * (1 - c.slip_pct / 100)
    assert len(adds) == 3 and cost == pytest.approx(full, rel=1e-6)
    assert t["realized_usdt"] == pytest.approx(t["qty"] * out - cost - (t["qty"] * out + cost) * book.c.fee_pct / 100)


def test_short_side_mirrors(cfg, tmp_path):
    lv, book, clock, c = _make(cfg, tmp_path)
    t, = _enter(lv, c, last=97.0, btc=99.0)
    assert t["side"] == "short" and t["stop"] > t["fill_price"]
    assert [e["what"] for e in lv.step({"AAAUSDT": t["fill_price"] * 0.949})] == ["add2"]
    ev, = book.step({"AAAUSDT": t["fill_price"] * 1.06})
    assert ev["what"] == "trail" and ev["trade"]["realized_usdt"] < 0


def test_market_direction_gaps_cooldown_and_idle(cfg, tmp_path):
    lv, book, clock, c = _make(cfg, tmp_path)
    assert _enter(lv, c, btc=99.0) == [] and lv.last["direction"] == "short"                # 시장이 아래면 위로 넘은 종목을 사지 않는다
    n = c.pivot_hours + 1
    holed = _bars(n + 1, 103.0)
    del holed[50]
    assert lv.plan(T0, {BTC: _bars(n, 101.0), "AAAUSDT": holed}, {"AAAUSDT": 103.0}) == [] and lv.last["skipped"] == 1
    assert lv.plan(T0, {BTC: [], "AAAUSDT": _bars(n, 103.0)}, {"AAAUSDT": 103.0}) == [] and lv.last["direction"] is None
    assert lv.plan(T0, {BTC: _bars(n, 101.0), "AAAUSDT": _bars(n, 103.0)}, {}) == []         # 실시간 가격이 없으면 들어가지 않는다
    t, = _enter(lv, c)
    assert _enter(lv, c) == [] and "들고 있거나" in lv.last["picks"][0]["why"]
    clock.t += int(c.idle_hours * H1)
    ev, = lv.step({"AAAUSDT": t["fill_price"] * 0.99})
    assert ev["what"] == "idle" and ev["trade"]["exit_reason"] == "idle"
    assert _enter(lv, c) == []                                                              # 정리한 지 하루가 안 됐다
    clock.t += int(c.cooldown_hours * H1) + 1
    assert len(_enter(lv, c)) == 1


def test_due_once_per_hour_and_never_late(cfg, tmp_path):
    lv, book, clock, c = _make(cfg, tmp_path)
    assert lv.due(T0 + 1000) is None and lv.due(T0 + 20_000) == T0 and lv.due(T0 + int(c.fresh_min * 60_000) + 1) is None
    lv.plan(T0, {}, {})
    assert lv.due(T0 + 30_000) is None and lv.due(T0 + H1 + 20_000) == T0 + H1


def test_switch_is_off_first_and_primary_admin_only(cfg, tmp_path):
    admin, user, *_ = _setup(cfg, tmp_path)
    url = "/api/paper/livermore"
    assert admin.get(url).json()["enabled"] is False and user.get(url).status_code == 404 and user.put(url, json={"enabled": True}).status_code == 404
    assert admin.put(url, json={"enabled": True}).json()["enabled"] is True and admin.app.state.livermore.enabled
    now = T0 + 20_000
    admin.app.state.livermore_tick(now)                                                     # 봉이 없으면 들어가지 않고 까닭을 남긴다
    assert "시장 방향을 알 수 없어" in admin.get(url).json()["last"]["note"]


def test_never_touches_the_order_module():
    src = inspect.getsource(livermore)
    assert "app.live.trade" not in src.split('"""', 2)[2] and "anthropic" not in src.lower()
