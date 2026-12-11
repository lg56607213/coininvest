"""수집기 단위 테스트 (모의 응답, 네트워크 없음)."""
from __future__ import annotations

import httpx
import pytest

from app.collectors.bybit_public import (BybitPublicProvider, normalize_funding, normalize_kline,
                                         normalize_oi, windows)
from app.collectors.http import ApiError, PublicHttpClient, RateLimitBanned, RateLimiter
from conftest import H, T0, mock_kline_rows


def test_windows_cover_range_without_overlap():
    ws = list(windows(T0, T0 + 2500 * H - 1, H, 1000))
    assert ws[0][0] == T0 and ws[-1][1] == T0 + 2500 * H - 1
    for (a1, b1), (a2, _) in zip(ws, ws[1:]):
        assert a2 == b1 + 1
    for a, b in ws:  # 각 창은 최대 1000개 격자점만 포함
        assert (b - a) // H + 1 <= 1000


def test_normalize_kline_sorts_and_drops_unconfirmed():
    rows = mock_kline_rows(T0, 5)  # 역순
    server_time = T0 + 4 * H + 10  # 마지막 봉(T0+4H)은 아직 진행 중
    df = normalize_kline("X", rows, H, server_time, ingested_at=server_time)
    assert df["open_time"].to_list() == [T0 + i * H for i in range(4)]
    assert (df["close_time"] <= server_time).all()
    assert (df["available_at"] == df["close_time"]).all()


def test_normalize_oi_and_funding_respect_availability():
    oi = normalize_oi("X", [{"openInterest": "5", "singleOpenInterest": "2.5", "timestamp": str(T0)},
                            {"openInterest": "6", "singleOpenInterest": "", "timestamp": str(T0 + H)}],
                      lag_ms=H, server_time=T0 + H + 1, ingested_at=0)
    assert oi["ts"].to_list() == [T0]  # T0+H 는 T0+2H 까지 사용 불가
    fr = normalize_funding("X", [{"fundingRate": "0.0001", "fundingRateTimestamp": str(T0)}],
                           lag_ms=0, server_time=T0, ingested_at=0)
    assert fr["funding_rate"].to_list() == [0.0001]


def test_rate_limiter_spacing():
    t = [0.0]
    slept = []
    rl = RateLimiter(10, clock=lambda: t[0], sleep=lambda s: slept.append(s))
    for _ in range(5):
        rl.acquire()
    assert sum(slept) == pytest.approx(0.1 + 0.2 + 0.3 + 0.4)  # 시계 정지 상태: 누적 대기


def _client(cfg, handler):
    return PublicHttpClient(cfg.api, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_http_retries_on_too_many_visits_then_succeeds(cfg):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(200, json={"retCode": 10006, "retMsg": "Too many visits!"})
        return httpx.Response(200, json={"retCode": 0, "result": {"list": []}, "time": 1})

    c = _client(cfg, handler)
    assert c.get("/v5/market/kline", {})["retCode"] == 0
    assert calls["n"] == 3 and c.retry_count == 2


def test_http_403_raises_ban(cfg):
    c = _client(cfg, lambda req: httpx.Response(403, text="access too frequent"))
    with pytest.raises(RateLimitBanned):
        c.get("/v5/market/kline", {})


def test_http_non_retryable_error(cfg):
    c = _client(cfg, lambda req: httpx.Response(200, json={"retCode": 10001, "retMsg": "params error"}))
    with pytest.raises(ApiError):
        c.get("/v5/market/kline", {})


def test_funding_adaptive_split(cfg):
    """한 창이 page_limit 개로 꽉 차면 반으로 나눠 다시 받는다."""
    cfg.datasets.funding.page_limit = 4
    seen = []

    def handler(req):
        p = dict(req.url.params)
        s, e = int(p["startTime"]), int(p["endTime"])
        seen.append((s, e))
        ts = [t for t in range(T0, T0 + 20 * H, H) if s <= t <= e]  # 1시간 주기 모의 펀딩
        lst = [{"symbol": "X", "fundingRate": "0.0001", "fundingRateTimestamp": str(t)} for t in ts][::-1][:4]
        return httpx.Response(200, json={"retCode": 0, "result": {"list": lst}, "time": T0 + 100 * H})

    prov = BybitPublicProvider(cfg, _client(cfg, handler))
    df = prov.funding("X", T0, T0 + 20 * H - 1, interval_ms=8 * H)  # 현재 주기 8h로 알려져도
    assert df["ts"].to_list() == list(range(T0, T0 + 20 * H, H))  # 과거 1h 주기를 빠짐없이 수집
    assert len(seen) > 1


def test_kline_provider_pages_and_params(cfg):
    reqs = []

    def handler(req):
        p = dict(req.url.params)
        reqs.append(p)
        s, e = int(p["start"]), int(p["end"])
        n = (e - s) // H + 1
        return httpx.Response(200, json={"retCode": 0, "result": {"list": mock_kline_rows(s, n)},
                                         "time": T0 + 10_000 * H})

    prov = BybitPublicProvider(cfg, _client(cfg, handler))
    df = prov.kline("BTCUSDT", T0, T0 + 1500 * H)
    assert df.height == 1501 and df["open_time"].is_sorted()
    assert all(r["category"] == "linear" and r["interval"] == "60" and r["limit"] == "1000" for r in reqs)
    assert len(reqs) == 2
