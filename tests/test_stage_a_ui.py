"""단계 A: 화면 파일 분리·탭·잠금 보호·코인 소개. HTTP 응답은 모두 모의(mock)이며 실제 외부 호출이 없다."""
from __future__ import annotations

import re

import httpx
from fastapi.testclient import TestClient

from app.api.server import STATIC, create_app
from app.live.coininfo import CoinInfoService, base_of, locked_pct, match_announcements, pick_market

from conftest import T0
from test_auth import PW, _auth
from test_live_agent import SYM, FakeProvider, _agent

JS = sorted(p.name for p in STATIC.glob("*.js"))


# ---- 화면 뼈대 ---------------------------------------------------------------------
def test_static_files_split_and_linked():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "<style" not in html and 'type="module" src="/static/app.js"' in html     # 한 파일에 몰아 두지 않음
    for ref in re.findall(r'(?:src|href)="/static/([^"]+)"', html):
        assert (STATIC / ref).is_file(), ref
    for name in JS:                                                                  # 모듈이 가리키는 파일이 모두 있음
        for imp in re.findall(r'from "\./([^"]+)"', (STATIC / name).read_text(encoding="utf-8")):
            assert (STATIC / imp).is_file(), f"{name} → {imp}"
    assert {"app.js", "chart.js", "detail.js", "menu-radar.js", "menu-ta.js", "menu-conditions.js",
            "menu-trades.js", "menu-home.js"} <= set(JS) and (STATIC / "style.css").is_file()


def test_tabs_and_views_exist():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    tabs = re.findall(r'data-tab="(\w+)"', html)
    assert tabs == ["home", "radar", "calendar", "ta", "conditions", "trades", "advice", "paper", "order", "journal", "diary", "club", "alerts"]         # 검색 첫 화면 + 메뉴 4개 + 모의투자 + 투자일지 + 알림
    for t in [*tabs, "detail"]:
        assert f'id="view-{t}"' in html
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert all(f"./menu-{t}.js" in app for t in tabs) and '"/api/stream"' in app


def test_existing_screen_features_kept():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for el in ("tbody", "thead", "timeline", "wSym", "wPx", "wAdd", "wcards", "notifyBtn", "pills", "q"):
        assert f'id="{el}"' in html, el                                              # 레이더 표·타임라인·보유 추적·알림
    src = "".join((STATIC / n).read_text(encoding="utf-8") for n in JS)
    for needle in ('"/api/watch"', "/api/symbol/", "/api/klines?", "Notification", "openSymbol", "applyTail", "setPrice"):
        assert needle in src, needle
    assert not re.search(r"매수하세요|매도하세요|매수하라|매도하라", src + html)      # 매매 지시 문구 없음


def test_chart_library_vendored_with_attribution():
    lib = STATIC / "vendor" / "lightweight-charts.standalone.production.js"
    assert "Apache License 2.0" in lib.read_text(encoding="utf-8")[:400]
    assert (STATIC / "vendor" / "LICENSE-lightweight-charts.txt").is_file()
    assert "attributionLogo: true" in (STATIC / "chart.js").read_text(encoding="utf-8")


def test_static_served_private_and_no_traversal(cfg):
    c = TestClient(create_app(_agent(cfg), start_agent=False))
    r = c.get("/")
    assert r.status_code == 200 and "private" in r.headers["cache-control"]
    for name in ("app.js", "style.css", "vendor/lightweight-charts.standalone.production.js"):
        r = c.get(f"/static/{name}")
        assert r.status_code == 200 and "private" in r.headers["cache-control"], name   # 앞단 공용 캐시에 두지 않음
    assert "javascript" in c.get("/static/app.js").headers["content-type"]
    for bad in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fauth.py", "/static/nope.js"):
        assert c.get(bad).status_code == 404, bad


def test_new_paths_are_behind_password_lock(cfg):
    a = _agent(cfg)
    c = TestClient(create_app(a, start_agent=False, auth=_auth(cfg)), follow_redirects=False)
    for path in ("/api/klines?symbol=" + SYM, f"/api/coin/{SYM}/info", "/api/conditions"):
        assert c.get(path).status_code == 401, path
    assert c.post("/api/conditions/u1/run").status_code == 401
    for path in ("/static/app.js", "/static/style.css", "/static/vendor/lightweight-charts.standalone.production.js"):
        assert c.get(path).status_code == 303, path
    assert c.post("/login", content=f"username=admin&password={PW}").status_code == 303
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/api/klines?symbol=" + SYM).status_code == 200


# ---- 검색조건: 화면에서 실행 --------------------------------------------------------
def test_conditions_list_and_run(cfg):
    a = _agent(cfg)
    a.provider = FakeProvider()
    c = TestClient(create_app(a, start_agent=False))
    ids = [x["id"] for x in c.get("/api/conditions").json()]
    assert ids == [i.id for i in cfg.user_conditions.items] and "u1" in ids
    r = c.post("/api/conditions/u1/run")
    assert r.status_code == 200 and r.json()["picks"] == []            # 감시 행이 없으면 지어내지 않고 빈 목록
    assert c.post("/api/conditions/zzz/run").status_code == 404
    a.provider = None
    assert c.post("/api/conditions/u1/run").status_code == 503


# ---- 코인 소개·주요 일정 ------------------------------------------------------------
def test_base_symbol_and_supply_math():
    assert [base_of(s) for s in ("BTCUSDT", "1000PEPEUSDT", "10000SATSUSDT", "SHIB1000USDT", "1INCHUSDT")] == \
        ["BTC", "PEPE", "SATS", "SHIB", "1INCH"]
    assert locked_pct(1_560, 10_000, 10_000) == 84.4 and locked_pct(100, 100, None) == 0.0
    assert locked_pct(None, 100, 100) is None and locked_pct(100, None, None) is None      # 값이 없으면 계산하지 않음
    assert locked_pct(500, 100, 100) is None                                               # 앞뒤가 안 맞는 값
    m = [{"id": "a", "symbol": "cap", "market_cap": 5}, {"id": "b", "symbol": "cap", "market_cap": 9},
         {"id": "c", "symbol": "capx", "market_cap": 99}, {"id": "d", "symbol": "cap", "market_cap": None}]
    assert pick_market(m, "CAP")["id"] == "b" and pick_market(m, "ZZZ") is None


def test_announcements_match_whole_ticker_only():
    items = [{"title": "Delisting of CAPUSDT Perpetual Contract", "type": {"key": "delistings", "title": "Delistings"},
              "url": "u1", "startDateTimestamp": T0, "endDateTimestamp": 0, "publishTime": T0 - 5},
             {"title": "Weekly recap: CAPTAIN token", "type": {"key": "x"}, "url": "u2", "publishTime": T0},
             {"title": "New listing: Cap (CAP)", "type": {"key": "new_crypto", "title": "New Listings"}, "url": "u3",
              "publishTime": T0 - 100}]
    got = match_announcements(items, "CAP", "CAPUSDT")
    assert [g["url"] for g in got] == ["u1", "u3"] and got[0]["type"] == "Delistings" and got[0]["end_ms"] is None


def _service(cfg, tmp_path, handler):
    return CoinInfoService(cfg.live.coin_info, tmp_path / "ci.sqlite",
                           client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_coin_info_found_cached_and_unlock_not_invented(cfg, tmp_path):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path.endswith("/coins/markets"):
            return httpx.Response(200, json=[{"id": "cap-4", "symbol": "cap", "name": "Cap", "market_cap": 2e8,
                                              "market_cap_rank": 140, "fully_diluted_valuation": 1.3e9,
                                              "circulating_supply": 1.56e9, "total_supply": 1e10, "max_supply": 1e10}])
        if "/coins/cap-4" in req.url.path:
            return httpx.Response(200, json={"name": "Cap", "web_slug": "cap", "categories": ["DeFi", None],
                                             "description": {"en": "A <a href='x'>credit</a> app.", "ko": ""},
                                             "links": {"homepage": ["", "https://cap.example"]}})
        return httpx.Response(200, json={"result": {"list": [
            {"title": "Delisting of CAPUSDT Perpetual Contract", "type": {"title": "Delistings"}, "url": "u",
             "startDateTimestamp": T0, "publishTime": T0}]}})

    s = _service(cfg, tmp_path, handler)
    d = s.get("CAPUSDT", now=T0)
    assert d["found"] and d["name"] == "Cap" and d["description"] == "A credit app." and d["description_lang"] == "en"
    assert d["categories"] == ["DeFi"] and d["homepage"] == "https://cap.example" and d["supply"]["locked_pct"] == 84.4
    assert d["source_url"].endswith("/cap") and len(d["announcements"]) == 1
    assert d["unlock"]["available"] is False and "date" not in d["unlock"]            # 언락 날짜는 만들지 않음
    n = len(calls)
    assert s.get("CAPUSDT", now=T0 + 60_000)["name"] == "Cap" and len(calls) == n      # 소개·공지 모두 캐시


def test_coin_info_not_found_and_errors_are_shown(cfg, tmp_path):
    s = _service(cfg, tmp_path, lambda req: httpx.Response(200, json=[] if "markets" in req.url.path else {"result": {"list": []}}))
    d = s.get("ZZZUSDT", now=T0)
    assert d["found"] is False and d["announcements"] == [] and "description" not in d

    s2 = _service(cfg, tmp_path / "x", lambda req: httpx.Response(429, json={}))
    d2 = s2.get("CAPUSDT", now=T0)
    assert d2["found"] is None and "받지 못했습니다" in d2["error"] and d2["announcements_error"]   # 실패를 숨기지 않음


def test_api_coin_info(cfg, tmp_path):
    svc = _service(cfg, tmp_path, lambda req: httpx.Response(200, json=[] if "markets" in req.url.path else {"result": {"list": []}}))
    c = TestClient(create_app(_agent(cfg), start_agent=False, coin_info=svc))
    assert c.get(f"/api/coin/{SYM}/info").json()["found"] is False
    assert c.get("/api/coin/NOPEUSDT/info").status_code == 404
