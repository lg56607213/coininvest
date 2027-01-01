"""가입 경로(어디에서 보고 왔는지) 테스트. 아이디·이름은 테스트용 임의 값이다."""
from __future__ import annotations

from fastapi.testclient import TestClient

from test_accounts import NEW, _app, _login

WWW, APP = "https://www.coininvest.co.kr", "https://r.coininvest.co.kr"
UA = {"user-agent": "Mozilla/5.0 (iPhone) Instagram"}


def _client(app):
    return TestClient(app, follow_redirects=False, headers=UA)


def _view(app):
    c = _client(app)
    _login(c)
    return c.get("/api/admin/users").json()


def _visits(app):
    return {(v["source"], v["campaign"]): v["n"] for v in _view(app)["sources"]["visits"]}


def test_link_source_follows_visitor_to_signup_on_app_host(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = _client(app)
    r = c.get(f"{WWW}/?utm_source=IG&utm_campaign=reel01")
    assert "domain=.coininvest.co.kr" in r.headers["set-cookie"].lower()
    assert "set-cookie" not in c.get(f"{WWW}/learn?utm_source=youtube").headers           # 처음 경로를 지킨다
    c.get(f"{APP}/signup", headers={"referer": f"{WWW}/"})
    assert c.post(f"{APP}/signup", data=NEW).status_code == 303
    u = next(u for u in _view(app)["users"] if u["username"] == NEW["username"])
    assert (u["source"], u["campaign"]) == ("instagram", "reel01")
    assert _visits(app)[("instagram", "reel01")] == 1 and ("youtube", "") not in _visits(app)


def test_referer_direct_and_replacing_direct(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = _client(app)
    c.get(f"{WWW}/")
    c.get(f"{WWW}/", headers={"referer": "https://m.blog.naver.com/someone/1"})            # 직접 → 나중에 온 경로로 바뀐다
    c.post(f"{APP}/signup", data=NEW)
    assert next(u for u in _view(app)["users"] if u["username"] == NEW["username"])["source"] == "naver_blog"
    _client(app).get(f"{WWW}/", headers={"referer": "https://search.naver.com/"})
    _client(app).get(f"{WWW}/", headers={"referer": "https://notnaver.com/a"})
    v = _visits(app)
    assert v[("direct", "")] >= 1 and v[("naver", "")] == 1 and v[("site", "notnaver.com")] == 1


def test_signup_without_cookie_is_direct_and_members_and_bots_are_not_counted(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = _client(app)
    c.post("/signup", data=NEW)
    before = _visits(app)
    assert "set-cookie" not in c.get("/learn?utm_source=x").headers                       # 로그인한 회원
    bot = TestClient(app, headers={"user-agent": "Mozilla/5.0 (compatible; Yeti/1.1)"})
    assert "set-cookie" not in bot.get("/learn?utm_source=x").headers
    assert _visits(app) == before
    u = next(u for u in _view(app)["users"] if u["username"] == NEW["username"])
    assert u["source"] == "direct" and "source" not in c.get("/api/me").json()["user"]


def test_bad_values_are_cleaned_and_rows_are_capped(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    s = app.state.sources
    assert s.detect({"utm_source": "<script>alert(1)</script>"}, "", "x")[0] == "script-alert-1-script"
    assert s.detect({}, "http://[bad", "x") == ("direct", "") and s.unpack("zz") is None and s.unpack(s.pack("yt", "한글")) == ("yt", "한글")
    for i in range(s.c.max_rows_per_day + 5):
        s.count(f"s{i}", "")
    v = {x["source"]: x["n"] for x in s.visits()}
    assert v["other"] == 5 and len(v) == s.c.max_rows_per_day + 1


def test_social_signup_keeps_source(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    a = app.state.accounts
    u, _ = a.social_login("kakao", "s1", "가나", source=("youtube", "reel02"))
    assert (a.get(u["id"])["source"], a.get(u["id"])["campaign"]) == ("youtube", "reel02")
    again, _ = a.social_login("kakao", "s1", "가나", source=("instagram", ""))            # 다시 로그인해도 처음 경로 그대로
    assert again["source"] == "youtube"


def test_story_and_about_pages_opened_from_search_are_counted(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    from app.live.stories import STORIES
    for path in (f"/learn/{STORIES[0]['id']}", "/about", "/guide"):
        assert "set-cookie" in _client(app).get(WWW + path, headers={"referer": "https://search.naver.com/"}).headers
    assert _visits(app)[("naver", "")] == 3
