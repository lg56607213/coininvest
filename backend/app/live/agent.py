"""실시간 감시 에이전트 진입점.

  python -m app.live.agent            # 127.0.0.1:8765 에서 화면 제공 + 전 종목 실시간 감시

구성: WS 연결 N개 → MarketState → (1초마다) 규칙 평가 → 신호 로그·화면(SSE) 전송
      매시 sync_minute 분: REST 증분 동기화(1h봉·OI·펀딩 저장) → 5분봉 저장·보충 → WS/REST 대조 → 기준선 갱신
주문·인증 기능은 없다. 과거 저장 데이터의 단일 writer 는 이 프로세스다(수집 스크립트와 동시 실행 금지).
"""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import threading
import logging
import math
import os
import secrets
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Callable

import polars as pl
from websockets.asyncio.client import connect

from app.collectors.bybit_public import KLINE_SCHEMA, BybitPublicProvider, Instrument
from app.collectors.http import PublicHttpClient, RateLimitBanned
from app.common.config import PROJECT_ROOT, AppConfig, load_config
from app.common.timeutil import floor_to, now_ms
from app.jobs.backfill import Backfill
from app.jobs.state import JobState
from app.live.baseline import SymbolBaseline, compute_baselines
from app.live.events import EventLog
from app.live import conditions as user_conditions
from app.live.signals import RULE_LABELS, Metrics, describe, evaluate
from app.live.state import H1, M3, M5, Bar, MarketState
from app.live.stream import StreamConnection, build_topics, chunk_topics
from app.common.actor import scope, uid as actor_uid
from app.live.watch import WatchBook, evaluate_watch, indicators
from app.storage.parquet_store import ParquetStore

log = logging.getLogger("live.agent")
ROW_ROUND = {"chg_5m": 2, "chg_1h": 2, "chg_24h": 2, "rvol_1h": 2, "rvol_5m": 2, "oi_chg_1h": 2,
             "rvol_1h_recent": 2, "rvol_5m_recent": 2, "climb_pct": 2, "climb_share": 2, "climb_vol": 2, "run3_pct": 2, "run3_vol": 2,
             "liq_ratio": 2, "score": 2}


def row_of(m: Metrics) -> dict:
    """화면 표 한 줄. 매 메시지마다 바뀌는 시각 값은 빼서 변경분 전송량을 줄인다."""
    d = dict(vars(m))                       # 매초 전 종목에 부른다. asdict 의 깊은 복사는 필요 없다(Metrics 는 바로 버린다)
    d.pop("last_recv_ms", None)
    d.pop("last_exch_ts", None)
    for k, nd in ROW_ROUND.items():
        if d.get(k) is not None:
            d[k] = round(d[k], nd)
    if d.get("liq_5m") is not None:
        d["liq_5m"] = round(d["liq_5m"])
    return d


def _pctl(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


class Agent:
    def __init__(self, cfg: AppConfig, provider: Any = None, store: ParquetStore | None = None,
                 connect_fn: Callable[..., Any] = connect):
        self.cfg = cfg
        self.live = cfg.live
        self.store = store or ParquetStore(cfg)
        self.provider = provider
        self._http: PublicHttpClient | None = None
        self._connect_fn = connect_fn
        self.state = MarketState(cfg.live)
        self.baselines: dict[str, SymbolBaseline] = {}
        self.baseline_as_of: int | None = None
        self.events = EventLog(cfg.resolve(cfg.live.events_db), cfg.live.alerts.cooldown_min * 60_000)
        self.universe: list[Instrument] = []
        self.symbols: list[str] = []
        self.conns: list[StreamConnection] = []
        self._conn_tasks: list[asyncio.Task] = []
        self._tasks: list[asyncio.Task] = []
        self.rows: dict[str, dict] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self._sub_uid: dict[asyncio.Queue, int] = {}      # 화면 연결 → 회원 번호(자기 것만 받는다)
        self._sub_id: dict[str, asyncio.Queue] = {}       # 연결 이름 → 화면 연결(보고 있는지 알려 올 때 찾는다)
        self._resting: set[asyncio.Queue] = set()         # 지금 보고 있지 않은 화면: 시세 표를 보내지 않는다
        self.uids_fn: Callable[[], list[int]] = lambda: [0]   # 감시를 돌릴 회원들(서버가 계정 목록으로 바꿔 끼운다)
        self.auto_ok_fn: Callable[[int], bool] = lambda u: True   # 조건 자동 확인을 돌려도 되는 회원인가(서버가 이용 기한으로 바꿔 끼운다)
        self.lags: deque = deque(maxlen=20_000)       # 거래소 시각 → 화면 전송 지연(ms)
        self.msg_count = 0
        self._last_msg_count = 0
        self._last_tick_ms = 0
        self.msgs_per_sec = 0.0
        self._dirty: set[str] = set()
        self.started_ms = 0
        self._gap_filled_5m = False
        self.sync_info: dict[str, Any] = {"running": False, "last_start_ms": None, "last_end_ms": None,
                                          "last_error": None, "last_job_id": None, "fills_5m": 0,
                                          "stored_5m": 0, "universe_changes": 0}
        self.oi_warm = {"done": 0, "total": 0}
        self.clock_offset_ms = 0          # 로컬 시계 - 거래소 시계 (지연·시간창 계산 보정)
        self.clock_rtt_ms: int | None = None
        # 보유 종목 추적: 회원마다 따로(장부·화면용 계산값·외부 조회 결과). self.watch 등은 "지금 회원"의 것을 가리킨다
        self._books: dict[int, WatchBook] = {}
        self._views: dict[int, dict[str, dict]] = {}
        self._extras: dict[int, dict[str, dict]] = {}
        self._books_lock = threading.Lock()
        _ = self.watch                                    # 대표 관리자 장부는 바로 연다(표 준비)
        self._watch_closes: dict[str, tuple[int, dict[int, float]]] = {}   # 종목 → (읽은 시각, 확정 1h 종가)
        self.conds = user_conditions.ConditionStore(cfg)          # 사용자조건(화면에서 추가·수정)
        self._ta = user_conditions.store_ta(cfg, self._ws_bars, lambda: now_ms() - self.clock_offset_ms, self._ws_bars_5m)
        self.news_fn: Callable[[str, int], list[dict]] | None = None   # (종목, 이 시각 이후) → 거래소 공지
        self.event_hooks: list[Callable[[list[dict]], None]] = []      # 새 신호를 받는 곳(푸시 알림 등)
        self.cond_hooks: list[Callable[[list[dict]], None]] = []       # 조건 자동 확인 결과(조건별 요약)를 받는 곳(푸시만. 자동 의견은 부르지 않는다)
        self.cond_auto = user_conditions.CondAutoStore(cfg)       # 조건별 자동 확인 설정·마지막 결과

    # ---- 회원별 추적 장부 ----------------------------------------------------
    @property
    def watch(self) -> WatchBook:
        u = actor_uid()
        b = self._books.get(u)
        if b is None:
            with self._books_lock:
                b = self._books.get(u)
                if b is None:
                    b = self._books[u] = WatchBook(self.cfg.resolve(self.live.events_db), f"watch_u{u}" if u else "watch")
        return b

    @property
    def watch_view(self) -> dict[str, dict]:
        return self._views.setdefault(actor_uid(), {})

    @watch_view.setter
    def watch_view(self, v: dict[str, dict]) -> None:
        self._views[actor_uid()] = v

    @property
    def watch_extra(self) -> dict[str, dict]:              # 종목 → {"cond": 조건 대조, "news": 새 공지}
        return self._extras.setdefault(actor_uid(), {})

    def uids(self) -> list[int]:
        try:
            return list(self.uids_fn()) or [0]
        except Exception:
            log.exception("uids failed")
            return [0]

    # ---- 수명 주기 --------------------------------------------------------
    async def start(self) -> None:
        self.started_ms = now_ms()
        self.events.load_cooldowns(self.started_ms)
        if self.provider is None:
            self._http = PublicHttpClient(self.cfg.api)
            self.provider = BybitPublicProvider(self.cfg, self._http)
        self.universe = await asyncio.to_thread(self.provider.universe)
        self.symbols = [i.symbol for i in self.universe]
        log.info("universe %d symbols", len(self.symbols))
        await asyncio.to_thread(self.measure_clock)
        await self.refresh_baselines()
        await asyncio.to_thread(self.state.trades.load, self._flow_path(), now_ms())
        self._start_streams()
        self._tasks += [asyncio.create_task(self._pusher(), name="pusher"),
                        asyncio.create_task(self._scheduler(), name="scheduler"),
                        asyncio.create_task(self._warm_5m(), name="warm_5m"),
                        asyncio.create_task(self._warm_3m(), name="warm_3m"),
                        asyncio.create_task(self._warm_oi(), name="warm_oi"),
                        asyncio.create_task(self._watch_slow(), name="watch_slow"),
                        asyncio.create_task(self._cond_auto(), name="cond_auto"),
                        asyncio.create_task(self._flow_saver(), name="flow_saver")]

    async def stop(self) -> None:
        for c in self.conns:
            c.stop()
        for t in self._tasks + self._conn_tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, *self._conn_tasks, return_exceptions=True)
        try:                                                # 내려가기 전에 체결 통을 한 번 더 저장한다
            if self.state.trades.last_ms:
                snap = self.state.trades.snapshot(now_ms())
                self.state.trades.write(self._flow_path(), snap)
        except Exception:
            log.exception("trade flow final save failed")
        if self._http:
            self._http.close()
        self.events.close()
        for b in self._books.values():
            b.close()
        self.conds.close()

    def _start_streams(self) -> None:
        topics = build_topics(self.symbols, self.live.topics)
        chunks = chunk_topics(topics, self.live.max_args_chars_per_conn)
        self.conns = [StreamConnection(i, ch, self.live, self._on_msg, self._on_connect, self._connect_fn)
                      for i, ch in enumerate(chunks)]
        self._conn_tasks = [asyncio.create_task(c.run(), name=f"conn{c.conn_no}") for c in self.conns]
        log.info("streams: %d topics on %d connections", len(topics), len(chunks))

    async def _restart_streams(self) -> None:
        for c in self.conns:
            c.stop()
        for t in self._conn_tasks:
            t.cancel()
        await asyncio.gather(*self._conn_tasks, return_exceptions=True)
        self._start_streams()

    def _on_msg(self, msg: dict, recv_ms: int) -> None:
        self.msg_count += 1
        sym = self.state.apply(msg, recv_ms)
        if sym:
            self._dirty.add(sym)

    def _on_connect(self, conn_no: int, topics: list[str]) -> None:
        self.state.reset_snapshots(topics)
        syms = [t.split(".", 1)[1] for t in topics if t.startswith("publicTrade.")]
        if syms:                                            # 끊긴 동안의 체결은 받지 못했다 → 빈 구간으로 적는다
            last = self.conns[conn_no].stats.last_msg_ms if conn_no < len(self.conns) else 0
            self.state.trades.reconnect(syms, last, now_ms())

    def _flow_path(self) -> Path:
        return Path(self.cfg.resolve(self.live.events_db)).parent / "tradeflow.sqlite"

    async def _flow_saver(self) -> None:
        """시장가 체결 통을 1분마다 저장한다(재시작해도 이어지게). 실패해도 수집은 계속한다."""
        while True:
            await asyncio.sleep(60)
            try:
                snap = self.state.trades.snapshot(now_ms())
                await asyncio.to_thread(self.state.trades.write, self._flow_path(), snap)
                self.state.trades.saved(snap)
            except Exception:
                log.exception("trade flow save failed")

    # ---- 평가·전송 ---------------------------------------------------------
    async def _pusher(self) -> None:
        while True:
            await asyncio.sleep(self.live.push_interval_sec)
            try:
                self.tick()
            except Exception:
                log.exception("tick failed")

    def tick(self, now: int | None = None) -> tuple[list[dict], list[dict]]:
        now = now or now_ms()
        changed: list[dict] = []
        new_events: list[dict] = []
        fund_min = {i.symbol: i.funding_interval_min for i in self.universe}
        for sym in self.symbols:
            st = self.state.get(sym)
            m = evaluate(st, self.baselines.get(sym), self.live, now, self.clock_offset_ms)
            row = row_of(m) | {"funding_min": fund_min.get(sym) or None}   # 펀딩비 정산 간격(분). 모르면 None
            if row != self.rows.get(sym):
                self.rows[sym] = row
                changed.append(row)
            for rule in m.triggered:
                if self.events.should_fire(sym, rule, now):
                    ev = self.events.record(now, sym, rule, m.ratios[rule], describe(rule, m), m.price,
                                            m.triggered, m.last_exch_ts or now)
                    ev["notify"] = len(m.triggered) >= self.live.alerts.browser_min_rules
                    new_events.append(ev)
        for sym in self._dirty:
            ts = self.state.symbols[sym].last_exch_ts
            if ts:
                self.lags.append(now - self.clock_offset_ms - ts)
        self._dirty.clear()
        if self._last_tick_ms:
            dt = (now - self._last_tick_ms) / 1000
            if dt > 0:
                self.msgs_per_sec = round((self.msg_count - self._last_msg_count) / dt, 1)
        self._last_tick_ms, self._last_msg_count = now, self.msg_count
        for u in self.uids():
            with scope(u):
                if self.watch.items or self.watch_view:
                    try:
                        self._watch_tick(now, new_events)
                    except Exception:
                        log.exception("watch tick failed")
        if changed:
            self._broadcast("rows", changed)
        if new_events:
            self._broadcast("signals", new_events)
            self._hook(new_events)
        self._broadcast("status", self.status(now))
        return changed, new_events

    # ---- 보유 종목 추적 ------------------------------------------------------
    def _closes_1h(self, symbol: str, now: int) -> list[float]:
        """확정 1시간봉 종가(오래된 → 최신): 저장본(1분마다 다시 읽음) + 아직 저장 전인 WS 확정봉."""
        n = self.live.watch.history_bars
        cached = self._watch_closes.get(symbol)
        if not cached or now - cached[0] >= 60_000:
            bars: dict[int, float] = {}
            df = self.store.read("kline", symbol)
            if df is not None:
                for t0, c in df.sort("open_time").tail(n).select("open_time", "close").rows():
                    bars[int(t0)] = float(c)
            cached = (now, bars)
            self._watch_closes[symbol] = cached
        bars = dict(cached[1])
        st = self.state.symbols.get(symbol)
        if st:
            for s, b in st.confirmed_60.items():
                bars.setdefault(s, b.close)          # 같은 봉이면 REST 저장본 우선
        return [bars[k] for k in sorted(bars)][-n:]

    def _hook(self, events: list[dict]) -> None:
        for fn in self.event_hooks:
            try:
                fn(events)
            except Exception:
                log.exception("event hook failed")

    def _watch_tick(self, now: int, new_events: list[dict]) -> None:
        c = self.live.watch
        view: dict[str, dict] = {}
        for sym, w in list(self.watch.items.items()):
            row = self.rows.get(sym)
            if row and not row.get("stale"):
                self.watch.update_peak(sym, row.get("price"), now)
            v = evaluate_watch(w, row, indicators(self._closes_1h(sym, now), c), c,
                               self.watch_extra.get(sym), RULE_LABELS)
            prev = set((self.watch_view.get(sym) or {}).get("alerts", []))
            for cond in v["conditions"]:
                k = cond["key"]
                # 계산은 전부 하되, 알림은 사용자가 고른 중점 항목이 새로 켜질 때만 낸다
                if k == "watch_cond_off" or not (cond["on"] and cond["focus"]) or k in prev:
                    continue
                if self.events.should_fire(sym, k, now):
                    ev = self.events.record(now, sym, k, 1.0, f"{cond['label']} — {cond['detail']}",
                                            v["price"], v["on"], (row or {}).get("data_ts") or now)
                    ev["notify"] = True
                    new_events.append(ev)
            self._basis_tick(w, v, row, now, new_events)
            view[sym] = v
        if view != self.watch_view:
            self.watch_view = view
            self._broadcast("watch", list(view.values()))

    def _basis_tick(self, w, v: dict, row: dict | None, now: int, new_events: list[dict]) -> None:
        """찾은 조건의 근거 항목이 하나라도 바뀌면(벗어남·다시 충족) 그 항목을 짚어 알린다.
        판단 불가(None)인 항목은 직전 상태를 유지한다. 같은 항목의 재알림은 쿨다운 간격을 둔다."""
        ck = (self.watch_extra.get(w.symbol) or {}).get("cond")
        if not w.cond or not ck or not ck.get("items") or (row or {}).get("stale"):
            return
        cur = {i["label"]: i for i in ck["items"] if i["ok"] is not None}
        first = w.basis is None
        old = w.basis or {}
        broke = [l for l, i in cur.items() if i["ok"] is False and (first or old.get(l) is True)]
        back = [l for l, i in cur.items() if i["ok"] is True and old.get(l) is False]
        self.watch.set_basis(w.symbol, {**{l: s for l, s in old.items() if l in {i["label"] for i in ck["items"]}},
                                        **{l: i["ok"] for l, i in cur.items()}})
        if not w.wants("watch_cond_off"):
            return
        broke = [l for l in broke if self.events.should_fire(w.symbol, f"watch_cond_off:{l}", now)]
        back = [l for l in back if self.events.should_fire(w.symbol, f"watch_cond_off:{l}", now)]
        if not (broke or back):
            return
        parts = []
        if broke:
            parts.append("벗어남: " + " / ".join(f"{l} ({cur[l]['detail']})" for l in broke))
        if back:
            parts.append("다시 충족: " + " / ".join(f"{l} ({cur[l]['detail']})" for l in back))
        met = sum(1 for i in ck["items"] if i["ok"])
        msg = f"{ck['name']} 근거 변동 — {' · '.join(parts)} · 지금 {met}/{len(ck['items'])} 항목 충족"
        ev = self.events.record(now, w.symbol, "watch_cond_off", 1.0, msg, v["price"], v["on"],
                                (row or {}).get("data_ts") or now)
        for l in broke + back:
            self.events.mark(w.symbol, f"watch_cond_off:{l}", now)
        ev["notify"] = True
        new_events.append(ev)

    def ta_values(self, symbol: str, interval: str = "60") -> dict | None:
        """지표 항목 값(확정봉: 저장본 + 아직 저장 전인 WS 확정봉). interval "5" = 5분봉 기준 항목."""
        return self._ta(symbol, interval)

    def _ws_bars_5m(self, symbol: str) -> list[tuple]:
        st = self.state.symbols.get(symbol)
        return [(s, b.open, b.high, b.low, b.close, b.turnover) for s, b in sorted(st.confirmed_5.items())] if st else []

    def _ws_bars(self, symbol: str) -> list[tuple]:
        st = self.state.symbols.get(symbol)
        return [(s, b.open, b.high, b.low, b.close, b.turnover) for s, b in sorted(st.confirmed_60.items())] if st else []

    def watch_slow_check(self, symbols: list[str] | None = None, now: int | None = None, news: bool = True) -> None:
        """외부 조회가 필요한 항목(찾은 조건 대조, 거래소 새 공지). 스레드에서 돈다. 실패는 '판단 불가'로 둔다."""
        now = now or now_ms()
        for sym, w in list(self.watch.items.items()):
            if symbols is not None and sym not in symbols:
                continue
            extra: dict = dict(self.watch_extra.get(sym) or {})
            if w.cond:
                try:
                    c = self.conds.get(w.cond)
                    fetch = user_conditions.make_fetch(self.provider, c) if c.kind == "gradual" and self.provider else None
                    extra["cond"] = user_conditions.check(c, self.rows.get(sym), fetch, self.ta_values)
                except KeyError:
                    extra["cond"] = {"id": w.cond, "name": w.cond, "ok": None, "items": [], "note": f"없는 조건: {w.cond}"}
                except Exception:
                    log.exception("condition check failed: %s", sym)
                    extra["cond"] = {"id": w.cond, "name": w.cond, "ok": None, "items": [], "note": "조건 대조 실패"}
            else:
                extra.pop("cond", None)
            if self.news_fn and news:
                try:
                    extra["news"] = self.news_fn(sym, max(w.entry_ms, now - self.live.watch.news_hours * H1))
                except Exception:
                    log.exception("news check failed: %s", sym)
                    extra["news"] = None
            self.watch_extra[sym] = extra
        for sym in [s for s in self.watch_extra if s not in self.watch.items]:
            del self.watch_extra[sym]

    def hour_warmup_left_ms(self, now: int | None = None) -> int:
        """정각 뒤 rules.rvol_1h_min_elapsed_frac 동안은 1시간 거래대금 환산값(rvol_1h·rvol_1h_recent)을 내지 않는다.
        그동안 이 값을 쓰는 조건은 모든 종목이 '판단 불가'라, 조회하면 '없음'으로 잘못 보인다. 남은 시간(ms)을 돌려준다(0 = 판정 가능)."""
        t = (now or now_ms()) - self.clock_offset_ms
        return max(0, int(self.live.rules.rvol_1h_min_elapsed_frac * H1) - t % H1)

    def cond_auto_check(self, now: int | None = None) -> tuple[list[dict], list[dict]]:
        """확인할 때가 된 조건을 실행한다. 스레드에서 돈다. 거래소 공개 시세와 저장 자료만 쓴다(Anthropic 호출 없음).
        돌려주는 것: (새로 맞은 종목의 신호, 조건별 요약[{cond, picks, new, error, notify_empty, ts}]). 조건 하나가 실패해도 나머지는 본다."""
        now = now or now_ms()
        if self.hour_warmup_left_ms(now):          # 판정할 수 없는 시간에는 조회하지 않고 미룬다('조회 없음'으로 잘못 알리지 않는다)
            return [], []
        evs, done = [], []
        for u in self.uids():                      # 회원마다 자기 조건·자기 간격으로
            with scope(u):
                try:
                    if not self.auto_ok_fn(u):     # 이용 기간이 끝난 회원의 조건은 쉰다(설정은 남아 있어 다시 결제하면 이어서 돈다)
                        continue
                    e, d = self._cond_auto_check(now)
                except Exception:
                    log.exception("condition auto check failed: uid %s", u)
                    continue
                evs += e
                done += [x | {"uid": u} for x in d]
        if done:
            log.info("condition auto check: %s", ", ".join(
                f"{'' if not d['uid'] else str(d['uid']) + ':'}{d['cond'].id}={d['error'] or len(d['picks'])}" for d in done))
        return evs, done

    def _cond_auto_check(self, now: int) -> tuple[list[dict], list[dict]]:
        a = self.cfg.user_conditions.auto
        rows, evs, done, book = list(self.rows.values()), [], [], None
        try:
            for c in self.conds.items():
                st = self.cond_auto.get(c.id)
                if not st["enabled"] or (st["last_ms"] and now - st["last_ms"] < st["interval_min"] * 60_000 - a.tick_sec * 500):
                    continue
                picks, new, err = [], [], None
                try:
                    picks = user_conditions.scan(self.cfg, c, rows, self.provider, self.ta_values)
                except Exception as e:
                    log.exception("condition auto check failed: %s", c.id)
                    err = f"{type(e).__name__}: {e}"[:200]
                if picks:
                    book = book or user_conditions.PickLog(self.cfg.resolve(self.live.events_db))
                    seen = book.scanned_since(now - int(a.realert_hours * H1))
                    for i, p in enumerate(picks, 1):
                        if (c.id, p["symbol"]) in seen:
                            continue
                        book.add(now, c.id, "scan", p["symbol"], p["price"], i, p["metrics"])
                        row = self.rows.get(p["symbol"]) or {}
                        ev = self.events.record(now, p["symbol"], "cond_found", 1.0, user_conditions.found_message(c, p),
                                                p["price"], ["cond_found"], row.get("data_ts") or now)
                        evs.append(ev | {"notify": False, "cond": c.id})      # 휴대폰 알림은 조건별 요약 한 건으로 따로 보낸다
                        new.append(p["symbol"])
                self.cond_auto.mark(c.id, now, None if err else len(picks), err)
                done.append({"cond": c, "picks": picks, "new": new, "error": err, "notify_empty": st["notify_empty"], "ts": now})
        finally:
            if book:
                book.close()
        return evs, done

    async def _cond_auto(self) -> None:
        a = self.cfg.user_conditions.auto
        if not a.enabled:
            return
        while True:
            await asyncio.sleep(a.tick_sec)
            if not self.rows or self.provider is None or now_ms() - self.started_ms < a.warmup_sec * 1000:
                continue
            try:
                evs, done = await asyncio.to_thread(self.cond_auto_check)
            except Exception:
                log.exception("condition auto check failed")
                continue
            if evs:
                self._broadcast("signals", evs)
            if done:
                for fn in self.cond_hooks:
                    try:
                        fn(done)
                    except Exception:
                        log.exception("condition hook failed")

    async def _watch_slow(self) -> None:
        while True:
            for u in self.uids():
                with scope(u):                     # to_thread 는 이 값을 들고 스레드로 간다
                    if self.watch.items:
                        try:
                            await asyncio.to_thread(self.watch_slow_check)
                        except Exception:
                            log.exception("watch slow check failed")
            await asyncio.sleep(self.live.watch.slow_check_sec)

    def _watch_refresh(self, symbol: str) -> dict:
        evs: list[dict] = []
        self._watch_tick(now_ms(), evs)
        if evs:                                   # 등록·수정 순간 이미 켜진 중점 항목도 화면·알림으로 보낸다
            self._broadcast("signals", evs)
            self._hook(evs)
        return self.watch_view.get(symbol, {})

    def add_watch(self, symbol: str, entry_price: float, entry_ms: int | None = None, note: str = "",
                  cond: str = "", focus: list[str] | None = None, **overrides: float | None) -> dict:
        if symbol not in self.symbols:
            raise KeyError(symbol)
        if cond:
            self.conds.get(cond)                  # 없는 조건이면 KeyError
        self.watch.add(symbol, entry_price, entry_ms or now_ms(), note, cond, focus, **overrides)
        if cond:                                  # 조건으로 찾아 산 종목 = 그 조건의 실제 진입 기록(사후 대조에 쓴다)
            book = user_conditions.PickLog(self.cfg.resolve(self.live.events_db))
            book.add(entry_ms or now_ms(), cond, "entry", symbol, float(entry_price))
            book.close()
        self.watch_extra.pop(symbol, None)
        self.watch_slow_check([symbol], news=False)      # 공지는 주기 작업이 채운다(등록을 기다리게 하지 않는다)
        return self._watch_refresh(symbol)

    def update_watch(self, symbol: str, **changes) -> dict:
        if symbol not in self.watch.items:
            raise KeyError(symbol)
        if changes.get("cond"):
            self.conds.get(changes["cond"])
        self.watch.update(symbol, **changes)
        if "cond" in changes:
            self.watch_slow_check([symbol], news=False)
        return self._watch_refresh(symbol)

    def remove_watch(self, symbol: str) -> bool:
        ok = self.watch.remove(symbol, now_ms())
        self.watch_view.pop(symbol, None)
        self.watch_extra.pop(symbol, None)
        self._broadcast("watch", list(self.watch_view.values()))
        return ok

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._sub_uid[q] = actor_uid()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)
        self._sub_uid.pop(q, None)
        self._resting.discard(q)
        for k in [k for k, v in self._sub_id.items() if v is q]:
            del self._sub_id[k]

    def name_stream(self, q: asyncio.Queue) -> str:
        """화면 연결에 이름을 붙인다. 화면이 가려지거나 다시 보일 때 이 이름으로 알려 온다."""
        sid = secrets.token_urlsafe(12)
        self._sub_id[sid] = q
        return sid

    def rest_stream(self, sid: str, hidden: bool) -> bool:
        """보고 있지 않은 화면은 시세 표(BULK_EVENTS)를 쉬게 하고, 다시 보면 지금 값을 통째로 보낸다.
        감시 · 기록 · 푸시와 신호 · 의견 소식은 그대로다. 내 연결이 아니면 False."""
        q = self._sub_id.get(sid)
        if q is None or self._sub_uid.get(q) != actor_uid():
            return False
        if hidden:
            self._resting.add(q)
        elif q in self._resting:
            self._resting.discard(q)
            for event, data in (("rows", list(self.rows.values())), ("watch", list(self.watch_view.values())), ("status", self.status())):
                self._put(q, event, data)
        return True

    PRIVATE_EVENTS = frozenset({"watch", "advisor", "advice"})      # 한 회원의 화면에만 보내는 소식
    BULK_EVENTS = frozenset({"rows", "watch", "status"})            # 매초 바뀌는 숫자. 마지막 값만 있으면 되므로 안 보는 화면에는 보내지 않는다

    @staticmethod
    def _put(q: asyncio.Queue, event: str, data: Any) -> None:
        try:
            q.put_nowait((event, data))
        except asyncio.QueueFull:           # 느린 화면은 이번 묶음을 건너뛴다(다음 스냅샷에서 회복)
            pass

    def _broadcast(self, event: str, data: Any, uid: int | None = None) -> None:
        """화면으로 보낸다. 추적·의견·조언 소식은 그 회원(uid, 없으면 지금 회원)에게만, 신호는 모두의 것 + 각자 것만."""
        me = actor_uid() if uid is None else uid
        for q in list(self.subscribers):
            if event in self.BULK_EVENTS and q in self._resting:
                continue
            qu, d = self._sub_uid.get(q, 0), data
            if event in self.PRIVATE_EVENTS:
                if qu != me:
                    continue
            elif event == "signals":
                d = [e for e in data if e.get("uid") in (None, qu)]
                if not d:
                    continue
            self._put(q, event, d)

    def status(self, now: int | None = None) -> dict:
        now = now or now_ms()
        rows = self.rows.values()
        lags = list(self.lags)[-5000:]
        return {
            "now_ms": now, "started_ms": self.started_ms, "symbols": len(self.symbols),
            "connections": [c.stats.to_dict() for c in self.conns],
            "connected": sum(c.stats.connected for c in self.conns),
            "msgs_per_sec": self.msgs_per_sec, "msgs_total": self.msg_count,
            "stale": sum(1 for r in rows if r["stale"]), "triggered": sum(1 for r in rows if r["triggered"]),
            "eligible": sum(1 for r in rows if r["eligible"]),
            "lag_ms": {"p50": _pctl(lags, 0.5), "p95": _pctl(lags, 0.95), "n": len(lags)},
            "clock_offset_ms": self.clock_offset_ms, "clock_rtt_ms": self.clock_rtt_ms,
            "baseline_as_of": self.baseline_as_of, "baseline_symbols": len(self.baselines),
            "sync": self.sync_info, "oi_warm": self.oi_warm,
            "ws_rest_check": self.events.check_summary(),
            "dropped_deltas": self.state.dropped_deltas,
            "data_kind": "실제 데이터 (Bybit 공개 WebSocket·REST)",
        }

    # ---- 기준선·동기화 ------------------------------------------------------
    def measure_clock(self) -> None:
        """거래소 서버 시각과 로컬 시계 차이를 잰다(왕복이 가장 짧은 표본 사용)."""
        fn = getattr(self.provider, "server_time", None)
        if fn is None:
            return
        try:
            srv, mid, rtt = min((fn() for _ in range(3)), key=lambda x: x[2])
        except Exception as e:
            log.warning("clock check failed: %s", e)
            return
        self.clock_offset_ms, self.clock_rtt_ms = mid - srv, rtt
        log.info("clock offset local-exchange=%dms (rtt %dms)", self.clock_offset_ms, rtt)

    async def refresh_baselines(self) -> None:
        as_of = now_ms()
        self.baselines = await asyncio.to_thread(compute_baselines, self.cfg, self.store, as_of)
        self.baseline_as_of = as_of
        log.info("baselines for %d symbols (as_of=%d)", len(self.baselines), as_of)

    async def _warm_5m(self) -> None:
        """가동 직후 '꾸준한 상승' 판정에 쓸 최근 확정 5분봉을 REST로 채운다(없으면 그 종목은 봉이 쌓일 때까지 준비 중)."""
        n = max(self.live.rules.climb_bars, self.live.paper.early.high_bars) + 2
        for sym in list(self.symbols):
            try:
                now = now_ms() - self.clock_offset_ms
                df = await asyncio.to_thread(self.provider.kline_interval, sym, now - n * M5, now, "5", M5)
                self.state.warm_5m(sym, [Bar(start=x["open_time"], interval_ms=M5, open=x["open"], high=x["high"], low=x["low"],
                                             close=x["close"], volume=x["volume"], turnover=x["turnover"], confirm=True,
                                             ts=x["close_time"]) for x in df.to_dicts()])
            except RateLimitBanned:
                log.error("5m warmup stopped: IP rate limit")
                return
            except Exception as e:
                log.warning("5m warmup %s: %s", sym, e)

    async def _warm_3m(self) -> None:
        """가동 직후 '연속 상승·하락(3분봉)' 판정에 쓸 최근 확정 3분봉을 REST로 채운다(없으면 봉이 쌓일 때까지 준비 중)."""
        n = 2 * self.live.rules.run3_bars + 2
        for sym in list(self.symbols):
            try:
                now = now_ms() - self.clock_offset_ms
                df = await asyncio.to_thread(self.provider.kline_interval, sym, now - n * M3, now, "3", M3)
                self.state.warm_3m(sym, [Bar(start=x["open_time"], interval_ms=M3, open=x["open"], high=x["high"], low=x["low"],
                                             close=x["close"], volume=x["volume"], turnover=x["turnover"], confirm=True,
                                             ts=x["close_time"]) for x in df.to_dicts()])
            except RateLimitBanned:
                log.error("3m warmup stopped: IP rate limit")
                return
            except Exception as e:
                log.warning("3m warmup %s: %s", sym, e)

    async def _warm_oi(self) -> None:
        self.oi_warm["total"] = len(self.symbols)
        for sym in list(self.symbols):
            try:
                pts = await asyncio.to_thread(self.provider.open_interest_recent, sym, "5min",
                                              self.live.oi_warmup_points)
                self.state.warm_oi(sym, pts)
            except RateLimitBanned:
                log.error("OI warmup stopped: IP rate limit")
                return
            except Exception as e:
                log.warning("OI warmup %s: %s", sym, e)
            self.oi_warm["done"] += 1

    def next_sync_ms(self, now: int) -> int:
        t = floor_to(now, H1) + self.live.sync_minute * 60_000
        return t if t > now else t + H1

    async def _scheduler(self) -> None:
        await self.run_sync()          # 시작 직후 한 번: 꺼져 있던 동안 빠진 1h봉·OI·펀딩을 채운다
        while True:
            now = now_ms()
            await asyncio.sleep(max(1.0, (self.next_sync_ms(now) - now) / 1000))
            await self.run_sync()

    async def run_sync(self) -> None:
        if self.sync_info["running"]:
            return
        self.sync_info.update(running=True, last_start_ms=now_ms(), last_error=None)
        pending = self.state.take_pending_5m()
        c60 = {s: dict(st.confirmed_60) for s, st in self.state.symbols.items() if st.confirmed_60}
        try:
            result = await asyncio.to_thread(self._sync_blocking, pending, c60)
            for sym, starts in result["checked"].items():
                st = self.state.symbols.get(sym)
                for s in starts:
                    if st:
                        st.confirmed_60.pop(s, None)
            new_syms = result["universe"]
            if new_syms:
                self.universe = result["universe_inst"]        # 종목이 그대로여도 펀딩비 정산 간격은 바뀔 수 있다
            if new_syms and set(new_syms) != set(self.symbols):
                log.info("universe changed: +%s -%s", sorted(set(new_syms) - set(self.symbols))[:20],
                         sorted(set(self.symbols) - set(new_syms))[:20])
                self.symbols = new_syms
                self.sync_info["universe_changes"] += 1
                await self._restart_streams()
            await self.refresh_baselines()
        except RateLimitBanned as e:
            self.sync_info["last_error"] = f"IP 호출 한도 초과(403): {e}. {self.cfg.api.ban_wait_sec}초 후 다음 동기화"
            log.error(self.sync_info["last_error"])
            for sym, bars in pending.items():      # 저장 못 한 5분봉은 다음 동기화로 넘긴다
                for b in bars:
                    self.state.pending_5m[(sym, b.start)] = b
        except Exception as e:
            self.sync_info["last_error"] = f"{type(e).__name__}: {e}"[:500]
            log.exception("sync failed")
        finally:
            self.sync_info.update(running=False, last_end_ms=now_ms())

    def _sync_blocking(self, pending: dict[str, list[Bar]], c60: dict[str, dict[int, Bar]]) -> dict:
        self.measure_clock()
        now = now_ms()
        universe = self.provider.universe()
        syms = [i.symbol for i in universe]
        job_id = f"sync-{datetime.now(timezone.utc):%Y%m%dT%H%M}"
        state = JobState(self.cfg.resolve(self.cfg.storage.state_db))
        state.start_job(job_id, "live-sync", {"days": self.live.sync_days}, self.cfg.config_hash())
        self.sync_info["last_job_id"] = job_id
        bf = Backfill(self.cfg, self.provider, self.store, state, job_id)
        status = "done"
        try:
            with ThreadPoolExecutor(max_workers=self.cfg.api.max_workers) as ex:
                for fut in [ex.submit(bf.run_symbol, inst, self.live.sync_days, now) for inst in universe]:
                    fut.result()
        except RateLimitBanned:
            status = "banned"
            raise
        finally:
            state.finish_job(job_id, status, {"symbols": len(universe)})
            state.close()
        self.sync_info["stored_5m"] += self._store_5m(pending)
        self.sync_info["fills_5m"] += self._fill_5m(syms, now)
        checked = self._check_ws_rest(c60, now)
        return {"universe": syms, "universe_inst": universe, "checked": checked}

    def _store_5m(self, pending: dict[str, list[Bar]]) -> int:
        n = 0
        ing = now_ms()
        for sym, bars in pending.items():
            df = pl.DataFrame([b.to_row(sym, ing) for b in bars], schema=KLINE_SCHEMA)
            self.store.upsert("kline_5m", sym, df)
            n += df.height
        return n

    def _fill_5m(self, syms: list[str], now: int) -> int:
        """에이전트 가동 이후 구간에서 빠진 5분 확정봉을 REST로 보충한다(재연결 등으로 놓친 봉)."""
        start = floor_to(self.started_ms, M5) + 2 * M5          # 가동 직후 첫 봉은 일부만 받았을 수 있음
        end = floor_to(now, M5) - M5                              # 마지막 확정봉 시작
        start = max(start, end - 3 * H1)
        if not self._gap_filled_5m:                               # 가동 뒤 첫 번째만: 꺼져 있던 동안 빠진 봉도 메운다(5분봉 기준 조건이 읽는 범위)
            self._gap_filled_5m = True
            start = end - (self.cfg.user_conditions.m5_bars - 1) * M5
        if end < start:
            return 0
        want = set(range(start, end + 1, M5))
        filled = 0
        for sym in syms:
            df = self.store.read("kline_5m", sym)
            have = set(df.filter(pl.col("open_time") >= start)["open_time"].to_list()) if df is not None else set()
            missing = sorted(want - have)
            if not missing:
                continue
            got = self.provider.kline_interval(sym, missing[0], missing[-1], "5", M5)
            if got.height:
                got = got.filter(pl.col("open_time").is_in(missing))
                self.store.upsert("kline_5m", sym, got)
                filled += got.height
        return filled

    def _check_ws_rest(self, c60: dict[str, dict[int, Bar]], now: int) -> dict[str, list[int]]:
        rows: list[tuple[int, str, int, str, int]] = []
        checked: dict[str, list[int]] = {}
        for sym, bars in c60.items():
            df = self.store.read("kline", sym)
            for start, b in bars.items():
                if start + H1 > now - 60_000:
                    continue
                rest = df.filter(pl.col("open_time") == start) if df is not None else None
                if rest is None or rest.height == 0:
                    rows.append((start, sym, -1, "REST에 없음", now))
                else:
                    r = rest.row(0, named=True)
                    diffs = [k for k in ("open", "high", "low", "close", "volume", "turnover")
                             if not math.isclose(r[k], getattr(b, k), rel_tol=1e-9, abs_tol=1e-12)]
                    rows.append((start, sym, 0 if diffs else 1,
                                 ",".join(f"{k}:ws={getattr(b, k)} rest={r[k]}" for k in diffs)[:500], now))
                checked.setdefault(sym, []).append(start)
        self.events.record_checks(rows)
        return checked

    # ---- 화면용 조회 --------------------------------------------------------
    def detail(self, symbol: str) -> dict:
        now = now_ms()
        lo = now - self.live.history_hours * H1

        def series(ds: str, ts_col: str, cols: list[str], since: int) -> list[list]:
            df = self.store.read(ds, symbol)
            if df is None:
                return []
            df = df.filter(pl.col(ts_col) >= since).sort(ts_col)
            return df.select([ts_col, *cols]).rows()

        st = self.state.symbols.get(symbol)
        base = self.baselines.get(symbol)
        live_bar = None
        if st and st.bar60:
            b = st.bar60
            live_bar = [b.start, b.open, b.high, b.low, b.close, b.turnover, b.confirm]
        return {
            "symbol": symbol,
            "row": self.rows.get(symbol),
            "kline_1h": series("kline", "open_time", ["open", "high", "low", "close", "turnover"], lo),
            "kline_5m": series("kline_5m", "open_time", ["open", "high", "low", "close", "turnover"], now - 6 * H1),
            "oi_1h": series("open_interest", "ts", ["open_interest"], lo),
            "funding": series("funding", "ts", ["funding_rate"], now - 7 * 24 * H1),
            "live_bar_1h": live_bar,
            "oi_live": list(st.oi_hist)[-90:] if st else [],
            "baseline": None if base is None else {
                "as_of": base.as_of, "turnover_by_hour": base.turnover_by_hour, "turnover_all": base.turnover_all,
                "turnover_recent": base.turnover_recent,
                "funding_low": base.funding_low, "funding_high": base.funding_high},
            "events": self.events.recent(50, symbol),
            "data_kind": "실제 데이터 (Bybit 공개 API). 1h봉·OI·펀딩은 REST 동기화본, 5분봉은 WebSocket 확정봉+REST 보충",
        }


def setup_logging() -> None:
    d = PROJECT_ROOT / "logs"
    d.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    fh = RotatingFileHandler(d / "agent.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    for noisy in ("httpx", "websockets", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    from app.api.server import create_app

    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    host = cfg.live.server.host
    if host not in ("127.0.0.1", "localhost"):
        print(f"server.host={host}: 외부 노출 금지. 127.0.0.1 만 허용", file=sys.stderr)
        return 2
    setup_logging()
    pid_file = PROJECT_ROOT / "data" / "state" / "agent.pid"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))
    log.info("agent start pid=%d http://%s:%d config_hash=%s", os.getpid(), host, cfg.live.server.port,
             cfg.config_hash())
    try:
        agent = Agent(cfg)
        uvicorn.Server(uvicorn.Config(create_app(agent), host=host, port=cfg.live.server.port,
                                      log_level="warning", timeout_graceful_shutdown=cfg.live.server.shutdown_wait_sec)).run()
    finally:
        pid_file.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
