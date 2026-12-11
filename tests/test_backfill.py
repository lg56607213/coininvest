"""백필 통합 테스트: 가짜(mock) 제공자로 수집→저장→검증→갭 재조회→재개를 검사."""
from __future__ import annotations

import polars as pl

from app.collectors.bybit_public import (FUNDING_SCHEMA, Instrument, normalize_funding, normalize_kline,
                                         normalize_oi)
from app.jobs.backfill import Backfill, edge_ranges, write_report
from app.jobs.state import JobState
from app.storage.parquet_store import ParquetStore
from conftest import H, T0, mock_kline_rows

NOW = T0 + 72 * H + 600_000  # 72번째 봉 진행 중


class FakeProvider:
    """kline 은 첫 호출에서 T0+10H 봉을 누락(일시 오류 흉내), OI 는 T0+20H 가 영구 결측."""

    def __init__(self):
        self.kline_calls = 0
        self.calls = []

    def kline(self, symbol, start, end):
        self.kline_calls += 1
        self.calls.append(("kline", start, end))
        n = (end - start) // H + 1
        df = normalize_kline(symbol, mock_kline_rows(start, n), H, NOW, self.kline_calls)
        if self.kline_calls == 1:
            df = df.filter(pl.col("open_time") != T0 + 10 * H)
        return df

    def open_interest(self, symbol, start, end):
        self.calls.append(("oi", start, end))
        rows = [{"openInterest": "1", "singleOpenInterest": "0.5", "timestamp": str(t)}
                for t in range(start, end + 1, H) if t != T0 + 20 * H]
        return normalize_oi(symbol, rows, H, NOW, 0)

    def funding(self, symbol, start, end, interval_ms):
        self.calls.append(("funding", start, end))
        first = start + (-start % (8 * H))
        rows = [{"fundingRate": "0.0001", "fundingRateTimestamp": str(t)} for t in range(first, end + 1, 8 * H)]
        return normalize_funding(symbol, rows, 0, NOW, 0) if rows else pl.DataFrame(schema=FUNDING_SCHEMA)


INST = Instrument("XUSDT", "LinearPerpetual", "USDT", "Trading", "", T0, 480, "X")


def _run(cfg, prov, job="t1"):
    st = ParquetStore(cfg)
    state = JobState(cfg.resolve(cfg.storage.state_db))
    bf = Backfill(cfg, prov, st, state, job)
    bf.run_symbol(INST, days=3, now=NOW)
    return bf, st, state


def test_edge_ranges():
    assert edge_ranges((0, 10 * H), None, H) == [(0, 10 * H)]
    assert edge_ranges((0, 10 * H), (3 * H, 7 * H), H) == [(0, 2 * H), (8 * H, 10 * H)]
    assert edge_ranges((0, 10 * H), (0, 10 * H), H) == []


def test_backfill_gap_refetch_and_permanent_missing(cfg):
    prov = FakeProvider()
    bf, st, state = _run(cfg, prov)
    res = {r.dataset: r for r in bf.results}
    k = res["kline"]
    # 3일 창 시작 = ceil(NOW-72h) = T0+1H, 끝 = 마지막 확정봉 T0+71H → 71봉
    assert k.first_ts == T0 + H and k.expected == 71 and k.rows == 71 and k.missing == 0  # 일시 누락은 재조회로 복구
    assert k.hard_errors() == 0
    o = res["open_interest"]
    assert o.missing == 1 and o.gaps == [(T0 + 20 * H, T0 + 20 * H)]  # 영구 결측은 보존(0 채움 없음)
    assert st.read("open_interest", "XUSDT").filter(pl.col("ts") == T0 + 20 * H).height == 0
    assert res["funding"].rows == 9 and res["funding"].irregular_intervals == 0
    assert state.task_counts("t1") == {"done": 3}
    summary = write_report(cfg, "t1", "sample", 3, bf.results, {"failed_tasks": []}, st)
    assert summary["passed"] is False  # sample 기준 결측 허용 0 → OI 결측 1건으로 FAIL 판정
    assert summary["datasets"]["kline"]["rows"] == 71


def test_backfill_resume_skips_fetch_and_rerun_is_incremental(cfg):
    prov = FakeProvider()
    _run(cfg, prov, job="t2")
    n_calls = len(prov.calls)
    bf, st, _ = _run(cfg, prov, job="t2")  # 같은 job 재개: 수집 생략, 검증만
    assert len(prov.calls) == n_calls
    assert {r.dataset for r in bf.results} == {"kline", "open_interest", "funding"}
    _run(cfg, prov, job="t3")  # 새 job: 저장 범위 바깥만 요청 → 동일 범위면 OI 결측 재조회 1회만
    new = prov.calls[n_calls:]
    # kline 재요청 없음, OI는 영구 결측 1칸 재조회, 펀딩은 마지막 정산 이후만
    last_fr = int(st.read("funding", "XUSDT")["ts"].max())
    assert new == [("oi", T0 + 20 * H, T0 + 20 * H), ("funding", last_fr + 1, NOW)]
    assert st.read("kline", "XUSDT").height == 71
