"""5분봉 과거 자료 보충: 5분봉 기준 조건(app.research.m5)의 실시간 판정과 과거 실측에 쓴다.

  python -m app.jobs.m5_backfill --days 100            # 감시 종목 전체, 최근 100일
  python -m app.jobs.m5_backfill --days 3 --symbols BTCUSDT,ETHUSDT

종목마다 [지금 - days, 저장분의 가장 오래된 봉) 구간만 받아 kline_5m 에 합친다(이미 있는 구간은 다시 받지 않는다).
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
    """받아서 합친 봉 수. 이미 그 기간이 저장돼 있으면 0."""
    end = floor_to(now, M5) - M5                      # 마지막 확정봉 시작
    start = floor_to(end - int(days * DAY_MS), M5)
    have = store.ts_range("kline_5m", symbol)
    if have is not None:
        if have[0] <= start:
            return 0
        end = have[0] - M5
    if end < start:
        return 0
    got = provider.kline_interval(symbol, start, end, "5", M5)
    if got.height == 0:
        return 0
    store.upsert("kline_5m", symbol, got)
    return got.height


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
