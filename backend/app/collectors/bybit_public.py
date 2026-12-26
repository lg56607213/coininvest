"""Bybit V5 공개 시장 데이터 제공자 (category=linear).

사용 엔드포인트 (공식 문서 확인 2026-12-11):
  GET /v5/market/instruments-info   limit 1~1000, cursor 페이지네이션
  GET /v5/market/kline              limit 1~1000, 응답은 startTime 역순
  GET /v5/market/open-interest      intervalTime 5min..1d, limit 1~200
  GET /v5/market/funding/history    limit 1~200, startTime 단독 전달 불가

확정봉 규칙: 봉의 close_time(=open_time+interval) 이 서버 응답 time 이하인 봉만 저장한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Protocol

import polars as pl

from app.collectors.http import PublicHttpClient
from app.common.config import AppConfig
from app.common.timeutil import now_ms

KLINE_SCHEMA = {
    "symbol": pl.String, "open_time": pl.Int64, "close_time": pl.Int64,
    "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
    "volume": pl.Float64, "turnover": pl.Float64, "available_at": pl.Int64, "ingested_at": pl.Int64,
}
OI_SCHEMA = {
    "symbol": pl.String, "ts": pl.Int64, "open_interest": pl.Float64,
    "single_open_interest": pl.Float64, "available_at": pl.Int64, "ingested_at": pl.Int64,
}
FUNDING_SCHEMA = {
    "symbol": pl.String, "ts": pl.Int64, "funding_rate": pl.Float64,
    "available_at": pl.Int64, "ingested_at": pl.Int64,
}


@dataclass(frozen=True)
class Instrument:
    symbol: str
    contract_type: str
    settle_coin: str
    status: str
    symbol_type: str
    launch_time: int
    funding_interval_min: int
    base_coin: str
    delivery_time: int = 0          # 무기한 선물이면 상장폐지 예정 시각(ms). 예정이 없으면 0


class MarketDataProvider(Protocol):
    """거래소 교체/AWS 이전을 위한 제공자 인터페이스."""

    def instruments(self, status: str | None = None) -> list[Instrument]: ...
    def kline(self, symbol: str, start: int, end: int) -> pl.DataFrame: ...
    def open_interest(self, symbol: str, start: int, end: int) -> pl.DataFrame: ...
    def funding(self, symbol: str, start: int, end: int, interval_ms: int) -> pl.DataFrame: ...


def windows(start: int, end: int, step_ms: int, per_page: int) -> Iterator[tuple[int, int]]:
    """[start, end] (양끝 포함)를 페이지당 per_page 포인트로 겹침 없이 분할."""
    span = step_ms * per_page
    cur = start
    while cur <= end:
        w_end = min(end, cur + span - 1)
        yield cur, w_end
        cur = w_end + 1


def normalize_kline(symbol: str, rows: list[list[str]], interval_ms: int,
                    server_time: int, ingested_at: int) -> pl.DataFrame:
    """역순 응답을 정렬하고 미확정봉(close_time > server_time)을 제거한다."""
    recs = []
    for r in rows:
        ot = int(r[0])
        ct = ot + interval_ms
        if ct > server_time:
            continue  # 미확정봉
        recs.append({
            "symbol": symbol, "open_time": ot, "close_time": ct,
            "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]),
            "volume": float(r[5]), "turnover": float(r[6]),
            "available_at": ct, "ingested_at": ingested_at,
        })
    return pl.DataFrame(recs, schema=KLINE_SCHEMA).sort("open_time")


def normalize_oi(symbol: str, rows: list[dict], lag_ms: int, server_time: int,
                 ingested_at: int) -> pl.DataFrame:
    recs = []
    for r in rows:
        ts = int(r["timestamp"])
        avail = ts + lag_ms
        if avail > server_time:
            continue  # 아직 사용 불가(진행 중 구간일 수 있음)
        so = r.get("singleOpenInterest")
        recs.append({"symbol": symbol, "ts": ts, "open_interest": float(r["openInterest"]),
                     "single_open_interest": float(so) if so not in (None, "") else None,
                     "available_at": avail, "ingested_at": ingested_at})
    return pl.DataFrame(recs, schema=OI_SCHEMA).sort("ts")


def normalize_funding(symbol: str, rows: list[dict], lag_ms: int, server_time: int,
                      ingested_at: int) -> pl.DataFrame:
    recs = []
    for r in rows:
        ts = int(r["fundingRateTimestamp"])
        if ts + lag_ms > server_time:
            continue
        recs.append({"symbol": symbol, "ts": ts, "funding_rate": float(r["fundingRate"]),
                     "available_at": ts + lag_ms, "ingested_at": ingested_at})
    return pl.DataFrame(recs, schema=FUNDING_SCHEMA).sort("ts")


class BybitPublicProvider:
    def __init__(self, cfg: AppConfig, http: PublicHttpClient):
        self.cfg = cfg
        self.http = http
        self.category = cfg.category

    # ---- instruments -------------------------------------------------
    def instruments(self, status: str | None = None) -> list[Instrument]:
        out: list[Instrument] = []
        cursor = ""
        while True:
            params = {"category": self.category, "limit": self.cfg.universe.instruments_page_limit}
            if status:
                params["status"] = status
            if cursor:
                params["cursor"] = cursor
            body = self.http.get("/v5/market/instruments-info", params)
            res = body["result"]
            for r in res.get("list", []):
                out.append(Instrument(
                    symbol=r["symbol"], contract_type=r.get("contractType", ""),
                    settle_coin=r.get("settleCoin", ""), status=r.get("status", ""),
                    symbol_type=r.get("symbolType", ""), launch_time=int(r.get("launchTime") or 0),
                    funding_interval_min=int(r.get("fundingInterval") or 0),
                    base_coin=r.get("baseCoin", ""),
                    delivery_time=int(r.get("deliveryTime") or 0)))
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    def universe(self) -> list[Instrument]:
        u = self.cfg.universe
        return sorted(
            (i for i in self.instruments(status=u.status)
             if i.contract_type == u.contract_type and i.settle_coin == u.settle_coin
             and i.status == u.status and i.symbol_type in u.symbol_types),
            key=lambda i: i.symbol)

    # ---- time series -------------------------------------------------
    def kline(self, symbol: str, start: int, end: int) -> pl.DataFrame:
        k = self.cfg.datasets.kline
        frames = []
        for ws, we in windows(start, end, k.interval_ms, k.page_limit):
            body = self.http.get("/v5/market/kline", {
                "category": self.category, "symbol": symbol, "interval": k.interval,
                "start": ws, "end": we, "limit": k.page_limit})
            rows = body["result"].get("list", [])
            frames.append(normalize_kline(symbol, rows, k.interval_ms,
                                          int(body.get("time", now_ms())), now_ms()))
        return _concat(frames, KLINE_SCHEMA)

    def kline_interval(self, symbol: str, start: int, end: int, interval: str, interval_ms: int) -> pl.DataFrame:
        """임의 주기 확정봉(실시간 에이전트의 5분봉 보충용). 페이지 크기는 kline 설정을 따른다."""
        limit = self.cfg.datasets.kline.page_limit
        frames = []
        for ws, we in windows(start, end, interval_ms, limit):
            body = self.http.get("/v5/market/kline", {
                "category": self.category, "symbol": symbol, "interval": interval,
                "start": ws, "end": we, "limit": limit})
            rows = body["result"].get("list", [])
            frames.append(normalize_kline(symbol, rows, interval_ms,
                                          int(body.get("time", now_ms())), now_ms()))
        return _concat(frames, KLINE_SCHEMA)

    def kline_forming(self, symbol: str, interval: str, interval_ms: int) -> dict | None:
        """아직 끝나지 않은 최신 봉(차트의 진행 중 봉 표시용). 확정봉만 있으면 None."""
        body = self.http.get("/v5/market/kline", {
            "category": self.category, "symbol": symbol, "interval": interval, "limit": 1})
        rows = body["result"].get("list", [])
        if not rows or int(rows[0][0]) + interval_ms <= int(body.get("time", now_ms())):
            return None
        r = rows[0]
        return {"open_time": int(r[0]), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                "close": float(r[4]), "turnover": float(r[6])}

    def server_time(self) -> tuple[int, int, int]:
        """(서버 시각, 요청 왕복 중간의 로컬 시각, 왕복 ms). 로컬 시계 오차 = local_mid - server."""
        t0 = now_ms()
        body = self.http.get("/v5/market/time", {})
        t1 = now_ms()
        return int(body.get("time") or int(body["result"]["timeSecond"]) * 1000), (t0 + t1) // 2, t1 - t0

    def open_interest_recent(self, symbol: str, interval_time: str, limit: int) -> list[tuple[int, float]]:
        """최근 OI 표본 (ts 오름차순). 실시간 OI 1시간 변화 계산의 시작 이력으로만 쓴다."""
        body = self.http.get("/v5/market/open-interest", {
            "category": self.category, "symbol": symbol, "intervalTime": interval_time, "limit": limit})
        rows = body["result"].get("list", [])
        return sorted((int(r["timestamp"]), float(r["openInterest"])) for r in rows)

    def open_interest(self, symbol: str, start: int, end: int) -> pl.DataFrame:
        o = self.cfg.datasets.open_interest
        frames = []
        for ws, we in windows(start, end, o.interval_ms, o.page_limit):
            body = self.http.get("/v5/market/open-interest", {
                "category": self.category, "symbol": symbol, "intervalTime": o.interval_time,
                "startTime": ws, "endTime": we, "limit": o.page_limit})
            rows = body["result"].get("list", [])
            frames.append(normalize_oi(symbol, rows, o.availability_lag_ms,
                                       int(body.get("time", now_ms())), now_ms()))
        return _concat(frames, OI_SCHEMA)

    def funding(self, symbol: str, start: int, end: int, interval_ms: int) -> pl.DataFrame:
        """적응형 분할: 응답이 page_limit 개로 꽉 차면 잘렸을 수 있으므로 구간을 반으로 나눠 재조회."""
        f = self.cfg.datasets.funding
        step = max(interval_ms, f.min_interval_ms)
        frames = []
        stack = list(windows(start, end, step, f.page_limit))[::-1]
        while stack:
            ws, we = stack.pop()
            body = self.http.get("/v5/market/funding/history", {
                "category": self.category, "symbol": symbol,
                "startTime": ws, "endTime": we, "limit": f.page_limit})
            rows = body["result"].get("list", [])
            if len(rows) >= f.page_limit and we - ws > f.min_interval_ms:
                mid = ws + (we - ws) // 2
                stack.append((mid + 1, we))
                stack.append((ws, mid))
                continue
            frames.append(normalize_funding(symbol, rows, f.availability_lag_ms,
                                            int(body.get("time", now_ms())), now_ms()))
        return _concat(frames, FUNDING_SCHEMA)


def _concat(frames: list[pl.DataFrame], schema: dict) -> pl.DataFrame:
    frames = [f for f in frames if f.height]
    if not frames:
        return pl.DataFrame(schema=schema)
    return pl.concat(frames)
