"""실시간 감시 에이전트 테스트. 여기의 메시지·데이터는 모두 모의(mock) 데이터이며 실제 시장 데이터가 아니다.
메시지 형식은 2026-12-11 Bybit 공개 WS 실측 형식을 따른다."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.collectors.bybit_public import KLINE_SCHEMA, FUNDING_SCHEMA
from app.live.agent import Agent
from app.live.baseline import compute_baselines
from app.live.events import EventLog
from app.live.signals import describe, evaluate
from app.live.state import H1, M3, M5, MarketState
from app.live.stream import StreamConnection, args_chars, build_topics, chunk_topics
from app.storage.parquet_store import ParquetStore

from conftest import T0

SYM = "AAAUSDT"


# ---- 모의 메시지 ---------------------------------------------------------------
def ticker(sym=SYM, typ="snapshot", ts=T0, **fields):
    base = {"symbol": sym}
    if typ == "snapshot":
        base |= {"lastPrice": "100", "prevPrice1h": "100", "price24hPcnt": "0.01", "turnover24h": "50000000",
                 "openInterest": "1000", "openInterestValue": "100000", "fundingRate": "0.0001",
                 "nextFundingTime": str(T0 + 8 * H1)}
    base |= {k: str(v) for k, v in fields.items()}
    return {"topic": f"tickers.{sym}", "type": typ, "ts": ts, "data": base, "cs": 1}


def kline(interval, start, turnover, confirm=False, sym=SYM, close=100.0, ts=None):
    iv = int(interval) * 60_000
    return {"topic": f"kline.{interval}.{sym}", "type": "snapshot", "ts": ts or start + 1,
            "data": [{"start": start, "end": start + iv - 1, "interval": interval, "open": "100", "high": "101",
                      "low": "99", "close": str(close), "volume": "10", "turnover": str(turnover),
                      "confirm": confirm, "timestamp": ts or start + 1}]}


def liq(sym, ts, v, p, side="Buy"):
    return {"topic": f"allLiquidation.{sym}", "type": "snapshot", "ts": ts,
            "data": [{"T": ts, "s": sym, "S": side, "v": str(v), "p": str(p)}]}


# ---- 토픽 분할 ----------------------------------------------------------------
def test_chunk_topics_respects_limit_and_keeps_all(cfg):
    syms = [f"SYM{i:04d}USDT" for i in range(516)]
    topics = build_topics(syms, cfg.live.topics)
    chunks = chunk_topics(topics, cfg.live.max_args_chars_per_conn)
    assert sum(len(c) for c in chunks) == len(topics) == 516 * len(cfg.live.topics)
    assert [t for c in chunks for t in c] == topics
    assert all(args_chars(c) <= cfg.live.max_args_chars_per_conn for c in chunks)
    assert all(args_chars(c) <= 21000 for c in chunks)   # 공식 한도
    assert len(chunks) >= 2


# ---- 구독 실패 분할 재시도 ---------------------------------------------------------
class FakeWS:
    """잘못된 토픽이 섞인 구독 요청은 통째로 실패시키는 모의 서버(실측 동작 재현)."""

    def __init__(self, bad: set[str], data_msgs: list[dict]):
        self.bad = bad
        self.out: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        for m in data_msgs:
            self.out.put_nowait(json.dumps(m))

    async def send(self, raw):
        m = json.loads(raw)
        self.sent.append(m)
        if m.get("op") == "subscribe":
            ok = not (set(m["args"]) & self.bad)
            await self.out.put(json.dumps({"success": ok, "ret_msg": "" if ok else "error:handler not found",
                                           "op": "subscribe", "req_id": m["req_id"]}))

    async def recv(self):
        return await self.out.get()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def test_subscribe_failure_is_split_until_bad_topic_isolated(cfg):
    cfg.live.subscribe_batch = 8
    topics = [f"tickers.S{i}USDT" for i in range(8)]
    bad = {"tickers.S5USDT"}
    got = []
    ws = FakeWS(bad, [ticker("S1USDT")])
    conn = StreamConnection(0, topics, cfg.live, lambda m, r: got.append(m), connect_fn=lambda *a, **k: ws)

    async def run():
        task = asyncio.create_task(conn.run())
        for _ in range(200):
            await asyncio.sleep(0.005)
            if conn.stats.failed_topics and got:
                break
        conn.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert conn.stats.failed_topics == ["tickers.S5USDT"]
    assert got and got[0]["topic"] == "tickers.S1USDT"
    subscribed_ok = {t for m in ws.sent if m.get("op") == "subscribe" and not set(m["args"]) & bad for t in m["args"]}
    assert subscribed_ok == set(topics) - bad


# ---- 상태 병합 ----------------------------------------------------------------
def test_ticker_delta_merge_and_drop_before_snapshot(cfg):
    ms = MarketState(cfg.live)
    assert ms.apply(ticker(typ="delta", lastPrice=105), T0) is None      # snapshot 전 delta 폐기
    assert ms.dropped_deltas == 1
    ms.apply(ticker(), T0)
    ms.apply(ticker(typ="delta", ts=T0 + 100, lastPrice=101), T0 + 100)
    st = ms.get(SYM)
    assert st.price == 101.0 and st.num("openInterest") == 1000.0          # 빠진 필드는 유지
    ms.reset_snapshots([f"tickers.{SYM}"])                                 # 재연결
    ms.apply(ticker(typ="delta", lastPrice=200), T0 + 200)
    assert st.price == 101.0 and ms.dropped_deltas == 2


def test_kline_confirm_handling(cfg):
    ms = MarketState(cfg.live)
    ms.apply(kline("5", T0, 10), T0 + 1)
    assert not ms.pending_5m and ms.get(SYM).bar5.turnover == 10
    ms.apply(kline("5", T0, 20, confirm=True), T0 + M5)
    ms.apply(kline("5", T0, 20, confirm=True), T0 + M5)                  # 중복 수신
    assert list(ms.pending_5m) == [(SYM, T0)]
    ms.apply(kline("60", T0, 500, confirm=True), T0 + H1)
    assert ms.get(SYM).confirmed_60[T0].turnover == 500
    assert ms.take_pending_5m()[SYM][0].turnover == 20 and not ms.pending_5m


# ---- 신호 규칙 ----------------------------------------------------------------
class B:   # 고정 기준선
    def __init__(self, t1h=1000.0, flo=-0.0005, fhi=0.0005, recent=None):
        self.t, self.funding_low, self.funding_high = t1h, flo, fhi
        self.turnover_recent = t1h if recent is None else recent

    def turnover_1h(self, h):
        return self.t


def _state(cfg, now, **tick):
    ms = MarketState(cfg.live)
    ms.apply(ticker(ts=now - 10 * 60_000, lastPrice=100), now - 10 * 60_000)  # 10분 전 가격 100
    ms.apply(ticker(typ="delta", ts=now - 1000, **tick), now - 1000)
    return ms


def test_price_5m_rule_threshold(cfg):
    now = T0 + 30 * 60_000
    below = evaluate(_state(cfg, now, lastPrice=102.9).get(SYM), B(), cfg.live, now)
    above = evaluate(_state(cfg, now, lastPrice=103.1).get(SYM), B(), cfg.live, now)
    assert "price_5m" not in below.triggered and "price_5m" in above.triggered
    assert above.chg_5m == pytest.approx(3.1)


def test_rvol_rules_and_elapsed_gate(cfg):
    now = T0 + 30 * 60_000                       # 1h봉 50% 경과
    ms = _state(cfg, now)
    ms.apply(kline("60", T0, 2600), now)          # 2600/0.5 = 5200 → 평소 1000의 5.2배
    m = evaluate(ms.get(SYM), B(), cfg.live, now)
    assert m.rvol_1h == pytest.approx(5.2) and "rvol_1h" in m.triggered
    early = T0 + 3 * 60_000                       # 5% 경과 → 환산하지 않음
    ms2 = _state(cfg, early)
    ms2.apply(kline("60", T0, 2600), early)
    assert evaluate(ms2.get(SYM), B(), cfg.live, early).rvol_1h is None


def test_rvol_needs_surge_vs_recent_24h_too(cfg):
    """평소(14일)의 수백 배여도 최근 24시간이 이미 같은 수준이면 '새 급증'이 아니다(실데이터 IOTX 사례 재현)."""
    now = T0 + 30 * 60_000
    ms = _state(cfg, now)
    ms.apply(kline("60", T0, 2600), now)                 # 환산 5200
    hot = evaluate(ms.get(SYM), B(t1h=1000, recent=4000), cfg.live, now)
    assert hot.rvol_1h == pytest.approx(5.2) and hot.rvol_1h_recent == pytest.approx(1.3)
    assert "rvol_1h" not in hot.triggered
    fresh = evaluate(ms.get(SYM), B(t1h=1000, recent=2000), cfg.live, now)
    assert "rvol_1h" in fresh.triggered                  # 최근 대비 2.6배


def test_clock_offset_shifts_exchange_time_windows(cfg):
    """PC 시계가 거래소보다 빠르면(offset>0) 그만큼 빼고 5분 전 가격을 찾는다."""
    ex_now = T0 + 30 * 60_000
    ms = MarketState(cfg.live)
    ms.apply(ticker(ts=ex_now - 6 * 60_000, lastPrice=100), ex_now)
    ms.apply(ticker(typ="delta", ts=ex_now - 4 * 60_000 - 30_000, lastPrice=104), ex_now)
    ms.apply(ticker(typ="delta", ts=ex_now - 1000, lastPrice=104), ex_now)
    local_now = ex_now + 60_000                          # 로컬 시계 60초 빠름
    wrong = evaluate(ms.get(SYM), B(), cfg.live, local_now)                  # 보정 없음 → 4분30초 전 표본(104)
    right = evaluate(ms.get(SYM), B(), cfg.live, local_now, clock_offset_ms=60_000)
    assert wrong.chg_5m == pytest.approx(0.0) and right.chg_5m == pytest.approx(4.0)


def test_oi_funding_liq_rules(cfg):
    now = T0 + 2 * H1
    ms = MarketState(cfg.live)
    ms.warm_oi(SYM, [(now - H1 - 60_000, 1000.0)])
    ms.apply(ticker(ts=now - 1000, openInterest=1150, fundingRate=0.0011), now - 1000)
    ms.apply(kline("60", now - 30 * 60_000, 100), now)
    ms.apply(liq(SYM, now - 1000, 2000, 100), now)          # $200,000 청산
    m = evaluate(ms.get(SYM), B(t1h=1_200_000), cfg.live, now)
    assert m.oi_chg_1h == pytest.approx(15.0) and "oi_1h" in m.triggered
    assert "funding" in m.triggered                          # 0.11% > 상위 0.05%
    assert m.liq_5m == 200_000 and m.liq_ratio == pytest.approx(2.0) and "liq_5m" in m.triggered


def test_funding_needs_absolute_size_too(cfg):
    """평소 +0.01%로 고정된 종목(90일 하위 1% = -0.005%)이 -0.02%가 된 것은 신호가 아니다."""
    now = T0 + 30 * 60_000
    tiny = evaluate(_state(cfg, now, fundingRate=-0.0002).get(SYM), B(flo=-0.00005, fhi=0.0001), cfg.live, now)
    assert "funding" not in tiny.triggered and tiny.ratios["funding"] < 1
    big = evaluate(_state(cfg, now, fundingRate=-0.0008).get(SYM), B(flo=-0.00005, fhi=0.0001), cfg.live, now)
    assert "funding" in big.triggered


def test_stale_and_small_symbols_do_not_signal(cfg):
    now = T0 + 30 * 60_000
    ms = _state(cfg, now, lastPrice=120)
    m = evaluate(ms.get(SYM), B(), cfg.live, now + int(cfg.live.stale_after_sec * 1000) + 5000)
    assert m.stale and m.triggered == [] and m.ratios["price_1h"] > 1
    small = _state(cfg, now, lastPrice=120, turnover24h=1000)
    m2 = evaluate(small.get(SYM), B(), cfg.live, now)
    assert not m2.eligible and m2.triggered == []


def test_messages_have_no_probability_or_trade_instruction(cfg):
    now = T0 + 2 * H1
    ms = MarketState(cfg.live)
    ms.warm_oi(SYM, [(now - H1 - 60_000, 1000.0)])
    ms.apply(ticker(ts=now - 10 * 60_000, lastPrice=100), now - 10 * 60_000)
    ms.apply(ticker(typ="delta", ts=now - 1000, lastPrice=120, prevPrice1h=100, openInterest=1200,
                    fundingRate=-0.002), now - 1000)
    ms.apply(kline("60", now - 30 * 60_000, 10_000_000), now)
    ms.apply(kline("5", now - 3 * 60_000, 5_000_000), now)
    ms.apply(liq(SYM, now - 1000, 10000, 100), now)
    m = evaluate(ms.get(SYM), B(t1h=1_000_000), cfg.live, now)
    assert set(m.triggered) == {"rvol_1h", "rvol_5m", "price_5m", "price_1h", "oi_1h", "funding", "liq_5m"}
    for rule in m.triggered:
        text = describe(rule, m)
        assert not any(w in text for w in ("매수", "매도", "사세요", "파세요", "확률", "진입"))


# ---- 기준선 as-of ---------------------------------------------------------------
def _klines(sym, start, n, turnover, step=H1):
    return pl.DataFrame([{"symbol": sym, "open_time": start + i * step, "close_time": start + (i + 1) * step,
                          "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0,
                          "turnover": turnover(i), "available_at": start + (i + 1) * step, "ingested_at": 0}
                         for i in range(n)], schema=KLINE_SCHEMA)


def test_baseline_uses_only_confirmed_past(cfg):
    store = ParquetStore(cfg)
    as_of = T0
    past = _klines(SYM, as_of - 14 * 24 * H1, 14 * 24, lambda i: 100.0)
    future = _klines(SYM, as_of, 48, lambda i: 1e9)                       # 미래 행(누수 유도)
    store.upsert("kline", SYM, pl.concat([past, future]))
    fund = pl.DataFrame([{"symbol": SYM, "ts": as_of - i * 8 * H1, "funding_rate": 0.0001 * (i % 10),
                          "available_at": as_of - i * 8 * H1, "ingested_at": 0} for i in range(1, 200)],
                        schema=FUNDING_SCHEMA)
    store.upsert("funding", SYM, fund)
    b = compute_baselines(cfg, store, as_of)[SYM]
    assert b.turnover_all == 100.0 and set(b.turnover_by_hour.values()) == {100.0}
    assert b.funding_low == pytest.approx(0.0) and b.funding_high == pytest.approx(0.0009)


# ---- 신호 로그 쿨다운 -------------------------------------------------------------
def test_event_cooldown(tmp_path):
    ev = EventLog(tmp_path / "e.sqlite", cooldown_ms=30 * 60_000)
    assert ev.should_fire(SYM, "price_5m", T0)
    ev.record(T0, SYM, "price_5m", 1.2, "x", 1.0, ["price_5m"], T0)
    assert not ev.should_fire(SYM, "price_5m", T0 + 29 * 60_000)
    assert ev.should_fire(SYM, "price_5m", T0 + 30 * 60_000)
    assert ev.should_fire(SYM, "oi_1h", T0 + 1)
    ev2 = EventLog(tmp_path / "e.sqlite", cooldown_ms=30 * 60_000)        # 재시작해도 쿨다운 유지
    ev2.load_cooldowns(T0 + 60_000)
    assert not ev2.should_fire(SYM, "price_5m", T0 + 60_000)


# ---- 에이전트 동기화 단계(5분봉 저장·보충, WS/REST 대조) ------------------------------------
class FakeProvider:
    def __init__(self):
        self.calls = []

    def kline_interval(self, symbol, start, end, interval, interval_ms):
        self.calls.append((symbol, start, end))
        return _klines(symbol, start, (end - start) // interval_ms + 1, lambda i: 7.0, step=interval_ms)


def _agent(cfg):
    a = Agent(cfg, provider=FakeProvider())
    a.symbols = [SYM]
    return a


def test_store_and_fill_5m_never_zero_fills(cfg):
    a = _agent(cfg)
    a.started_ms = T0
    now = T0 + H1 + 30_000
    ms = a.state
    for i in range(2, 12):
        if i == 6:
            continue                                                     # 재연결로 놓친 봉
        ms.apply(kline("5", T0 + i * M5, 3.0, confirm=True), T0 + (i + 1) * M5)
    assert a._store_5m(ms.take_pending_5m()) == 9
    a._gap_filled_5m = True                                              # 가동 뒤 첫 번째 넓은 보충은 아래 테스트에서 본다
    filled = a._fill_5m([SYM], now)
    df = a.store.read("kline_5m", SYM)
    assert filled == 1 and df.filter(pl.col("open_time") == T0 + 6 * M5)["turnover"][0] == 7.0
    assert df.height == 10 and df["turnover"].min() > 0                  # 0으로 채운 행 없음


def test_first_fill_after_start_covers_downtime_gap(cfg):
    """꺼져 있던 동안 빠진 5분봉을 가동 뒤 첫 보충에서 메운다(5분봉 기준 조건이 판단 불가로 남지 않게)."""
    a = _agent(cfg)
    a.started_ms = T0
    now = T0 + H1 + 30_000
    old = [T0 - i * M5 for i in range(40, 60)]                           # 재시작 전 저장분(그 뒤 40봉이 비어 있다)
    a.store.upsert("kline_5m", SYM, a.provider.kline_interval(SYM, old[-1], old[0], "5", M5))
    a.provider.calls.clear()
    n = cfg.user_conditions.m5_bars
    assert a._fill_5m([SYM], now) == n - 20
    df = a.store.read("kline_5m", SYM).sort("open_time").tail(n)
    assert df.height == n and bool((df["open_time"].diff().drop_nulls() == M5).all()) and df["open_time"][-1] == T0 + H1 - M5
    assert a._fill_5m([SYM], now) == 0 and len(a.provider.calls) == 1    # 두 번째부터는 가동 이후 구간만 본다


def test_ws_rest_check(cfg):
    a = _agent(cfg)
    ms = a.state
    ms.apply(kline("60", T0, 500.0, confirm=True), T0 + H1)
    ms.apply(kline("60", T0 + H1, 999.0, confirm=True), T0 + 2 * H1)    # REST와 다름(거래대금)
    rest = [b.to_row(SYM, 0) for b in ms.get(SYM).confirmed_60.values()]
    rest[1]["turnover"] = 500.0
    a.store.upsert("kline", SYM, pl.DataFrame(rest, schema=KLINE_SCHEMA))
    c60 = {SYM: dict(ms.get(SYM).confirmed_60)}
    checked = a._check_ws_rest(c60, T0 + 3 * H1)
    s = a.events.check_summary()
    assert sorted(checked[SYM]) == [T0, T0 + H1]
    assert (s["checked"], s["match"], s["mismatch"]) == (2, 1, 1)


# ---- 화면 서버 -------------------------------------------------------------------
def test_api_endpoints(cfg):
    a = _agent(cfg)
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    client = TestClient(create_app(a, start_agent=False))
    snap = client.get("/api/snapshot").json()
    assert snap["rows"][0]["symbol"] == SYM and "labels" in snap and snap["status"]["symbols"] == 1
    assert client.get(f"/api/symbol/{SYM}").json()["symbol"] == SYM
    assert client.get("/api/symbol/NOPEUSDT").status_code == 404
    assert "Coin Radar" in client.get("/").text


def test_agent_refuses_non_local_host(cfg, monkeypatch):
    from app.live import agent as agent_mod
    cfg.live.server.host = "0.0.0.0"
    monkeypatch.setattr(agent_mod, "load_config", lambda p=None: cfg)
    assert agent_mod.main([]) == 2


# ---- 꾸준한 상승(5분봉) ---------------------------------------------------------
def _climb_state(cfg, now, steps, turnover, skip=None):
    """확정 5분봉을 차례로 넣는다. steps = 봉마다 (시가, 종가). 마지막 봉이 now 직전 확정봉이다."""
    ms = _state(cfg, now)
    last = (now // M5) * M5 - M5
    for i, (o, c) in enumerate(steps):
        start = last - (len(steps) - 1 - i) * M5
        if skip is not None and i == skip:
            continue
        msg = kline("5", start, turnover, confirm=True, close=c, ts=start + M5)
        msg["data"][0]["open"] = str(o)
        ms.apply(msg, start + M5)
    return ms


def test_climb_5m_rule(cfg):
    now = T0 + 2 * H1 + 30_000
    r = cfg.live.rules
    b = B()                                     # 최근 24시간 평소 1시간 거래대금 → 5분 평소 = recent / 12
    usual = b.turnover_recent / 12.0
    hot = usual * r.climb_vol_mult * 1.2
    steady = [(100.0, 100.3), (100.3, 100.6), (100.6, 100.5), (100.5, 100.9), (100.9, 101.2), (101.2, 101.5)]   # 양봉 5개, +1.5%
    m = evaluate(_climb_state(cfg, now, steady, hot).get(SYM), b, cfg.live, now)
    assert "climb_5m" in m.triggered and m.climb_up == 5 and m.climb_bars == 6
    assert m.climb_pct == pytest.approx(1.5) and m.climb_vol == pytest.approx(r.climb_vol_mult * 1.2)
    assert "매수" not in describe("climb_5m", m) and "30분" in describe("climb_5m", m)
    # 거래대금이 평소 수준이면 넘지 않는다
    m = evaluate(_climb_state(cfg, now, steady, usual).get(SYM), b, cfg.live, now)
    assert "climb_5m" not in m.triggered and m.ratios["climb_5m"] < 1
    # 한 봉에 몰아서 오른 것(한 방 급등)은 넘지 않는다
    spike = [(100.0, 100.05), (100.05, 100.1), (100.1, 100.15), (100.15, 100.2), (100.2, 100.25), (100.25, 101.6)]
    m = evaluate(_climb_state(cfg, now, spike, hot).get(SYM), b, cfg.live, now)
    assert "climb_5m" not in m.triggered and m.climb_share > r.climb_max_bar_share
    # 양봉이 모자라면 넘지 않는다
    choppy = [(100.0, 100.8), (100.8, 100.6), (100.6, 101.3), (101.3, 101.1), (101.1, 101.6), (101.6, 101.5)]
    m = evaluate(_climb_state(cfg, now, choppy, hot).get(SYM), b, cfg.live, now)
    assert "climb_5m" not in m.triggered and m.climb_up == 3
    # 내린 종목은 넘지 않는다
    down = [(o, c) for c, o in reversed(steady)]
    m = evaluate(_climb_state(cfg, now, down, hot).get(SYM), b, cfg.live, now)
    assert "climb_5m" not in m.triggered and m.ratios["climb_5m"] == 0


def test_climb_5m_missing_bar_is_not_judged(cfg):
    """빠진 5분봉을 메우지 않는다: 하나라도 없으면 판단 불가(준비 중)."""
    now = T0 + 2 * H1 + 30_000
    steady = [(100.0, 100.3), (100.3, 100.6), (100.6, 100.9), (100.9, 101.2), (101.2, 101.5), (101.5, 101.8)]
    m = evaluate(_climb_state(cfg, now, steady, 1e9, skip=2).get(SYM), B(), cfg.live, now)
    assert m.climb_pct is None and "climb_5m" in m.warming and "climb_5m" not in m.ratios


def _run3_state(cfg, now, steps, vols, skip=None):
    """확정 3분봉을 차례로 넣는다. steps = 봉마다 (시가, 종가), vols = 봉마다 거래대금. 마지막 봉이 now 직전 확정봉이다."""
    ms = _state(cfg, now)
    last = (now // M3) * M3 - M3
    for i, ((o, c), v) in enumerate(zip(steps, vols)):
        start = last - (len(steps) - 1 - i) * M3
        if skip is not None and i == skip:
            continue
        msg = kline("3", start, v, confirm=True, close=c, ts=start + M3)
        msg["data"][0]["open"] = str(o)
        ms.apply(msg, start + M3)
    return ms


def test_run3_rules_need_same_direction_bars_and_more_turnover(cfg):
    """3분봉 5개가 모두 같은 방향이고 거래대금이 직전 5개보다 늘었을 때만 넘는다(상승·하락 각각)."""
    now = T0 + 2 * H1 + 30_000
    r = cfg.live.rules
    flat = [(100.0, 100.0)] * 5
    up = [(100.0, 100.2), (100.2, 100.4), (100.4, 100.6), (100.6, 100.8), (100.8, 101.0)]
    more = [1000.0] * 5 + [1000.0 * r.run3_vol_mult * 1.2] * 5
    m = evaluate(_run3_state(cfg, now, flat + up, more).get(SYM), B(), cfg.live, now)
    assert "run3_up" in m.triggered and "run3_down" not in m.triggered and m.ratios["run3_down"] == 0
    assert (m.run3_up, m.run3_down, m.run3_bars) == (5, 0, 5) and m.run3_pct == pytest.approx(1.0) and m.run3_vol == pytest.approx(r.run3_vol_mult * 1.2)
    text = describe("run3_up", m)
    assert "15분(3분봉 5개)" in text and "양봉 5개" in text and "매수" not in text and "진입" not in text
    # 거래대금이 늘지 않았으면 넘지 않는다
    m = evaluate(_run3_state(cfg, now, flat + up, [1000.0] * 10).get(SYM), B(), cfg.live, now)
    assert "run3_up" not in m.triggered and m.ratios["run3_up"] < 1
    # 한 봉이라도 반대 방향이면 넘지 않는다
    mixed = up[:2] + [(100.4, 100.3)] + [(100.3, 100.8), (100.8, 101.2)]
    m = evaluate(_run3_state(cfg, now, flat + mixed, more).get(SYM), B(), cfg.live, now)
    assert "run3_up" not in m.triggered and m.run3_up == 4 and m.ratios["run3_up"] == 0.99
    # 하락은 뒤집어서
    down = [(o, c) for c, o in reversed(up)]
    m = evaluate(_run3_state(cfg, now, flat + down, more).get(SYM), B(), cfg.live, now)
    assert "run3_down" in m.triggered and "run3_up" not in m.triggered and m.run3_down == 5 and "음봉 5개" in describe("run3_down", m)
    # 빠진 봉이 있으면 판단하지 않는다(메우지 않음)
    m = evaluate(_run3_state(cfg, now, flat + up, more, skip=3).get(SYM), B(), cfg.live, now)
    assert m.run3_pct is None and "run_3m" in m.warming and "run3_up" not in m.ratios


def test_condition_auto_check_runs_each_condition_on_its_own_interval(cfg):
    """조건 자동 확인: 조건마다 켬·간격을 따로 두고, 때가 된 조건만 실행해 요약(찾음/없음)을 돌려준다(모의 행)."""
    from app.live.conditions import PickLog
    import pytest
    a = _agent(cfg)
    row = dict(symbol=SYM, price=1.0, stale=False, eligible=True, turnover_24h=5e6, chg_5m=0.5, chg_1h=2.0, chg_24h=10.0,
               rvol_1h_recent=3.0, rvol_5m_recent=2.0, oi_chg_1h=3.0, funding=0.0001, funding_high=0.0007, data_ts=T0)
    a.rows = {SYM: row}
    for c in a.conds.items():                                         # 기본으로 켜진 조건(u2)도 끄고 u1 만 5분 간격으로 켠다
        a.cond_auto.set(c.id, enabled=False)
    assert a.cond_auto_check(T0) == ([], [])
    st = a.cond_auto.set("u1", enabled=True, interval_min=5)
    assert a.hour_warmup_left_ms(T0) == 6 * 60_000 and a.hour_warmup_left_ms(T0 + 6 * 60_000) == 0
    assert a.cond_auto_check(T0 + 60_000) == ([], []) and a.cond_auto.get("u1")["last_ms"] is None    # 정각 뒤 6분은 판정 불가 → 미룬다
    assert st["enabled"] and st["interval_min"] == 5 and st["notify_empty"]
    with pytest.raises(ValueError):
        a.cond_auto.set("u1", interval_min=0.1)                       # 너무 짧은 간격은 거절
    T1 = T0 + 10 * 60_000
    evs, done = a.cond_auto_check(T1)
    assert [(e["symbol"], e["rule"], e["notify"], e["cond"]) for e in evs] == [(SYM, "cond_found", False, "u1")]
    assert not any(w in evs[0]["message"] for w in ("매수", "매도", "확률"))
    assert [(d["cond"].id, [p["symbol"] for p in d["picks"]], d["new"], d["error"]) for d in done] == [("u1", [SYM], [SYM], None)]
    assert a.cond_auto_check(T1 + 2 * 60_000) == ([], [])             # 간격 전에는 실행하지 않는다
    evs, done = a.cond_auto_check(T1 + 5 * 60_000)                    # 간격이 되면 다시: 계속 맞아 있으면 요약에는 나오고 '새로'는 아니다
    assert evs == [] and done[0]["new"] == [] and len(done[0]["picks"]) == 1
    a.rows = {SYM: row | {"chg_5m": -1.0}}
    evs, done = a.cond_auto_check(T1 + 10 * 60_000)                   # 안 맞으면 '없음' 요약
    assert evs == [] and done[0]["picks"] == [] and done[0]["notify_empty"] and done[0]["error"] is None
    assert (a.cond_auto.get("u1")["last_ms"], a.cond_auto.get("u1")["last_found"]) == (T1 + 10 * 60_000, 0)
    a.provider = None                                                 # 점진형(u2)은 거래소 조회가 필요 → 실패는 숨기지 않고 요약에 남긴다
    a.cond_auto.set("u1", enabled=False); a.cond_auto.set("u2", enabled=True)
    a.rows = {SYM: row | {"turnover_24h": 5e7}}
    _, done = a.cond_auto_check(T1 + 20 * 60_000)
    assert done[0]["cond"].id == "u2" and (done[0]["error"] or done[0]["picks"] == [])
    book = PickLog(cfg.resolve(cfg.live.events_db))
    assert [(p["cond"], p["kind"], p["symbol"]) for p in book.all()] == [("u1", "scan", SYM)]
    book.close()
    assert a.event_hooks == [] and a.cond_hooks == []                 # 자동 의견(유료) 훅과는 따로 간다


def test_row_carries_funding_interval_and_view_threshold(cfg):
    """레이더 숏펀비·롱펀비 보기: 정산 간격(분)을 행에 싣고, 모르는 종목은 비워 둔다."""
    a = _agent(cfg)
    now = T0 + 30 * 60_000
    a.state = _state(cfg, now, fundingRate=-0.0111)
    a.tick(now)
    assert a.rows[SYM]["funding_min"] is None and a.rows[SYM]["funding"] == pytest.approx(-0.0111)
    a.universe = [SimpleNamespace(symbol=SYM, funding_interval_min=240)]
    a.tick(now)
    assert a.rows[SYM]["funding_min"] == 240
    assert cfg.live.rules.funding_view_min_pct == 1.0
