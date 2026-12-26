"""코인 일정 캘린더: 날짜 읽기 · 붙여 넣기 · 뉴스 모으기 · 회원 구분. 공지와 RSS 는 모두 시험용 값이고, configs/calendar.yaml 만 실제 파일이다."""
from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.collectors.bybit_public import Instrument
from app.live.calendar import CalendarError, CoinCalendar, load_file, parse_when

from test_accounts import NEW, _login
from test_auth import _auth
from test_live_agent import _agent

NOW = parse_when("2026-12-26 23:40", 0)[0]
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>한글 &amp; 제목</title><link>https://news.example/1</link><pubDate>Sat, 26 Dec 2026 04:19:26 +0000</pubDate></item>
<item><title>나쁜 주소</title><link>javascript:alert(1)</link><pubDate>Sat, 26 Dec 2026 04:19:26 +0000</pubDate></item>
<item><title>시각 없음</title><link>https://news.example/2</link></item></channel></rss>""".encode()
ANN = [{"title": "Delisting of XYZUSDT", "url": "https://ann.example/1", "publishTime": NOW, "type": {"key": "delistings"}},
       {"title": "Win a car", "url": "https://ann.example/2", "publishTime": NOW, "type": {"key": "latest_activities"}}]
INST = Instrument("1000XYZUSDT", "LinearPerpetual", "USDT", "Trading", "", parse_when("2026-12-01 10:00", 0)[0], 480, "1000XYZ", parse_when("2026-12-29 17:00", 0)[0])


@pytest.fixture
def cal(cfg, tmp_path):
    def answer(req):
        return httpx.Response(200, content=RSS) if "blockmedia" in req.url.host else httpx.Response(503)
    c = CoinCalendar(cfg.live.calendar, tmp_path / "ev.sqlite", cfg.resolve(cfg.live.calendar.file), lambda: [INST, replace(INST, symbol="BTCUSDT", launch_time=0, delivery_time=0)],
                     lambda: (ANN, None), httpx.Client(transport=httpx.MockTransport(answer)), lambda: NOW)
    yield c
    c.close()


def test_when_is_korean_time_and_never_guessed():
    ms, all_day = parse_when("2027.1.18", NOW)
    assert all_day and ms == 1_800_198_000_000                                # 2027-01-17 15:00 UTC
    assert parse_when("1/18", NOW)[0] == ms and parse_when("12/20", NOW)[0] == parse_when("2026-12-20", 0)[0]
    assert parse_when("2027-01-18 22:30", NOW) == (ms + 81_000_000, False)
    for bad in ("", "1월 중", "2027-02-30", "2027-01-18 25:00", "2027"):
        with pytest.raises(CalendarError):
            parse_when(bad, NOW)


def test_checked_file_has_source_on_every_line(cfg):
    rows = load_file(cfg.resolve(cfg.live.calendar.file))
    assert rows and all(r["url"].startswith("https://") and r["title"] for r in rows)
    assert all(r["coin"] and r["all_day"] for r in rows if r["kind"] == "unlock")
    assert len({(r["start_ms"], r["coin"], r["title"]) for r in rows}) == len(rows)
    cpi = next(r for r in rows if "CPI" in r["title"])
    assert cpi["start_ms"] == 1_799_847_000_000                               # 2027-01-13 13:30 UTC = 미국 동부 08:30


def test_news_refresh_keeps_titles_and_shows_failures(cal):
    assert cal.refresh() == 2 and cal.refresh() == 0                          # 이벤트 공지·나쁜 주소·시각 없는 줄은 뺀다. 두 번 받아도 한 번만 쌓인다
    admin, member = cal.month(0, "2026-12", True), cal.month(1, "2026-12")
    assert {n["title"] for n in admin["news"]} == {"한글 & 제목", "Delisting of XYZUSDT"}
    assert [n["source"] for n in member["news"]] == ["바이비트 공지"] and "블록미디어" not in member["sources"]
    assert any("미국 연준" in e for e in member["errors"])


def test_exchange_dates_and_coin_view(cal):
    ev = [e for e in cal.month(1, "2026-12")["events"] if e["coin"] == "XYZ"]
    assert [(e["kind"], e["all_day"]) for e in ev] == [("list", False), ("delist", False)]
    assert [e["kind"] for e in cal.upcoming(1, "1000XYZUSDT")] == ["delist"]  # 지난 상장은 앞날에 나오지 않는다
    assert [e["coin"] for e in cal.upcoming(1, "ONDOUSDT")] == ["ONDO"] and cal.upcoming(1, "BTCUSDT") == []


def test_paste_is_all_or_nothing(cal):
    good = "2027-01-02 | 해금 | abcusdt | 물량 해제 | https://a.example/x | 메모\n\n1/3 09:00\t업그레이드\t-\t공통 일정"
    with pytest.raises(CalendarError, match="2번째 줄.*종류"):
        cal.paste(1, "2027-01-02 | 해금 | ABC | 가\n2027-01-02 | 몰라 | ABC | 나")
    mine = lambda: [e for e in cal.month(1, "2027-01")["events"] if e["mine"]]
    assert not mine()
    assert cal.paste(1, good) == {"added": 2, "same": 0} and cal.paste(1, good) == {"added": 0, "same": 2}
    a, b = mine()
    assert (a["coin"], a["kind"], a["all_day"], a["url"]) == ("ABC", "unlock", True, "https://a.example/x") and (b["coin"], b["all_day"]) == ("", False)
    assert not [e for e in cal.month(2, "2027-01")["events"] if e["title"] in ("물량 해제", "공통 일정")]
    for kw in ({"url": "javascript:alert(1)"}, {"title": ""}, {"coin": "<b>"}, {"title": "가" * 81}):
        with pytest.raises(CalendarError):
            cal.add(1, **({"when": "2027-01-05", "kind": "기타", "coin": "", "title": "t"} | kw))
    with pytest.raises(CalendarError):
        cal.delete(2, a["id"])
    cal.delete(1, a["id"])
    assert len(mine()) == 1


def test_shared_events_only_from_admin_over_http(cfg, tmp_path, cal):
    app = create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), calendar=cal)
    guest, user, admin = TestClient(app), TestClient(app), TestClient(app)
    assert user.post("/signup", data=NEW, follow_redirects=False).status_code == 303 and _login(admin).status_code == 303
    assert guest.get("/api/calendar?month=2027-01").status_code == 401 and user.get("/api/calendar?month=2027-13").status_code == 422
    body = {"when": "2027-01-06", "kind": "news", "coin": "BTC", "title": "모두에게", "shared": True}
    assert user.post("/api/calendar/events", json=body).status_code == 403 and user.post("/api/calendar/paste", json={"text": "x", "shared": True}).status_code == 403
    assert admin.post("/api/calendar/events", json=body).json()["added"] == 1
    got = user.get("/api/calendar?month=2027-01").json()
    e = next(x for x in got["events"] if x["title"] == "모두에게")
    assert e["mine"] is False and got["admin"] is False and user.delete(f"/api/calendar/events/{e['id']}").status_code == 422
    assert user.post("/api/calendar/events", json=body | {"title": "나만", "shared": False}).status_code == 200
    assert "나만" not in {x["title"] for x in admin.get("/api/calendar?month=2027-01").json()["events"]}
    assert admin.delete(f"/api/calendar/events/{e['id']}").status_code == 200
