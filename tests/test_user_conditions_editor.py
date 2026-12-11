"""검색조건 추가(사용자조건N)·직접 조합·지표 항목·근거 변동 알림. 데이터는 전부 모의다."""
from __future__ import annotations

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live import conditions as uc
from app.storage.parquet_store import ParquetStore

from conftest import T0
from test_auth import _auth
from test_conditions import _row
from test_live_agent import SYM, _agent, ticker

H1 = uc.H1
SPEC = {"kind": "custom", "top": 3, "min_turnover_24h_usdt": 1_000_000,
        "rules": [{"field": "chg_1h", "op": ">=", "value": 2}, {"field": "oi_chg_1h", "op": ">=", "value": 1}],
        "rank_by": "chg_1h"}


def test_store_seeds_yaml_and_numbers_new_conditions(cfg):
    s = uc.ConditionStore(cfg)
    assert [c.id for c in s.items()] == ["u1", "u2"]
    c3 = s.add(SPEC)
    assert (c3.id, c3.name) == ("u3", "사용자조건3") and c3.desc == "1시간 등락 ≥ 2% · 미결제약정 1시간 변화 ≥ 1%"
    c4 = s.add(SPEC | {"name": "내 기법", "desc": "직접 쓴 설명"})
    assert (c4.id, c4.name, c4.desc) == ("u4", "내 기법", "직접 쓴 설명")
    s.hide("u3")
    assert [c.id for c in s.items()] == ["u1", "u2", "u4"] and s.get("u3").id == "u3"     # 숨겨도 기록은 남는다
    assert s.next_id()[0] == "u5"                                                           # 번호를 다시 쓰지 않는다
    s.update("u4", {"top": 7, "rules": [{"field": "rsi", "op": "<=", "value": 40}]})
    s.close()
    s2 = uc.ConditionStore(cfg)                                                             # 다시 열어도 그대로(설정 파일로 덮지 않음)
    assert s2.get("u4").top == 7 and s2.get("u4").rules[0].field == "rsi" and len(s2.items()) == 3


@pytest.mark.parametrize("bad", [
    {"rules": []},
    {"rules": [{"field": "nope", "op": ">=", "value": 1}]},
    {"rules": [{"field": "rsi", "op": ">=", "value": 150}]},
    {"rules": [{"field": "chg_1h", "op": "==", "value": 1}]},
    {"rules": [{"field": "chg_1h", "op": ">=", "value": float("nan")}]},
    {"rank_by": "nope"}, {"top": 0}, {"top": 500}, {"min_turnover_24h_usdt": -1}, {"kind": "magic"},
])
def test_bad_conditions_are_rejected(cfg, bad):
    s = uc.ConditionStore(cfg)
    with pytest.raises(ValueError):                    # pydantic 검증 오류도 ValueError 의 한 종류다
        s.add(SPEC | bad)
    assert len(s.items()) == 2


def test_custom_scan_filters_ranks_and_skips_missing(cfg):
    c = uc.validate(uc.UserCondition.model_validate(SPEC | {"id": "t", "name": "t"}))
    rows = [_row("AUSDT", chg_1h=3.0), _row("BUSDT", chg_1h=5.0), _row("CUSDT", chg_1h=1.0),      # C: 1시간 등락 미달
            _row("DUSDT", chg_1h=9.0, oi_chg_1h=None), _row("EUSDT", chg_1h=9.0, turnover_24h=10),  # 결측·거래대금 미달
            _row("FUSDT", chg_1h=9.0, stale=True)]
    got = uc.custom_scan(rows, c)
    assert [r["symbol"] for r in got] == ["BUSDT", "AUSDT"] and got[0]["metrics"]["chg_1h"] == 5.0


def _bars_df(closes: list[float], end: int) -> pl.DataFrame:
    n = len(closes)
    opens = [closes[0]] + closes[:-1]
    return pl.DataFrame({"open_time": [end - (n - 1 - i) * H1 for i in range(n)], "open": opens,
                         "high": [max(o, c) * 1.001 for o, c in zip(opens, closes)],
                         "low": [min(o, c) * 0.999 for o, c in zip(opens, closes)], "close": closes,
                         "turnover": [1000.0 + i for i in range(n)]})


def test_ta_values_from_confirmed_bars(cfg):
    t, fb = cfg.research.ta, cfg.user_conditions.ta_flow_bars
    up = uc.ta_values(_bars_df([100 * 1.002 ** i for i in range(300)], T0), t, fb)
    assert up["rsi"] == 100.0 and up["ma_align"] == 1 and up["ma_fast_gap_pct"] > 0 and up["high_gap_pct"] > 0
    assert up["flow_up_bars"] == fb and up["flow_rise_pct"] > 0 and up["macd_hist_pct"] is not None
    down = uc.ta_values(_bars_df([100 * 0.998 ** i for i in range(300)], T0), t, fb)
    assert down["rsi"] == 0.0 and down["ma_align"] == -1 and down["bb_pctb"] < 0.5
    short = uc.ta_values(_bars_df([100.0 + i for i in range(30)], T0), t, fb)      # 봉이 모자라면 그 항목만 None
    assert short["ma_long_gap_pct"] is None and short["ma_align"] is None and short["rsi"] is None
    assert short["ma_fast_gap_pct"] is not None and short["high_gap_pct"] is None
    assert set(up) == set(uc.TA_FIELDS)


def _store_bars(cfg, sym: str, closes: list[float], end: int) -> None:
    df = _bars_df(closes, end).with_columns(
        symbol=pl.lit(sym), close_time=pl.col("open_time") + H1 - 1, volume=pl.lit(1.0),
        available_at=pl.col("open_time") + H1, ingested_at=pl.lit(end), source=pl.lit("test"))
    store = ParquetStore(cfg)
    have = store.read("kline", sym)
    cols = have.columns if have is not None else None
    store.upsert("kline", sym, df if cols is None else df.select(cols))


def test_custom_condition_with_indicators_scans_stored_bars(cfg):
    now = T0 + 400 * H1
    _store_bars(cfg, "AUSDT", [100 * 1.002 ** i for i in range(300)], now - H1)       # 정배열
    _store_bars(cfg, "BUSDT", [100 * 0.998 ** i for i in range(300)], now - H1)       # 역배열
    _store_bars(cfg, "CUSDT", [100 * 1.002 ** i for i in range(300)], now - 30 * H1)  # 마지막 봉이 오래됨 → 판단 불가
    ta = uc.store_ta(cfg, now=lambda: now)
    assert ta("AUSDT")["ma_align"] == 1 and ta("CUSDT") is None and ta("ZZZUSDT") is None
    c = uc.validate(uc.UserCondition.model_validate({
        "id": "t", "name": "t", "kind": "custom", "top": 5, "min_turnover_24h_usdt": 0, "rank_by": "rsi",
        "rules": [{"field": "ma_align", "op": ">=", "value": 1}, {"field": "chg_1h", "op": ">=", "value": 1}]}))
    rows = [_row(s) for s in ("AUSDT", "BUSDT", "CUSDT", "DUSDT")]
    got = uc.scan(cfg, c, rows, ta=ta)
    assert [r["symbol"] for r in got] == ["AUSDT"] and got[0]["metrics"]["ma_align"] == 1
    assert uc.custom_scan(rows, c, None) == []                                         # 지표를 못 구하면 아무것도 뽑지 않는다
    chk = uc.check(c, _row("BUSDT"), ta=ta)
    assert chk["ok"] is False and [i["label"] for i in chk["items"] if i["ok"] is False] == [uc.rule_label(c.rules[0])]
    assert uc.check(c, _row("CUSDT"), ta=ta)["ok"] is None


def test_conditions_api_preview_add_run_edit_hide(cfg):
    a = _agent(cfg)
    a.rows = {r["symbol"]: r for r in (_row("AUSDT", chg_1h=3.0), _row("BUSDT", chg_1h=6.0), _row("CUSDT", chg_1h=0.5))}
    c = TestClient(create_app(a, start_agent=False))
    f = c.get("/api/conditions/fields").json()
    assert {"chg_1h", "rsi", "ma_align"} <= {x["key"] for x in f["fields"]} and f["next"] == {"id": "u3", "name": "사용자조건3"}
    assert f["blocks"] and all(r["field"] in {x["key"] for x in f["fields"]} for b in f["blocks"] for r in b["rules"])
    p = c.post("/api/conditions/preview", json=SPEC)
    assert p.status_code == 200 and [x["symbol"] for x in p.json()["picks"]] == ["BUSDT", "AUSDT"]
    assert len(c.get("/api/conditions").json()) == 2 and uc.PickLog(cfg.resolve(cfg.live.events_db)).all() == []   # 미리보기는 저장·기록 안 함
    assert c.post("/api/conditions/preview", json=SPEC | {"rules": [{"field": "x", "op": ">=", "value": 1}]}).status_code == 422
    assert c.post("/api/conditions", json=SPEC | {"top": 0}).status_code == 422
    r = c.post("/api/conditions", json=SPEC)
    assert r.status_code == 200 and r.json()["id"] == "u3" and r.json()["name"] == "사용자조건3"
    run = c.post("/api/conditions/u3/run").json()
    assert [x["symbol"] for x in run["picks"]] == ["BUSDT", "AUSDT"]
    assert [(x["cond"], x["kind"]) for x in uc.PickLog(cfg.resolve(cfg.live.events_db)).all()] == [("u3", "scan")] * 2
    assert c.put("/api/conditions/u3", json={"top": 1}).json()["top"] == 1
    assert len(c.post("/api/conditions/u3/run").json()["picks"]) == 1
    assert c.put("/api/conditions/zz", json={"top": 1}).status_code == 404
    assert c.delete("/api/conditions/u3").status_code == 200 and c.post("/api/conditions/u3/run").status_code == 404
    assert [x["id"] for x in c.get("/api/conditions").json()] == ["u1", "u2"]
    assert c.get("/api/conditions/fields").json()["next"]["id"] == "u4"


def test_condition_editing_is_behind_the_lock(cfg):
    c = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg)))
    assert c.get("/api/conditions/fields").status_code == 401
    assert c.post("/api/conditions/preview", json=SPEC).status_code == 401
    assert c.post("/api/conditions", json=SPEC).status_code == 401
    assert c.put("/api/conditions/u1", json={"top": 1}).status_code == 401
    assert c.delete("/api/conditions/u1").status_code == 401
    assert c.patch(f"/api/watch/{SYM}", json={"note": "x"}).status_code == 401


def test_basis_change_alerts_name_the_item_that_changed(cfg):
    """조건으로 찾아 추적한 종목: 근거 항목이 벗어나거나 다시 충족되면 그 항목을 짚어 알린다."""
    a = _agent(cfg)
    c3 = a.conds.add(SPEC)
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    good = _row(SYM, chg_1h=3.0, oi_chg_1h=2.0) | {"price": 100.0}
    a.rows[SYM] = good
    v = a.add_watch(SYM, 100.0, cond=c3.id, focus=["watch_cond_off"])
    assert v["alerts"] == [] and not any(e["rule"] == "watch_cond_off" for e in a.events.recent(10, SYM))
    assert a.watch.items[SYM].basis and all(a.watch.items[SYM].basis.values())

    def step(row, t):
        a.rows[SYM] = row
        a.watch_slow_check([SYM], news=False)
        evs: list[dict] = []
        a._watch_tick(t, evs)
        return [e for e in evs if e["rule"] == "watch_cond_off"]

    evs = step(good | {"oi_chg_1h": -0.5}, now + 1000)                       # 근거 하나가 벗어남
    assert len(evs) == 1 and evs[0]["notify"]
    assert "벗어남: 미결제약정 1시간 변화 ≥ 1%" in evs[0]["message"] and "지금 2/3 항목 충족" in evs[0]["message"]
    assert step(good | {"oi_chg_1h": -0.6}, now + 2000) == []               # 상태가 그대로면 다시 알리지 않는다
    assert step(good | {"oi_chg_1h": None}, now + 3000) == []               # 결측은 변동으로 치지 않는다
    evs = step(good | {"oi_chg_1h": -0.6, "chg_1h": 0.5}, now + 4000)       # 다른 근거가 추가로 벗어남
    assert len(evs) == 1 and "1시간 등락 ≥ 2%" in evs[0]["message"] and "미결제약정" not in evs[0]["message"].split("지금")[0]
    late = now + cfg.live.alerts.cooldown_min * 60_000 + 5000
    evs = step(good, late)                                                   # 둘 다 회복
    assert len(evs) == 1 and "다시 충족" in evs[0]["message"] and "지금 3/3 항목 충족" in evs[0]["message"]
    for bad in ("매도", "매수하", "확률", "예측"):
        assert bad not in evs[0]["message"]
    # 재시작해도 근거 상태가 남아 같은 알림을 되풀이하지 않는다
    a2 = _agent(cfg)
    assert a2.watch.items[SYM].basis == a.watch.items[SYM].basis
    # 중점 항목에서 빼면 화면에는 보이되 알림은 없다
    a.update_watch(SYM, focus=["watch_stop"])
    assert step(good | {"chg_1h": 0.1}, late + cfg.live.alerts.cooldown_min * 60_000 + 1000) == []
    assert "watch_cond_off" in a.watch_view[SYM]["on"] and a.watch_view[SYM]["alerts"] == []
