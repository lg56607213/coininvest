"""사용자조건(급등·점진 매수세) 판정·기록·사후 대조 테스트. 데이터는 전부 모의다."""
from __future__ import annotations

from app.live.conditions import (H1, PickLog, gradual_metrics, gradual_scan, outcome, summarize, surge_scan)

from conftest import T0


def _row(sym, **kw):
    base = dict(symbol=sym, price=1.0, stale=False, eligible=True, turnover_24h=5e6, chg_5m=0.5, chg_1h=2.0,
                chg_24h=10.0, rvol_1h_recent=3.0, rvol_5m_recent=2.0, oi_chg_1h=3.0,
                funding=0.0001, funding_high=0.0007)
    return base | kw


def test_config_has_named_conditions(cfg):
    u1, u2 = cfg.user_conditions.get("u1"), cfg.user_conditions.get("u2")
    assert (u1.name, u1.kind, u2.name, u2.kind) == ("사용자조건1", "surge", "사용자조건2", "gradual")
    assert u1.desc and u2.desc


def test_surge_filters_and_ranks(cfg):
    c = cfg.user_conditions.get("u1")
    rows = [_row("AUSDT"), _row("BUSDT", rvol_1h_recent=50.0),            # B 가 더 강함
            _row("CUSDT", chg_5m=-0.1),                                     # 5분 하락 → 제외
            _row("DUSDT", oi_chg_1h=-1.0),                                  # OI 감소 → 제외
            _row("EUSDT", funding=0.001),                                   # 펀딩 과열 → 제외
            _row("FUSDT", turnover_24h=1e5),                                # 거래대금 부족 → 제외
            _row("GUSDT", stale=True), _row("HUSDT", oi_chg_1h=None)]       # 지연·결측 → 제외
    assert [r["symbol"] for r in surge_scan(rows, c)] == ["BUSDT", "AUSDT"]


def _bars(closes, opens=None, turnover=None):
    opens = opens or [closes[0]] + closes[:-1]
    turnover = turnover or [100.0 + i for i in range(len(closes))]
    return [dict(open=o, close=c, low=min(o, c) * 0.99, high=max(o, c) * 1.01, turnover=t)
            for o, c, t in zip(opens, closes, turnover)]


def test_gradual_metrics(cfg):
    c = cfg.user_conditions.get("u2")
    steady = [1.0 * 1.005 ** i for i in range(1, 13)]                       # 12봉 연속 +0.5%
    ois = [100.0 + i for i in range(13)]
    m = gradual_metrics(_bars(steady, opens=[1.0] + steady[:-1]), ois, c)
    assert m["ok"] and m["up_bars"] == 12 and m["oi_up_hours"] == 12 and m["higher_low"]
    spike = [1.0] * 11 + [1.10]                                             # 한 방 +10%
    assert not gradual_metrics(_bars(spike), ois, c)["ok"]
    flat_oi = [100.0] * 13
    assert not gradual_metrics(_bars(steady, opens=[1.0] + steady[:-1]), flat_oi, c)["ok"]
    assert gradual_metrics(_bars(steady[:5]), ois, c) is None               # 표본 부족 → 판단 불가


def test_gradual_scan_uses_fetch_and_prefilter(cfg):
    c = cfg.user_conditions.get("u2")
    steady = [1.0 * 1.005 ** i for i in range(1, 13)]
    good = (_bars(steady, opens=[1.0] + steady[:-1]), [100.0 + i for i in range(13)])
    calls = []

    def fetch(sym):
        calls.append(sym)
        return None if sym == "NUSDT" else good
    rows = [_row("AUSDT"), _row("NUSDT"), _row("XUSDT", rvol_1h_recent=20.0)]   # X: 폭발 → 사전 제외
    out = gradual_scan(rows, c, fetch)
    assert [r["symbol"] for r in out] == ["AUSDT"] and calls == ["AUSDT", "NUSDT"]


def test_outcome_and_summary():
    ts = T0
    bars = [dict(open_time=ts + i * H1, close_time=ts + (i + 1) * H1, open=1.0, high=1.0 + 0.01 * (i + 1),
                 low=0.95, close=1.0 + 0.01 * (i + 1)) for i in range(24)]
    o = outcome(1.0, ts, bars, [4, 24], now=ts + 25 * H1)
    assert o["ret_4h"] == 4.0 and o["ret_24h"] == 24.0 and o["max_down_pct"] == -5.0
    pending = outcome(1.0, ts, bars[:3], [4, 24], now=ts + 3 * H1)
    assert pending["ret_4h"] is None and pending["ret_24h"] is None
    s = summarize([{"cond": "u1", **o}, {"cond": "u1", "ret_4h": -2.0, "ret_24h": None}], [4, 24])
    assert s["u1"]["picks"] == 2 and s["u1"]["4h"] == {"n": 2, "up_ratio": 50.0, "mean": 1.0, "median": 1.0}
    assert s["u1"]["24h"]["n"] == 1


def test_picklog(tmp_path):
    b = PickLog(tmp_path / "e.sqlite")
    b.add(T0, "u2", "entry", "CAPUSDT", 0.107)
    b.add(T0 + 1, "u1", "scan", "AUSDT", 1.0, 1, {"chg_1h": 2.0})
    b.close()
    rows = PickLog(tmp_path / "e.sqlite").all()
    assert [(r["cond"], r["kind"], r["symbol"]) for r in rows] == [("u2", "entry", "CAPUSDT"), ("u1", "scan", "AUSDT")]
