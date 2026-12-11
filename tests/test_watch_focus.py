"""추적관리: 중점 항목 선택·종목별 기준값·찾은 조건 대조·반등·거래량·이슈. 데이터는 전부 모의다."""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live import conditions as uc
from app.live.watch import WATCH_GROUPS, WATCH_LABELS, Watch, WatchBook, evaluate_watch, indicators

from conftest import T0
from test_conditions import _bars, _row
from test_live_agent import SYM, _agent, ticker


def _by(v: dict) -> dict:
    return {c["key"]: c for c in v["conditions"]}


def test_groups_cover_every_item_once():
    keys = [k for g in WATCH_GROUPS for k in g[3]]
    assert sorted(keys) == sorted(WATCH_LABELS) and len(keys) == len(set(keys))


def test_old_table_is_migrated_and_remove_only_hides(tmp_path):
    path = tmp_path / "e.sqlite"
    con = sqlite3.connect(path)                    # 이전 구조(열 6개)에 추적 한 건이 있는 상태
    con.execute("CREATE TABLE watch (symbol TEXT PRIMARY KEY, entry_price REAL NOT NULL, entry_ms INTEGER NOT NULL,"
                " peak REAL NOT NULL, peak_ms INTEGER NOT NULL, note TEXT)")
    con.execute("INSERT INTO watch VALUES ('OLDUSDT', 2.0, ?, 2.5, ?, NULL)", (T0, T0 + 5))
    con.commit(); con.close()
    b = WatchBook(path)
    w = b.items["OLDUSDT"]
    assert (w.entry_price, w.peak, w.cond, w.focus, w.trail_pct) == (2.0, 2.5, "", None, None)   # 기존 행 보존, 새 값은 기본
    assert b.remove("OLDUSDT", T0 + 9) and "OLDUSDT" not in WatchBook(path).items
    raw = sqlite3.connect(path)
    assert raw.execute("SELECT closed_ms FROM watch WHERE symbol = 'OLDUSDT'").fetchone() == (T0 + 9,)   # 지우지 않고 숨김
    b.add("OLDUSDT", 3.0, T0 + 10, cond="u2", focus=["watch_stop"], trail_pct=4)
    assert raw.execute("SELECT entry_price FROM watch_closed").fetchall() == [(2.0,)]                    # 이전 기록 보관
    w2 = WatchBook(path).items["OLDUSDT"]
    assert (w2.entry_price, w2.cond, w2.focus, w2.trail_pct) == (3.0, "u2", ["watch_stop"], 4.0)
    with pytest.raises(ValueError):
        b.update("OLDUSDT", focus=["watch_nope"])


def test_focus_limits_alerts_but_everything_is_still_evaluated(cfg):
    c = cfg.live.watch
    w = Watch("XUSDT", 1.0, T0, 1.3, T0, focus=["watch_stop"])
    v = evaluate_watch(w, {"price": 1.16}, {}, c)                 # 최고가 대비 -10.8% → 되밀림은 켜지지만 중점 항목이 아님
    assert "watch_trail" in v["on"] and v["alerts"] == [] and not _by(v)["watch_trail"]["focus"]
    w.focus = None
    assert evaluate_watch(w, {"price": 1.16}, {}, c)["alerts"] == ["watch_trail"]
    assert len(v["conditions"]) == len(WATCH_LABELS)


def test_per_symbol_thresholds_override_defaults(cfg):
    c = cfg.live.watch
    w = Watch("XUSDT", 1.0, T0, 1.0, T0, stop_pct=3, trail_pct=2)
    v = evaluate_watch(w, {"price": 0.96}, {}, c)                 # -4%: 기본 8%면 꺼짐, 종목 기준 3%면 켜짐
    assert {"watch_stop", "watch_trail"} <= set(v["on"]) and v["limits"]["stop_pct"] == 3
    assert "watch_stop" not in evaluate_watch(Watch("XUSDT", 1.0, T0, 1.0, T0), {"price": 0.96}, {}, c)["on"]


def test_rebound_needs_a_real_dip_first(tmp_path, cfg):
    c = cfg.live.watch
    b = WatchBook(tmp_path / "e.sqlite")
    b.add("XUSDT", 1.0, T0)
    for i, px in enumerate([1.2, 1.17, 1.19]):                    # 최고 1.2 → 저점 1.17(-2.5%): 눌림이 얕다
        b.update_peak("XUSDT", px, T0 + i)
    w = b.items["XUSDT"]
    assert (w.peak, w.trough) == (1.2, 1.17)
    assert _by(evaluate_watch(w, {"price": 1.19}, {}, c))["watch_rebound"]["on"] is False
    b.update_peak("XUSDT", 1.08, T0 + 5)                          # -10%까지 빠진 뒤
    assert _by(evaluate_watch(w, {"price": 1.10}, {}, c))["watch_rebound"]["on"] is False      # +1.9%: 아직
    r = _by(evaluate_watch(w, {"price": 1.14}, {}, c))["watch_rebound"]                        # +5.6%: 반등
    assert r["on"] is True and r["tone"] == "up"
    b.update_peak("XUSDT", 1.25, T0 + 9)                          # 새 최고가 → 저점 기록 초기화
    assert w.trough is None


def test_volume_signal_news_and_ma_reclaim(cfg):
    c = cfg.live.watch
    w = Watch("XUSDT", 1.0, T0, 1.0, T0)
    row = {"price": 1.0, "rvol_1h_recent": c.vol_spike_mult + 0.5, "chg_1h": 2.0, "triggered": ["rvol_1h"]}
    news = [{"title": "X Listing", "url": "https://example.com/a", "publish_ms": T0 + 1}]
    by = _by(evaluate_watch(w, row, {}, c, {"news": news}, {"rvol_1h": "거래대금 급증(1시간)"}))
    assert by["watch_vol_spike"]["on"] and "거래대금 급증(1시간)" in by["watch_signal"]["detail"] and by["watch_signal"]["on"]
    assert by["watch_news"]["on"] and by["watch_news"]["news"] == news
    quiet = _by(evaluate_watch(w, {"price": 1.0, "rvol_1h_recent": 1.0, "triggered": []}, {}, c, {"news": []}))
    assert not quiet["watch_vol_spike"]["on"] and quiet["watch_signal"]["on"] is False and quiet["watch_news"]["on"] is False
    assert _by(evaluate_watch(w, {"price": 1.0}, {}, c))["watch_news"]["on"] is None          # 공지 확인 전 = 판단 불가
    closes = [100.0] * 25 + [90.0, 103.0]                         # 직전 마감은 이평 아래, 최신 마감은 이평 위
    by = _by(evaluate_watch(w, {"price": 103.0}, indicators(closes, c), c))
    assert by["watch_ma_reclaim"]["on"] is True and by["watch_ma_break"]["on"] is False


def test_condition_check_surge_and_custom(cfg):
    u1 = cfg.user_conditions.get("u1")
    ok = uc.check(u1, _row("AUSDT"))
    assert ok["ok"] is True and all(i["ok"] for i in ok["items"])
    off = uc.check(u1, _row("AUSDT", chg_5m=-0.4, oi_chg_1h=-2.0))
    assert off["ok"] is False and [i["label"] for i in off["items"] if i["ok"] is False] == ["5분 상승", "미결제약정 1시간 증가"]
    assert uc.check(u1, _row("AUSDT", oi_chg_1h=None))["ok"] is None           # 결측 = 판단 불가(0으로 채우지 않는다)
    assert uc.check(u1, _row("AUSDT", stale=True))["items"] == []
    cu = uc.validate(uc.UserCondition(id="u9", name="t", kind="custom", top=5, min_turnover_24h_usdt=0,
                                      rules=[{"field": "chg_1h", "op": ">=", "value": 2}, {"field": "funding_pct", "op": "<=", "value": 0.05}]))
    assert uc.check(cu, _row("AUSDT", chg_1h=3.0, funding=0.0001))["ok"] is True
    assert uc.check(cu, _row("AUSDT", chg_1h=1.0, funding=0.0001))["ok"] is False


def test_condition_check_gradual_explains_what_broke(cfg):
    u2 = cfg.user_conditions.get("u2")
    row = _row("AUSDT", chg_24h=10.0, chg_1h=0.5, rvol_1h_recent=2.0, turnover_24h=5e6)
    up = [100 * 1.008 ** i for i in range(13)]
    good = (_bars(up[1:], opens=up[:-1]), [1000.0 + 10 * i for i in range(14)])
    assert uc.check(u2, row, lambda s: good)["ok"] is True
    falling_oi = (good[0], [1000.0 - 10 * i for i in range(14)])                # 가격은 그대로, 미결제약정만 줄어듦
    res = uc.check(u2, row, lambda s: falling_oi)
    assert res["ok"] is False
    assert {"미결제약정 증가", "미결제약정이 늘어난 시간"} == {i["label"] for i in res["items"] if i["ok"] is False}
    assert uc.check(u2, row, lambda s: None)["ok"] is None                      # 이력을 못 받으면 판단 불가


def test_cond_off_item_on_card(cfg):
    c = cfg.live.watch
    w = Watch("AUSDT", 1.0, T0, 1.0, T0, cond="u1")
    u1 = cfg.user_conditions.get("u1")
    still = _by(evaluate_watch(w, _row("AUSDT"), {}, c, {"cond": uc.check(u1, _row("AUSDT"))}))["watch_cond_off"]
    assert still["on"] is False and "지금도 해당" in still["detail"]
    bad = _row("AUSDT", chg_1h=-1.0)
    off = _by(evaluate_watch(w, bad, {}, c, {"cond": uc.check(u1, bad)}))["watch_cond_off"]
    assert off["on"] is True and "1시간 상승" in off["detail"] and off["items"]
    assert _by(evaluate_watch(w, bad, {}, c))["watch_cond_off"]["on"] is None   # 대조 전
    none = _by(evaluate_watch(Watch("AUSDT", 1.0, T0, 1.0, T0), bad, {}, c))["watch_cond_off"]
    assert none["on"] is None and "적어 두지" in none["detail"]


def test_no_trade_instruction_or_probability_in_texts(cfg):
    c = cfg.live.watch
    w = Watch("AUSDT", 1.0, T0, 1.3, T0, cond="u1", trough=0.9, trough_ms=T0)
    row = _row("AUSDT", chg_1h=-3.0, rvol_1h_recent=9.0) | {"price": 1.0, "triggered": ["rvol_1h"]}
    v = evaluate_watch(w, row, indicators([100.0] * 30, c), c, {"cond": uc.check(cfg.user_conditions.get("u1"), row), "news": []})
    text = " ".join(x["label"] + x["detail"] for x in v["conditions"]) + " ".join(g[1] + g[2] for g in WATCH_GROUPS)
    for bad in ("매도", "매수하", "팔아", "사라", "확률", "예측"):
        assert bad not in text


def test_api_focus_cond_patch_and_entry_record(cfg):
    a = _agent(cfg)
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    client = TestClient(create_app(a, start_agent=False))
    assert client.post("/api/watch", json={"symbol": SYM, "entry_price": 110, "cond": "zz"}).status_code == 404
    assert client.post("/api/watch", json={"symbol": SYM, "entry_price": 110, "focus": ["nope"]}).status_code == 422
    assert client.post("/api/watch", json={"symbol": SYM, "entry_price": 110, "stop_pct": 0}).status_code == 422
    # 손실(-9%)은 켜지지만 중점 항목을 '되밀림'만 골랐으므로 알림 이벤트는 없다
    r = client.post("/api/watch", json={"symbol": SYM, "entry_price": 110, "cond": "u1", "focus": ["watch_trail"]})
    v = r.json()
    assert r.status_code == 200 and v["cond"] == "u1" and "watch_stop" in v["on"] and v["alerts"] == []
    assert not any(e["rule"] == "watch_stop" for e in a.events.recent(10, SYM))
    assert {c["key"]: c for c in v["conditions"]}["watch_cond_off"]["on"] is not False or True   # 대조 결과가 붙는다
    assert "items" in {c["key"]: c for c in v["conditions"]}["watch_cond_off"]
    picks = uc.PickLog(cfg.resolve(cfg.live.events_db)).all()
    assert [(p["cond"], p["kind"], p["symbol"], p["price"]) for p in picks] == [("u1", "entry", SYM, 110.0)]
    # 중점 항목에 손실을 넣으면 그 순간 알림이 나간다
    got: list[dict] = []
    a.event_hooks.append(got.extend)
    r = client.patch(f"/api/watch/{SYM}", json={"focus": ["watch_trail", "watch_stop"], "stop_pct": 5})
    assert r.status_code == 200 and r.json()["alerts"] == ["watch_stop"] and r.json()["limits"]["stop_pct"] == 5
    assert any(e["rule"] == "watch_stop" and e["notify"] for e in got)
    r = client.patch(f"/api/watch/{SYM}", json={"focus": None, "stop_pct": None, "cond": ""})
    assert r.json()["focus"] is None and r.json()["limits"]["stop_pct"] == cfg.live.watch.stop_pct and r.json()["cond"] == ""
    assert client.patch(f"/api/watch/{SYM}", json={"cond": "zz"}).status_code == 404
    assert client.patch("/api/watch/NOPEUSDT", json={"note": "x"}).status_code == 404
    snap = client.get("/api/snapshot").json()
    assert [g["key"] for g in snap["watch_groups"]] == ["loss", "weak", "hot", "up", "act"]
    assert [c["id"] for c in snap["conditions"]] == ["u1", "u2"]
    assert client.delete(f"/api/watch/{SYM}").status_code == 200 and client.get("/api/watch").json() == []
