"""미래 데이터 누수 검사 테스트.

규칙: prediction_at 시점의 입력 데이터는 max(available_at) <= prediction_at 이어야 한다.
진행 중(미확정) 봉, 아직 끝나지 않은 OI 구간, 미래 펀딩 정산은 포함되면 안 된다.
"""
from __future__ import annotations

import random

import polars as pl
import pytest

from app.collectors.bybit_public import normalize_kline, normalize_oi
from app.storage.asof import LookaheadError, assert_no_lookahead, filter_asof, join_asof_features
from conftest import H, T0, mock_kline_rows


def _kl(n=48):
    return normalize_kline("X", mock_kline_rows(T0, n), H, 10**15, 0)


def test_in_progress_bar_excluded():
    df = _kl()
    as_of = T0 + 10 * H + 30 * 60_000  # 10번째 봉 진행 중
    out = filter_asof(df, as_of)
    assert out["open_time"].max() == T0 + 9 * H  # 진행 중 봉(T0+10H)은 제외
    assert_no_lookahead(out, as_of)


@pytest.mark.parametrize("seed", range(20))
def test_random_asof_never_leaks(seed):
    rnd = random.Random(seed)
    df = _kl()
    as_of = T0 + rnd.randint(0, 48 * H)
    out = filter_asof(df, as_of)
    assert_no_lookahead(out, as_of)
    assert (out["close_time"] <= as_of).all()
    # 걸러진 행은 모두 as_of 이후에만 공개되는 행이어야 한다(과도한 제거도 없음)
    dropped = df.join(out, on="open_time", how="anti")
    assert (dropped["available_at"] > as_of).all()


def test_assert_no_lookahead_detects_future_rows():
    with pytest.raises(LookaheadError):
        assert_no_lookahead(_kl(), T0 + 5 * H)


def test_join_asof_oi_uses_only_available_values():
    oi_rows = [{"openInterest": str(1000 + i), "singleOpenInterest": "", "timestamp": str(T0 + i * H)} for i in range(10)]
    oi = normalize_oi("X", oi_rows, lag_ms=H, server_time=10**15, ingested_at=0)
    base = pl.DataFrame({"symbol": ["X", "X"], "as_of": [T0 + 3 * H, T0 + 3 * H + 1]})
    out = join_asof_features(base, oi, "oi_", ["open_interest", "ts"])
    # as_of=T0+3H 에는 ts=T0+2H(available T0+3H)까지만 보임
    assert out["oi_ts"].to_list() == [T0 + 2 * H, T0 + 2 * H]
    assert (out["oi_ts"] + H <= out["as_of"]).all()
