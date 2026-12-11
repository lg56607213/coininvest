"""사용자조건: 사용자가 이름 붙여 저장한 종목 찾기 기준을 실행·기록·사후 대조한다.

- run: 실시간 에이전트 스냅샷(+ 점진형은 Bybit 공개 1시간봉·OI 이력)으로 지금 조건에 맞는 종목을 관측값 순위로 보여 준다.
- 뽑힌 종목(scan)과 사용자가 실제 진입한 종목(entry)은 events.sqlite 의 picks 표에 남긴다.
- review: 기록된 종목이 그 뒤 N시간 실제로 어떻게 움직였는지(과거 실측)만 보여 준다.

순위·결과는 관측값과 실측 빈도이며 확률·예측이 아니다. 매매 지시 문구를 쓰지 않는다.
실행: python -m app.live.conditions list | run u1 | entry u2 CAPUSDT 0.107 | review
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
from pathlib import Path
from typing import Callable, Iterable

from app.common.config import AppConfig, UserCondition, load_config
from app.common.timeutil import now_ms

H1 = 3_600_000

# ---------------------------------------------------------------- 조건 판정 (순수 함수)


def _has(x: dict, keys: Iterable[str]) -> bool:
    return all(x.get(k) is not None for k in keys)


def _usable(x: dict, c: UserCondition) -> bool:
    return (not x.get("stale") and bool(x.get("eligible"))
            and x.get("turnover_24h") is not None and x["turnover_24h"] >= c.min_turnover_24h_usdt)


SURGE_KEYS = ("chg_5m", "chg_1h", "rvol_1h_recent", "rvol_5m_recent", "oi_chg_1h", "funding", "funding_high")


def surge_scan(rows: list[dict], c: UserCondition) -> list[dict]:
    """급등 매수세: 5분·1시간 동시 상승 + OI 1시간 증가 + 펀딩 과열선 미만. 순위 = 상승폭·거래대금 배수·OI 증가의 로그 합."""
    out = []
    for x in rows:
        if not _usable(x, c) or not _has(x, SURGE_KEYS):
            continue
        if not (x["chg_5m"] > 0 and x["chg_1h"] > 0 and x["oi_chg_1h"] > 0) or x["funding"] >= x["funding_high"]:
            continue
        rank_key = (math.log1p(x["chg_1h"]) + math.log1p(x["chg_5m"]) + math.log1p(x["oi_chg_1h"])
                    + math.log(max(x["rvol_1h_recent"], 0.01)) + math.log(max(x["rvol_5m_recent"], 0.01)))
        out.append({"symbol": x["symbol"], "price": x["price"], "rank_key": round(rank_key, 3), "metrics": {
            k: x.get(k) for k in ("chg_5m", "chg_1h", "chg_24h", "rvol_1h_recent", "rvol_5m_recent",
                                  "oi_chg_1h", "funding", "funding_high", "turnover_24h", "liq_5m")}})
    out.sort(key=lambda r: -r["rank_key"])
    return out


def gradual_prefilter(rows: list[dict], c: UserCondition) -> list[dict]:
    keys = ("chg_24h", "chg_1h", "rvol_1h_recent", "funding", "funding_high")
    return [x for x in rows if _usable(x, c) and _has(x, keys)
            and c.chg_24h_min <= x["chg_24h"] <= c.chg_24h_max and x["chg_1h"] >= c.chg_1h_min
            and x["rvol_1h_recent"] < c.rvol_recent_max and x["funding"] < x["funding_high"]]


def gradual_metrics(bars: list[dict], ois: list[float], c: UserCondition) -> dict | None:
    """확정 1시간봉(오래된→최신, open/low/close/turnover)과 OI 표본(bars+1개)으로 점진 매수세 판정.
    표본이 모자라면 None(판단 불가). 조건 통과 여부는 'ok'."""
    n = c.bars
    if len(bars) < n or len(ois) < n + 1 or ois[-n - 1] <= 0:
        return None
    b = bars[-n:]
    o = [r["open"] for r in b]; lo = [r["low"] for r in b]; cl = [r["close"] for r in b]; to = [r["turnover"] for r in b]
    oi = ois[-n - 1:]
    h = n // 2
    m = {
        "rise_pct": round((cl[-1] / o[0] - 1) * 100, 2),
        "max_bar_pct": round(max((cl[i] / o[i] - 1) * 100 for i in range(n)), 2),
        "up_bars": sum(cl[i] > o[i] for i in range(n)),
        "higher_low": min(lo[h:]) > min(lo[:h]),
        "turnover_ratio": round(sum(to[h:]) / sum(to[:h]), 2) if sum(to[:h]) > 0 else None,
        "oi_pct": round((oi[-1] / oi[0] - 1) * 100, 2),
        "oi_up_hours": sum(oi[i] > oi[i - 1] for i in range(1, len(oi))),
    }
    m["ok"] = (c.rise_min_pct <= m["rise_pct"] <= c.rise_max_pct and m["max_bar_pct"] < c.max_bar_pct
               and m["up_bars"] >= c.min_up_bars and m["higher_low"]
               and m["turnover_ratio"] is not None and m["turnover_ratio"] > 1
               and m["oi_pct"] > 0 and m["oi_up_hours"] >= c.min_oi_up_hours)
    return m


Fetch = Callable[[str], "tuple[list[dict], list[float]] | None"]


def gradual_scan(rows: list[dict], c: UserCondition, fetch: Fetch) -> list[dict]:
    """점진 매수세. 순위 = 양봉 수 + OI 증가 시간 수, 같으면 상승폭/최대봉(고르게 오른 정도)."""
    out = []
    for x in gradual_prefilter(rows, c):
        got = fetch(x["symbol"])
        if not got:
            continue
        m = gradual_metrics(got[0], got[1], c)
        if not m or not m["ok"]:
            continue
        evenness = m["rise_pct"] / max(m["max_bar_pct"], 0.5)
        out.append({"symbol": x["symbol"], "price": x["price"],
                    "rank_key": round(m["up_bars"] + m["oi_up_hours"] + evenness / 100, 3),
                    "metrics": m | {k: x.get(k) for k in ("chg_1h", "chg_24h", "rvol_1h_recent",
                                                          "funding", "funding_high", "turnover_24h")}})
    out.sort(key=lambda r: -r["rank_key"])
    return out


# ---------------------------------------------------------------- 기록


class PickLog:
    """picks 표: 조건이 뽑은 종목(scan)과 사용자의 실제 진입(entry)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, cond TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('scan', 'entry')), symbol TEXT NOT NULL,
            price REAL NOT NULL, rank INTEGER, metrics TEXT)""")
        self.db.commit()

    def add(self, ts: int, cond: str, kind: str, symbol: str, price: float,
            rank: int | None = None, metrics: dict | None = None) -> None:
        self.db.execute("INSERT INTO picks (ts, cond, kind, symbol, price, rank, metrics) VALUES (?,?,?,?,?,?,?)",
                        (ts, cond, kind, symbol, price, rank, json.dumps(metrics, ensure_ascii=False) if metrics else None))
        self.db.commit()

    def all(self) -> list[dict]:
        cur = self.db.execute("SELECT id, ts, cond, kind, symbol, price, rank FROM picks ORDER BY ts")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------- 사후 대조 (과거 실측)


def outcome(price: float, ts: int, bars: list[dict], horizons_h: list[int], now: int) -> dict:
    """기록 시점 가격 대비 h시간 뒤 확정 종가 등락과 그 사이 최고·최저. 아직 시간이 안 됐으면 None."""
    res: dict = {}
    for h in horizons_h:
        end = ts + h * H1
        done = [r for r in bars if r["close_time"] <= end and r["open_time"] >= ts - H1]
        if now < end or not done or done[-1]["close_time"] < end - H1:
            res[f"ret_{h}h"] = None
            continue
        res[f"ret_{h}h"] = round((done[-1]["close"] / price - 1) * 100, 2)
    mh = max(horizons_h)
    win = [r for r in bars if r["open_time"] >= ts - H1 and r["close_time"] <= ts + mh * H1]
    res["max_up_pct"] = round((max(r["high"] for r in win) / price - 1) * 100, 2) if win else None
    res["max_down_pct"] = round((min(r["low"] for r in win) / price - 1) * 100, 2) if win else None
    return res


def summarize(results: list[dict], horizons_h: list[int]) -> dict:
    """조건별 · 기간별: 대조 끝난 표본 수, 오른 비율, 평균·중앙값 등락."""
    out: dict = {}
    for cond in sorted({r["cond"] for r in results}):
        rs = [r for r in results if r["cond"] == cond]
        per = {}
        for h in horizons_h:
            v = [r[f"ret_{h}h"] for r in rs if r.get(f"ret_{h}h") is not None]
            per[f"{h}h"] = {"n": len(v), "up_ratio": round(sum(x > 0 for x in v) / len(v) * 100, 1) if v else None,
                            "mean": round(statistics.fmean(v), 2) if v else None,
                            "median": round(statistics.median(v), 2) if v else None}
        out[cond] = {"picks": len(rs), **per}
    return out


# ---------------------------------------------------------------- CLI


def _snapshot_rows(cfg: AppConfig) -> list[dict]:
    import httpx
    s = cfg.live.server
    r = httpx.get(f"http://{s.host}:{s.port}/api/snapshot", timeout=15)
    r.raise_for_status()
    rows = r.json()["rows"]
    return list(rows.values()) if isinstance(rows, dict) else rows


def _provider(cfg: AppConfig):
    from app.collectors.bybit_public import BybitPublicProvider
    from app.collectors.http import PublicHttpClient
    return BybitPublicProvider(cfg, PublicHttpClient(cfg.api))


def _bars(df) -> list[dict]:
    return df.sort("open_time").select("open_time", "close_time", "open", "high", "low", "close", "turnover").to_dicts()


def run(cfg: AppConfig, cid: str, log: bool = True, rows: list[dict] | None = None,
        provider=None) -> tuple[UserCondition, list[dict]]:
    """rows·provider 를 주면(서버 안에서 실행) 그것을 쓰고, 없으면(CLI) 로컬 API와 새 연결을 쓴다."""
    c = cfg.user_conditions.get(cid)
    rows = _snapshot_rows(cfg) if rows is None else rows
    if c.kind == "surge":
        found = surge_scan(rows, c)
    else:
        p = provider or _provider(cfg)
        now = now_ms()

        def fetch(sym: str):
            try:
                bars = _bars(p.kline_interval(sym, now - (c.bars + 2) * H1, now, "60", H1))
                ois = [v for _, v in p.open_interest_recent(sym, "1h", c.bars + 2)]
            except Exception:              # 개별 종목 조회 실패는 그 종목만 판단 불가로 둔다
                return None
            return bars, ois
        found = gradual_scan(rows, c, fetch)
    top = found[:c.top]
    if log and top:
        book = PickLog(cfg.resolve(cfg.live.events_db))
        ts = now_ms()
        for i, r in enumerate(top, 1):
            book.add(ts, c.id, "scan", r["symbol"], r["price"], i, r["metrics"])
        book.close()
    return c, top


def review(cfg: AppConfig) -> tuple[list[dict], dict]:
    book = PickLog(cfg.resolve(cfg.live.events_db))
    picks = book.all()
    book.close()
    hs = cfg.user_conditions.horizons_h
    p = _provider(cfg)
    now = now_ms()
    results = []
    for pk in picks:
        try:
            bars = _bars(p.kline_interval(pk["symbol"], pk["ts"] - H1, pk["ts"] + max(hs) * H1, "60", H1))
        except Exception:
            bars = []
        results.append(pk | outcome(pk["price"], pk["ts"], bars, hs, now))
    return results, summarize([r for r in results if r["kind"] == "scan"], hs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="사용자조건 실행·기록·사후 대조 (관측값·과거 실측, 확률 아님)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run"); r.add_argument("id"); r.add_argument("--no-log", action="store_true")
    e = sub.add_parser("entry"); e.add_argument("id"); e.add_argument("symbol"); e.add_argument("price", type=float)
    e.add_argument("--ts", type=int, help="진입 시각 epoch ms (생략하면 지금)")
    sub.add_parser("review")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()

    if args.cmd == "list":
        for c in cfg.user_conditions.items:
            print(f"{c.id}  {c.name} · {c.desc}")
    elif args.cmd == "run":
        c, top = run(cfg, args.id, log=not args.no_log)
        print(f"{c.name} · {c.desc}\n맞는 종목 {len(top)}개 (관측값 순위, 확률 아님)")
        for i, t in enumerate(top, 1):
            print(f"{i}. {t['symbol']}  {t['price']}  {json.dumps(t['metrics'], ensure_ascii=False)}")
    elif args.cmd == "entry":
        c = cfg.user_conditions.get(args.id)
        book = PickLog(cfg.resolve(cfg.live.events_db))
        book.add(args.ts or now_ms(), c.id, "entry", args.symbol.upper(), args.price)
        book.close()
        print(f"기록: {c.name} 진입 {args.symbol.upper()} {args.price}")
    else:
        results, summ = review(cfg)
        for r in results:
            print(json.dumps(r, ensure_ascii=False))
        print(json.dumps(summ, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
