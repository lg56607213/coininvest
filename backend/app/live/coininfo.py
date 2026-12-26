"""코인 소개와 주요 일정 (코인 상세 화면, GET /api/coin/{symbol}/info).

- 소개·분류·홈페이지·유통량: CoinGecko 공개 API(키 없음). 티커로 찾아 시가총액이 가장 큰 코인을 고른다.
  같은 티커를 쓰는 코인이 여럿일 수 있으므로 찾은 이름과 출처 주소를 항상 함께 돌려준다.
- 거래소 공지: Bybit 공개 공지 목록에서 제목에 그 코인 티커가 들어간 것(상장폐지·신규 상장 등).
- 언락 일정: 무료 공개 API가 없다. 날짜는 확인해 둔 것만 캘린더(app.live.calendar)에서 보이고, 여기서는 아직 유통되지 않은 물량 비율과 확인할 곳만 알려 준다.
값이 없으면 None 으로 두고 화면이 "없음"으로 표시한다. 조회 실패는 error 에 담아 숨기지 않는다.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from pathlib import Path

import httpx

from app.common.config import CoinInfoCfg
from app.common.timeutil import now_ms

log = logging.getLogger(__name__)
_MULT = re.compile(r"^(?:1(?:0{3,}))(?=[A-Z])|(?<=[A-Z])1(?:0{3,})$")     # 1000PEPE, 10000SATS, SHIB1000


_TAG = re.compile(r"<[^>]+>")


def base_of(symbol: str) -> str:
    """BTCUSDT → BTC, 1000PEPEUSDT → PEPE, SHIB1000USDT → SHIB."""
    s = re.sub(r"(USDT|USDC|PERP)$", "", symbol.upper())
    return _MULT.sub("", s) or s


def pick_market(markets: list[dict], base: str) -> dict | None:
    """같은 티커 가운데 시가총액이 가장 큰 것. 시가총액이 없는 것은 뒤로."""
    same = [m for m in markets if str(m.get("symbol", "")).upper() == base]
    return max(same, key=lambda m: m.get("market_cap") or 0) if same else None


def locked_pct(circulating: float | None, total: float | None, max_supply: float | None) -> float | None:
    """아직 유통되지 않은 물량 비율(%). 기준 = 최대 발행량, 없으면 총 발행량. 값이 없거나 이상하면 None."""
    cap = max_supply or total
    if not circulating or not cap or circulating > cap * 1.0001:
        return None
    return round(max(0.0, 1 - circulating / cap) * 100, 2)


def match_announcements(items: list[dict], base: str, symbol: str) -> list[dict]:
    pat = re.compile(rf"(?<![A-Z0-9])(?:{re.escape(base)}|{re.escape(symbol)})(?![A-Z0-9])")
    out = []
    for x in items:
        if pat.search(str(x.get("title", "")).upper()):
            t = x.get("type") or {}
            out.append({"title": x.get("title"), "type": t.get("title") or t.get("key") or "", "url": x.get("url"),
                        "start_ms": x.get("startDateTimestamp") or None, "end_ms": x.get("endDateTimestamp") or None,
                        "publish_ms": x.get("publishTime") or x.get("dateTimestamp") or None})
    return sorted(out, key=lambda a: a["start_ms"] or a["publish_ms"] or 0, reverse=True)


class CoinInfoService:
    def __init__(self, cfg: CoinInfoCfg, db_path: Path, client: httpx.Client | None = None):
        self.c = cfg
        self._client = client
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS coin_info (symbol TEXT PRIMARY KEY, fetched_ms INTEGER NOT NULL,"
                        " payload TEXT NOT NULL)")
        self.db.commit()
        self._ann: tuple[int, list[dict], str | None] = (0, [], None)

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.c.timeout_sec, headers={"User-Agent": self.c.user_agent})
        return self._client

    def _get(self, url: str, params: dict) -> dict | list:
        r = self._http().get(url, params=params)
        r.raise_for_status()
        return r.json()

    # ---- 소개 (하루 단위 캐시) -------------------------------------------------
    def _profile(self, symbol: str, now: int) -> dict:
        with self._lock:
            row = self.db.execute("SELECT fetched_ms, payload FROM coin_info WHERE symbol=?", (symbol,)).fetchone()
        cached = json.loads(row[1]) if row else None
        if cached and now - row[0] < self.c.profile_ttl_hours * 3_600_000:
            return cached
        try:
            prof = self._fetch_profile(symbol, now)
        except Exception as e:
            log.warning("코인 소개 조회 실패 %s: %r", symbol, e)
            if cached:
                return {**cached, "error": f"새로 받지 못해 {type(e).__name__} — 이전에 받은 내용 표시"}
            return {"found": None, "base": base_of(symbol), "fetched_ms": None,
                    "error": f"소개를 받지 못했습니다({type(e).__name__})"}
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO coin_info VALUES (?,?,?)",
                            (symbol, now, json.dumps(prof, ensure_ascii=False)))
            self.db.commit()
        return prof

    def _fetch_profile(self, symbol: str, now: int) -> dict:
        base = base_of(symbol)
        cg = self.c.coingecko_url
        markets = self._get(f"{cg}/coins/markets", {"vs_currency": "usd", "symbols": base.lower(),
                                                    "include_tokens": "all"})
        m = pick_market(markets, base)
        if m is None:
            return {"found": False, "base": base, "fetched_ms": now, "error": None}
        d = self._get(f"{cg}/coins/{m['id']}", {"localization": "true", "tickers": "false", "market_data": "false",
                                                 "community_data": "false", "developer_data": "false",
                                                 "sparkline": "false"})
        desc = d.get("description") or {}
        ko, en = (_TAG.sub("", desc.get(k) or "").strip() for k in ("ko", "en"))
        home = [u for u in (d.get("links") or {}).get("homepage") or [] if u]
        circ, total, mx = m.get("circulating_supply"), m.get("total_supply"), m.get("max_supply")
        return {
            "found": True, "base": base, "fetched_ms": now, "error": None,
            "name": d.get("name") or m.get("name"), "rank": m.get("market_cap_rank"),
            "market_cap_usd": m.get("market_cap"), "fdv_usd": m.get("fully_diluted_valuation"),
            "description": ko or en or None, "description_lang": "ko" if ko else "en" if en else None,
            "categories": [c for c in d.get("categories") or [] if c],
            "homepage": home[0] if home else None, "genesis_date": d.get("genesis_date"),
            "notice": d.get("public_notice") or None,
            "supply": {"circulating": circ, "total": total, "max": mx, "locked_pct": locked_pct(circ, total, mx)},
            "source": "CoinGecko", "source_url": f"{self.c.coingecko_page}/{d.get('web_slug') or m['id']}",
            "same_ticker": sum(1 for x in markets if str(x.get("symbol", "")).upper() == base),
        }

    # ---- 거래소 공지 (짧은 캐시) ------------------------------------------------
    def _announcements(self, now: int) -> tuple[list[dict], str | None]:
        ts, items, err = self._ann
        if ts and now - ts < self.c.announce_ttl_min * 60_000:
            return items, err
        got: list[dict] = []
        err = None
        try:
            for page in range(1, self.c.announce_pages + 1):
                body = self._get(self.c.announce_url, {"locale": self.c.announce_locale, "limit": self.c.announce_limit,
                                                       "page": page})
                lst = (body.get("result") or {}).get("list") or []
                got += lst
                if len(lst) < self.c.announce_limit:
                    break
        except Exception as e:
            log.warning("거래소 공지 조회 실패: %r", e)
            err = f"거래소 공지를 받지 못했습니다({type(e).__name__})"
            got = got or items
        self._ann = (now, got, err)
        return got, err

    def announcements(self) -> tuple[list[dict], str | None]:
        """최근 거래소 공지 전체와 받지 못한 까닭(캘린더용). 같은 짧은 캐시를 쓴다."""
        return self._announcements(now_ms())

    def get(self, symbol: str, now: int | None = None) -> dict:
        now = now or now_ms()
        prof = self._profile(symbol, now)
        items, ann_err = self._announcements(now)
        return {"symbol": symbol, **prof,
                "announcements": match_announcements(items, base_of(symbol), symbol)[: self.c.announce_show],
                "announcements_error": ann_err, "announcements_checked": len(items),
                "unlock": {"available": False, "links": self.c.unlock_links,
                           "note": "언락 날짜는 무료 공개 자료가 없어 표시하지 않습니다. 아래 비율과 링크로 확인하세요."}}

    def news(self, symbol: str, since_ms: int, now: int | None = None) -> list[dict] | None:
        """since_ms 이후 올라온, 이 종목이 제목에 든 거래소 공지. 공지를 받지 못했으면 None(판단 불가)."""
        items, err = self._announcements(now or now_ms())
        if err and not items:
            return None
        return [a for a in match_announcements(items, base_of(symbol), symbol)
                if (a["publish_ms"] or a["start_ms"] or 0) >= since_ms][: self.c.announce_show]

    def close(self) -> None:
        self.db.close()
        if self._client is not None:
            self._client.close()
