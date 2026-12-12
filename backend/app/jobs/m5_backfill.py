"""5분봉 과거 자료 보충: 5분봉 기준 조건(app.research.m5)의 실시간 판정과 과거 실측에 쓴다.

  python -m app.jobs.m5_backfill --days 100            # 감시 종목 전체, 최근 100일
  python -m app.jobs.m5_backfill --days 3 --symbols BTCUSDT,ETHUSDT

종목마다 [지금 - days, 마지막 확정봉] 에서 저장분에 없는 구간(더 오래된 쪽 + 중간에 빠진 구간)만 받아 kline_5m 에 합친다.
이미 있는 봉은 다시 받지 않는다. 빠진 봉은 거래소에서 실제 봉을 받아 넣는다(보간하지 않는다).
에이전트가 켜진 채로 돌려도 되지만 같은 파일을 번갈아 쓰게 되므로 정시 동기화(매시 `live.sync_minute` 분 전후 몇 분)는 피한다.
Bybit 공개 API만 쓰며, 실패한 종목은 건너뛰고 끝에 목록으로 알린다(숨기지 않는다).
"""
from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from app.collectors.bybit_public import BybitPublicProvider
from app.collectors.http import PublicHttpClient
from app.common.config import AppConfig, load_config
from app.common.timeutil import floor_to, now_ms
from app.research.m5 import M5
from app.storage.parquet_store import ParquetStore

DAY_MS = 86_400_000


def backfill_symbol(provider, store: ParquetStore, symbol: str, days: float, now: int) -> int:
    """받아서 합친 봉 수. 그 기간에 빠진 봉이 없으면 0."""
    end = floor_to(now, M5) - M5                      # 마지막 확정봉 시작
    start = floor_to(end - int(days * DAY_MS), M5)
    n = 0
    for a, z in missing_spans(store, symbol, start, end):
        got = provider.kline_interval(symbol, a, z, "5", M5)
        if got.height:
            store.upsert("kline_5m", symbol, got)
            n += got.height
    return n


def missing_spans(store: ParquetStore, symbol: str, start: int, end: int) -> list[tuple[int, int]]:
    """[start, end] 에서 저장분에 없는 5분봉의 연속 구간 [(첫 봉, 끝 봉)]."""
    if end < start:
        return []
    df = store.read("kline_5m", symbol)
    have = [] if df is None else sorted(t for t in set(df["open_time"].to_list()) if start <= t <= end)
    spans, cur = [], start
    for t in have:
        if t > cur:
            spans.append((cur, t - M5))
        cur = t + M5
    if cur <= end:
        spans.append((cur, end))
    return spans


def run(cfg: AppConfig, days: float, symbols: list[str] | None = None, provider=None, out=print) -> dict:
    store = ParquetStore(cfg)
    http = None
    if provider is None:
        http = PublicHttpClient(cfg.api)
        provider = BybitPublicProvider(cfg, http)
    symbols = symbols or store.symbols("kline")
    now, t0, done, bars, errors = now_ms(), time.time(), 0, 0, []

    def one(s: str):
        try:
            return s, backfill_symbol(provider, store, s, days, now)
        except Exception as e:
            return s, f"{type(e).__name__}: {e}"
    try:
        with ThreadPoolExecutor(cfg.api.max_workers) as ex:
            for s, r in ex.map(one, symbols):
                done += 1
                if isinstance(r, str):
                    errors.append((s, r))
                else:
                    bars += r
                if done % 25 == 0 or done == len(symbols):
                    out(f"{done}/{len(symbols)} 종목 · 받은 봉 {bars:,} · 실패 {len(errors)} · {time.time() - t0:.0f}초")
    finally:
        if http:
            http.close()
    return {"symbols": len(symbols), "bars": bars, "errors": errors, "elapsed_sec": round(time.time() - t0, 1)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="5분봉 과거 자료 보충")
    ap.add_argument("--days", type=float, required=True)
    ap.add_argument("--symbols", default="")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    cfg = load_config(a.config) if a.config else load_config()
    r = run(cfg, a.days, [s for s in a.symbols.upper().split(",") if s] or None, out=lambda m: print(m, flush=True))
    print(f"끝: {r['symbols']}종목 · 받은 봉 {r['bars']:,} · {r['elapsed_sec']}초 · 실패 {len(r['errors'])}")
    for s, e in r["errors"][:20]:
        print(f"  실패 {s}: {e}")
    return 1 if r["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
