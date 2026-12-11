"""과거 데이터 백필 작업: 1시간봉 + 미결제약정(1h) + 펀딩비.

사용:
  python -m app.jobs.backfill --mode sample            # 설정의 10종목 × 7일
  python -m app.jobs.backfill --mode full              # 유니버스 전 종목 × 730일
  python -m app.jobs.backfill --mode full --job-id X   # 중단된 작업 재개(완료 task 건너뜀)

재실행은 멱등이다: 저장된 범위 바깥만 추가로 받고, 키 중복은 upsert로 제거된다.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from app.collectors.bybit_public import BybitPublicProvider, Instrument
from app.collectors.http import PublicHttpClient, RateLimitBanned
from app.common.config import PROJECT_ROOT, AppConfig, load_config
from app.common.timeutil import DAY_MS, ceil_to, floor_to, fmt_utc, now_ms
from app.jobs.state import JobState
from app.quality.validate import QualityResult, flag_turnover_spikes, validate_funding, validate_grid
from app.storage.parquet_store import ParquetStore

log = logging.getLogger("backfill")
DATASETS = ("kline", "open_interest", "funding")


def edge_ranges(want: tuple[int, int], have: tuple[int, int] | None, step: int) -> list[tuple[int, int]]:
    """원하는 범위 중 저장 범위 바깥(앞/뒤)만 반환. 내부 갭은 품질검사 후 재조회로 처리."""
    s, e = want
    if s > e:
        return []
    if have is None:
        return [(s, e)]
    a, b = have
    out = []
    if s < a:
        out.append((s, min(e, a - step)))
    if b < e:
        out.append((max(s, b + step), e))
    return [r for r in out if r[0] <= r[1]]


class Backfill:
    def __init__(self, cfg: AppConfig, provider, store: ParquetStore, state: JobState, job_id: str):
        self.cfg = cfg
        self.p = provider
        self.store = store
        self.state = state
        self.job_id = job_id
        self.stop = threading.Event()
        self.results: list[QualityResult] = []
        self._res_lock = threading.Lock()

    # ---- 범위 계산 -----------------------------------------------------
    def grid_bounds(self, inst: Instrument, days: int, step: int, lag: int, now: int) -> tuple[int, int]:
        """[첫 격자 시각, 지금 사용 가능한 마지막 격자 시각] (양끝 포함)."""
        start = ceil_to(max(now - days * DAY_MS, inst.launch_time), step)
        end = floor_to(now - lag, step)
        return start, end

    # ---- 데이터셋별 처리 ------------------------------------------------
    def _grid_dataset(self, inst: Instrument, dataset: str, days: int, now: int,
                      fetch: bool = True) -> QualityResult:
        d = self.cfg.datasets
        if dataset == "kline":
            step, lag, ts_col, fetch_fn = d.kline.interval_ms, d.kline.interval_ms, "open_time", self.p.kline
        else:
            step, lag = d.open_interest.interval_ms, d.open_interest.availability_lag_ms
            ts_col, fetch_fn = "ts", self.p.open_interest
        start, end = self.grid_bounds(inst, days, step, lag, now)
        if not fetch:
            return self._validate_grid(inst, dataset, ts_col, step, start, end)
        fetched = 0
        for rs, re_ in edge_ranges((start, end), self.store.ts_range(dataset, inst.symbol), step):
            df = fetch_fn(inst.symbol, rs, re_)
            fetched += df.height
            self.store.upsert(dataset, inst.symbol, df)
        res = self._validate_grid(inst, dataset, ts_col, step, start, end)
        for _ in range(self.cfg.quality.gap_refetch_rounds):
            if not res.gaps:
                break
            refetched = 0
            for gs, ge in res.gaps:
                df = fetch_fn(inst.symbol, gs, ge)
                refetched += df.height
                if df.height:
                    self.store.upsert(dataset, inst.symbol, df)
            fetched += refetched
            if refetched == 0:
                break  # 거래소에도 없는 구간 → 결측으로 보존
            res = self._validate_grid(inst, dataset, ts_col, step, start, end)
        self.state.set_task(self.job_id, inst.symbol, dataset, "done", res.rows, fetched)
        return res

    def _validate_grid(self, inst, dataset, ts_col, step, start, end) -> QualityResult:
        import polars as pl
        df = self.store.read(dataset, inst.symbol)
        if df is not None:
            df = df.filter((pl.col(ts_col) >= start) & (pl.col(ts_col) <= end))
        else:
            from app.collectors.bybit_public import KLINE_SCHEMA, OI_SCHEMA
            df = pl.DataFrame(schema=KLINE_SCHEMA if dataset == "kline" else OI_SCHEMA)
        res = validate_grid(df, inst.symbol, dataset, ts_col, step, start, end, now_ms())
        if dataset == "kline":
            res.turnover_spikes = flag_turnover_spikes(df, self.cfg.quality.turnover_spike_ratio)
        return res

    def _funding(self, inst: Instrument, days: int, now: int, fetch: bool = True) -> QualityResult:
        import polars as pl
        f = self.cfg.datasets.funding
        start = max(now - days * DAY_MS, inst.launch_time)
        end = now
        have = self.store.ts_range("funding", inst.symbol)
        fetched = 0
        iv = max(inst.funding_interval_min * 60_000, f.min_interval_ms)
        ranges: list[tuple[int, int]] = []
        if fetch and have is None:
            ranges = [(start, end)]
        elif fetch:
            # 앞쪽은 첫 정산까지 최대 주기 이상 비어 있을 때만 재조회(정상적인 정산 전 공백은 제외)
            if have[0] - start > max(f.allowed_intervals_ms):
                ranges.append((start, have[0] - 1))
            if have[1] + 1 <= end:
                ranges.append((have[1] + 1, end))
        for rs, re_ in ranges:
            df = self.p.funding(inst.symbol, rs, re_, iv)
            fetched += df.height
            self.store.upsert("funding", inst.symbol, df)
        df = self.store.read("funding", inst.symbol)
        if df is not None:
            df = df.filter((pl.col("ts") >= start) & (pl.col("ts") <= end))
        else:
            from app.collectors.bybit_public import FUNDING_SCHEMA
            df = pl.DataFrame(schema=FUNDING_SCHEMA)
        res = validate_funding(df, inst.symbol, f.allowed_intervals_ms, now_ms(), start, end)
        if not fetch:
            return res
        self.state.set_task(self.job_id, inst.symbol, "funding", "done", res.rows, fetched)
        return res

    # ---- 종목 단위 ------------------------------------------------------
    def run_symbol(self, inst: Instrument, days: int, now: int) -> None:
        for ds in DATASETS:
            if self.stop.is_set():
                return
            done = self.state.task_done(self.job_id, inst.symbol, ds)  # 재개 시 수집 생략, 검증만
            try:
                res = (self._funding(inst, days, now, fetch=not done) if ds == "funding"
                       else self._grid_dataset(inst, ds, days, now, fetch=not done))
                with self._res_lock:
                    self.results.append(res)
            except RateLimitBanned:
                self.stop.set()
                raise
            except Exception as e:  # 종목 단위 실패는 기록 후 계속
                log.exception("task failed %s %s", inst.symbol, ds)
                self.state.set_task(self.job_id, inst.symbol, ds, "failed", error=str(e)[:500])


def setup_logging(job_id: str) -> Path:
    logs = PROJECT_ROOT / "logs"
    logs.mkdir(exist_ok=True)
    path = logs / f"{job_id}.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.FileHandler(path, encoding="utf-8"), logging.StreamHandler(sys.stdout)):
        h.setFormatter(fmt)
        root.addHandler(h)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return path


def write_report(cfg: AppConfig, job_id: str, mode: str, days: int, results: list[QualityResult],
                 meta: dict, store: ParquetStore) -> dict:
    by_ds: dict[str, dict] = {}
    for ds in DATASETS:
        rs = [r for r in results if r.dataset == ds]
        by_ds[ds] = {
            "symbols": len(rs), "rows": sum(r.rows for r in rs),
            "expected": sum(r.expected or 0 for r in rs) if ds != "funding" else None,
            "missing": sum(r.missing for r in rs), "duplicates": sum(r.duplicates for r in rs),
            "hard_errors": sum(r.hard_errors() for r in rs),
            "symbols_with_gaps": sum(1 for r in rs if r.gaps),
            "irregular_intervals": sum(r.irregular_intervals for r in rs),
            "zero_volume_bars": sum(r.zero_volume_bars for r in rs),
            "turnover_spikes": sum(r.turnover_spikes for r in rs),
        }
    limit = cfg.quality.max_missing_ratio_sample if mode == "sample" else cfg.quality.max_missing_ratio_full
    grid = [r for r in results if r.dataset != "funding"]
    worst = max((r.missing_ratio for r in grid), default=0.0)
    hard = sum(r.hard_errors() for r in results)
    passed = hard == 0 and worst <= limit and not meta.get("failed_tasks")
    summary = {"job_id": job_id, "mode": mode, "days": days, "passed": passed,
               "criteria": {"hard_errors": 0, "max_missing_ratio": limit},
               "worst_missing_ratio": round(worst, 6), "hard_errors": hard,
               "datasets": by_ds, **meta}
    rdir = cfg.resolve(cfg.storage.reports_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    payload = {"summary": summary, "details": [r.to_dict() for r in results]}
    (rdir / f"{job_id}_quality.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    lines = [f"# 품질 리포트 {job_id}", "", f"- 모드: {mode} / 기간: {days}일 / 판정: {'PASS' if passed else 'FAIL'}",
             f"- 데이터 구분: **실제 데이터** (Bybit 공개 API, 수집 시각 {meta.get('finished_utc')})",
             f"- 요청 수 {meta.get('requests')} / 재시도 {meta.get('retries')} / 소요 {meta.get('elapsed_sec')}초", "",
             "| 데이터셋 | 종목 | 행 수 | 기대 행 | 결측 | 중복 | 하드오류 | 갭 있는 종목 |", "|---|---|---|---|---|---|---|---|"]
    for ds, v in by_ds.items():
        lines.append(f"| {ds} | {v['symbols']} | {v['rows']:,} | {v['expected'] if v['expected'] is not None else '-'} | "
                     f"{v['missing']} | {v['duplicates']} | {v['hard_errors']} | {v['symbols_with_gaps']} |")
    gapped = sorted((r for r in results if r.gaps), key=lambda r: -r.missing)[:30]
    if gapped:
        lines += ["", "## 결측 상위 (결측은 0으로 채우지 않고 보존)", "", "| 종목 | 데이터셋 | 결측 | 결측률 | 첫 갭 |", "|---|---|---|---|---|"]
        for r in gapped:
            a, b = r.gaps[0]
            lines.append(f"| {r.symbol} | {r.dataset} | {r.missing} | {r.missing_ratio:.4%} | {fmt_utc(a)} ~ {fmt_utc(b)} |")
    if meta.get("failed_tasks"):
        lines += ["", "## 실패 task", ""] + [f"- {s} {d}: {e}" for s, d, e in meta["failed_tasks"]]
    (rdir / f"{job_id}_quality.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["sample", "full"], default="sample")
    ap.add_argument("--days", type=int)
    ap.add_argument("--symbols", help="쉼표 구분. 지정 시 유니버스 대신 사용")
    ap.add_argument("--job-id")
    ap.add_argument("--config")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    days = args.days or (cfg.sample.days if args.mode == "sample" else cfg.full.days)
    job_id = args.job_id or f"{args.mode}-{datetime.now(timezone.utc):%Y%m%dT%H%M}"
    log_path = setup_logging(job_id)
    pid_file = PROJECT_ROOT / "data" / "state" / "collector.pid"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    import os
    pid_file.write_text(str(os.getpid()))

    http = PublicHttpClient(cfg.api)
    provider = BybitPublicProvider(cfg, http)
    store = ParquetStore(cfg)
    state = JobState(cfg.resolve(cfg.storage.state_db))
    state.start_job(job_id, f"backfill-{args.mode}", vars(args) | {"days": days}, cfg.config_hash())
    log.info("job %s start mode=%s days=%d log=%s", job_id, args.mode, days, log_path)
    t0 = time.time()
    status, err = "done", None
    bf = Backfill(cfg, provider, store, state, job_id)
    universe: list[Instrument] = []
    targets: list[Instrument] = []
    try:
        universe = provider.universe()
        log.info("universe size=%d (filters=%s)", len(universe), cfg.universe.model_dump())
        if args.symbols or args.mode == "sample":
            wanted = args.symbols.split(",") if args.symbols else cfg.sample.symbols
            umap = {i.symbol: i for i in universe}
            missing = [s for s in wanted if s not in umap]
            if missing:
                log.warning("not in universe, skipped: %s", missing)
            targets = [umap[s] for s in wanted if s in umap]
        else:
            targets = universe
        now = now_ms()
        with ThreadPoolExecutor(max_workers=cfg.api.max_workers) as ex:
            futs = {ex.submit(bf.run_symbol, inst, days, now): inst.symbol for inst in targets}
            for i, fut in enumerate(as_completed(futs), 1):
                fut.result()
                if i % 10 == 0 or i == len(futs):
                    log.info("progress %d/%d symbols, requests=%d retries=%d", i, len(futs),
                             http.request_count, http.retry_count)
    except RateLimitBanned as e:
        status, err = "banned", str(e)
        log.error("IP rate-limit ban: %s. 최소 %d초 대기 후 --job-id %s 로 재개", e, cfg.api.ban_wait_sec, job_id)
    except Exception as e:
        status, err = "failed", str(e)
        log.exception("job failed")
    finally:
        http.close()
    failed = state.failed_tasks(job_id)
    meta = {"universe_size": len(universe), "target_symbols": len(targets),
            "requests": http.request_count, "retries": http.retry_count,
            "elapsed_sec": round(time.time() - t0, 1), "finished_utc": fmt_utc(now_ms()),
            "status": status, "error": err, "failed_tasks": failed, "task_counts": state.task_counts(job_id)}
    summary = write_report(cfg, job_id, args.mode, days, bf.results, meta, store)
    state.finish_job(job_id, status if status != "done" else ("done" if summary["passed"] else "done_with_issues"),
                     summary, err)
    state.close()
    pid_file.unlink(missing_ok=True)
    log.info("job %s %s passed=%s report=%s", job_id, status, summary["passed"],
             cfg.resolve(cfg.storage.reports_dir) / f"{job_id}_quality.md")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
