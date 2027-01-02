"""서비스 소개 화면 테스트: 로그인 전 / 와 /intro 가 소개 화면을 주고, 숫자는 기록에서 그대로 센다.

기록 DB 는 테스트가 만든 가짜다(종목·가격·문구는 임의 값). 실제 운영 기록은 쓰지 않는다.
"""
from __future__ import annotations

import json
import sqlite3

from fastapi.testclient import TestClient

from app.api.landing import _ON_CHART, _SITE, DAY_MS, MIN_BARS, ChartFeed, Showcase, landing_page

from test_accounts import NEW, _app

NOW = 1_800_000_000_000
MIN = 60_000


def _plan(headline):
    return {"score": 6.3, "stance": "다소 유리", "headline": headline, "action": "유지", "win_prob_pct": 58,
            "stop_loss": {"price": 0.0172}, "take_profit_1": {"price": 0.0159},
            "early_exit": [{"signal": "5분봉 거래대금 급감", "now": "해당 아님", "detail": ""}]}


def _db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE events (id INTEGER PRIMARY KEY, ts INTEGER, symbol TEXT, rule TEXT, ratio REAL, message TEXT, price REAL,
                             rules_now TEXT, data_ts INTEGER, uid INTEGER);
        CREATE TABLE advice_pos (id INTEGER PRIMARY KEY, symbol TEXT, side TEXT, entry_price REAL, held INTEGER, note TEXT,
                                 created_ms INTEGER, best REAL, best_ms INTEGER, hidden_ms INTEGER, uid INTEGER);
        CREATE TABLE advice_runs (id INTEGER PRIMARY KEY, pos_id INTEGER, ts INTEGER, kind TEXT, price REAL, plan TEXT, error TEXT,
                                  note TEXT, model TEXT, outcome TEXT, outcome_ms INTEGER, outcome_price REAL);""")
    ev = [(NOW - 5 * MIN, "AAAUSDT", "rvol_5m", "방금 울린 신호"),             # 30분 안 → 목록에 안 보인다(숫자에는 센다)
          (NOW - 40 * MIN, "BBBUSDT", "rvol_5m", "40분 전 신호"),
          (NOW - 50 * MIN, "CCCUSDT", "price_1h", "50분 전 신호"),
          (NOW - 2 * DAY_MS, "DDDUSDT", "rvol_5m", "이틀 전 신호"),            # 24시간 밖
          (NOW - 45 * MIN, "EEEUSDT", "u1", "사용자 조건 신호")]               # 레이더 규칙이 아니다
    con.executemany("INSERT INTO events(ts, symbol, rule, message) VALUES (?,?,?,?)", ev)
    con.executemany("INSERT INTO advice_pos(id, symbol, side, entry_price, held, note, uid) VALUES (?,?,?,?,?,?,?)",
                    [(1, "AEONUSDT", "short", 0.0171, 1, "운영자 메모 비밀", 0), (2, "ZZZUSDT", "long", 1.0, 1, "회원 메모", 7)])
    runs = [(1, NOW - 3 * DAY_MS, "tp1", _plan("운영자 조언 한 줄"), NOW - 2 * DAY_MS, 0.01587),
            (1, NOW - 4 * DAY_MS, "sl", _plan("손절 난 조언"), NOW - 3 * DAY_MS, 0.0172),
            (1, NOW - 5 * DAY_MS, None, _plan("결과 안 난 조언"), None, None),
            (2, NOW - DAY_MS, "tp1", _plan("회원 조언은 보이면 안 됨"), NOW, 1.1)]
    con.executemany("INSERT INTO advice_runs(pos_id, ts, kind, price, plan, outcome, outcome_ms, outcome_price) VALUES (?,?,'manual',0.0164,?,?,?,?)",
                    [(p, t, json.dumps(pl, ensure_ascii=False), o, om, op) for p, t, o, pl, om, op in runs])
    con.commit()
    con.close()


def test_showcase_counts_only_real_records(tmp_path):
    db = tmp_path / "events.sqlite"
    _db(db)
    d = Showcase(db, clock=lambda: NOW).snapshot()
    assert d["ok"] and d["signals"] == 3 and d["symbols"] == 3                      # 24시간 안, 레이더 규칙만
    assert [r[1] for r in d["recent"]] == ["BBBUSDT", "CCCUSDT"]                     # 30분 지난 것만, 최신 순
    rec = d["record"]
    assert {k: rec[k] for k in ("decided", "tp1", "sl", "since", "total", "measured", "tp1_under_entry")} == {
        "decided": 2, "tp1": 1, "sl": 1, "since": NOW - 4 * DAY_MS, "total": 3, "measured": 2, "tp1_under_entry": 0}   # 회원(uid 7) 기록은 빼고 센다
    gain, loss = (0.0164 - 0.01587) / 0.0164 * 100, (0.0164 - 0.0172) / 0.0164 * 100      # 숏: 조언을 받은 가격(0.0164)에서 닿은 가격까지
    assert abs(rec["avg_tp1_pct"] - gain) < 1e-9 and abs(rec["avg_sl_pct"] - loss) < 1e-9 and abs(rec["avg_pct"] - (gain + loss) / 2) < 1e-9
    assert d["sample"]["plan"]["headline"] == "운영자 조언 한 줄"


def test_landing_page_shows_company_and_never_member_data(cfg, tmp_path):
    db = tmp_path / "events.sqlite"
    _db(db)
    c, b = cfg.live.server.company, cfg.live.server.billing
    html = landing_page(Showcase(db, clock=lambda: NOW).snapshot(), c, b)
    for s in (c.name, c.ceo, c.biz_no, c.addr, c.tel, c.email, "/terms", "/privacy", "/refund", "AI 추정", "/signup"):
        assert s in html
    if c.mail_order_no:
        assert c.mail_order_no in html
    assert "운영자 조언 한 줄" in html and "40분 전 신호" in html
    for s in ("회원 조언은 보이면 안 됨", "회원 메모", "운영자 메모 비밀", "방금 울린 신호", "사용자 조건 신호", "매수하라", "매도하라"):
        assert s not in html


def _card(cfg, db):
    html = landing_page(Showcase(db, clock=lambda: NOW).snapshot(), cfg.live.server.company, cfg.live.server.billing)
    return html, html[html.index('<div class="res'):].split("</div>")[0]


def test_take_profit_hit_below_entry_is_shown_as_loss(cfg, tmp_path):
    """익절가에 먼저 닿았어도 진입가보다 손해면 초록색으로 보이지 않는다(2026-12-26: -8.5% 건이 성공처럼 보였다)."""
    db = tmp_path / "events.sqlite"
    _db(db)
    con = sqlite3.connect(db)
    con.execute("UPDATE advice_pos SET side = 'long', entry_price = 0.1926 WHERE id = 1")
    con.execute("UPDATE advice_runs SET price = 0.17, outcome_price = 0.1763 WHERE pos_id = 1 AND outcome = 'tp1'")
    con.commit(); con.close()
    html, card = _card(cfg, db)
    assert 'class="res loss"' in card and "진입가 대비 -8.5%" in card and "1차 익절가에 먼저 닿음" in card
    assert "1건은 이미 손실 중이던 포지션" in html and "이긴 비율이 아닙니다" in html and "1건 평균 손익" in html


def test_sample_is_latest_result_even_when_it_lost(cfg, tmp_path):
    db = tmp_path / "events.sqlite"
    _db(db)
    con = sqlite3.connect(db)
    con.execute("UPDATE advice_pos SET held = 0 WHERE id = 1")
    con.execute("UPDATE advice_runs SET outcome_ms = ? WHERE pos_id = 1 AND outcome = 'sl'", (NOW - MIN,))
    con.commit(); con.close()
    _, card = _card(cfg, db)
    assert 'class="res loss"' in card and "손절가에 먼저 닿음" in card and "분석 때 가격 대비 -4.9%" in card      # 진입 전이면 분석 때 가격 기준


def test_record_without_prices_does_not_invent_numbers(cfg, tmp_path):
    db = tmp_path / "events.sqlite"
    _db(db)
    con = sqlite3.connect(db)
    con.execute("UPDATE advice_runs SET outcome_price = NULL")
    con.commit(); con.close()
    d = Showcase(db, clock=lambda: NOW).snapshot()
    assert d["record"]["avg_pct"] is None and d["record"]["measured"] == 0
    assert "+0.0" not in _card(cfg, db)[1]


def test_landing_survives_missing_or_empty_db(cfg, tmp_path):
    c, b = cfg.live.server.company, cfg.live.server.billing
    assert Showcase(tmp_path / "none.sqlite").snapshot() == {"ok": False}
    html = landing_page({"ok": False}, c, b)
    assert c.biz_no in html and "아직 결과가 난 조언이 없습니다" in html


def test_chart_first_and_ai_is_secondary(cfg):
    """2026-12-26 지시: 거장의 말과 맞춤형 기술적 분석이 먼저, AI투자조언은 보조. 인용에는 출처가 붙는다."""
    c, b = cfg.live.server.company, cfg.live.server.billing
    html = landing_page({"ok": False}, c, b, ai_model=cfg.live.advice.model)
    at = [html.index(x) for x in ("차트에서 보입니다</h1>", 'id="mine"', 'id="radar"', 'id="advice"', 'id="record"')]
    assert at == sorted(at) and "보조 기능" in html
    assert "(1922) 1장" in html and "(1923) 1장" in html and "(1940) 6장" in html and "이 서비스와 관계가 없습니다" in html
    assert "클로드 페이블" in html and "클로드" not in landing_page({"ok": False}, c, b, ai_model="other")   # 모르는 모델이면 이름을 지어내지 않는다


def test_front_chart_uses_real_bars_or_none(cfg):
    """첫 화면 차트는 받은 일봉 그대로다. 받지 못하거나 빠진 봉이 있으면 시세처럼 보이는 것을 그리지 않는다."""
    c, b = cfg.live.server.company, cfg.live.server.billing
    bars = [[NOW + i * DAY_MS, 100.0, 110.0, 90.0, 105.5, 1e9] for i in range(MIN_BARS)]
    asked = []
    feed = ChartFeed(lambda *a: asked.append(a) or {"bars": bars, "gaps": 0}, "BTCUSDT")
    assert feed.snapshot() is feed.snapshot() and len(asked) == 1 and asked[0][:2] == ("BTCUSDT", "D")      # 방문자마다 거래소에 묻지 않는다
    html = landing_page({"ok": False}, c, b, chart=feed.snapshot())
    got = json.loads(html.split('id="bars">')[1].split("</script>")[0])
    assert got == bars and 'id="sheet"' in html and 'id="rule"' in html
    js = (_SITE / "site.js").read_text(encoding="utf-8")
    assert all(f'data-id="{i}"' in html and f"{i}: function" in js for i in _ON_CHART)

    def boom(*_):
        raise OSError("거래소 응답 없음")
    for get in (boom, lambda *_: {"bars": bars[:10], "gaps": 0}, lambda *_: {"bars": bars, "gaps": 3}):
        assert ChartFeed(get, "BTCUSDT").snapshot() is None
    plain = landing_page({"ok": False}, c, b, chart=None)
    assert 'id="bars"' not in plain and 'id="sheet"' not in plain and "제시 리버모어 방식" in plain


def test_guest_root_and_intro(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    guest, user = TestClient(app), TestClient(app)
    r = guest.get("/", follow_redirects=False)
    assert r.status_code == 200 and "/signup" in r.text and "/static/app.js" not in r.text
    assert guest.get("/intro").status_code == 200
    assert guest.get("/api/watch").status_code == 401                               # 소개 화면이 열려도 API 는 잠겨 있다
    assert guest.get("/admin", follow_redirects=False).headers["location"] == "/login?next=/admin"
    assert user.post("/signup", data=NEW, follow_redirects=False).status_code == 303
    assert "/static/app.js" in user.get("/").text                                   # 로그인하면 / 는 앱 화면
    assert "내 화면으로" in user.get("/intro").text


def test_stories_are_public_and_match_sections(cfg, tmp_path):
    """기법 이야기: 로그인 없이 읽고, 이야기가 가리키는 관측 카드가 실제로 있다. 매매 지시 문구는 쓰지 않는다."""
    import re
    from pathlib import Path
    from app.live import analysis
    from app.live.stories import STORIES
    src = Path(analysis.__file__).read_text(encoding="utf-8")
    keys = set(re.findall(r'_(?:sec|na)\("(\w+)"', src))
    assert {k for s in STORIES for k in s["sections"]} == keys and len(keys) == 11          # 관측 카드 11개가 모두 어느 이야기엔가 붙는다
    assert len({s["id"] for s in STORIES}) == len(STORIES)
    for s in STORIES:
        assert s["src"] and s["miss"] and len(s["how"]) == 3
        assert not re.search("매수하|매도하|사세요|파세요|승률|수익을 보장", s["story"] + s["miss"] + " ".join(s["how"]))
    app, _ = _app(cfg, tmp_path)
    r = TestClient(app).get("/learn", follow_redirects=False)
    assert r.status_code == 200 and "제시 리버모어 방식" in r.text and "엘리어트 파동이론" in r.text and "이럴 때 틀립니다" in r.text
    assert TestClient(app).get("/api/ta/stories").status_code == 401


def test_guide_before_after(cfg, tmp_path):
    """더 잘 이용하기: 로그인 없이 읽고, 물음의 번호와 답의 수가 맞으며, 수익을 약속하지 않는다."""
    import re
    from app.api.landing import _CHECKS, ASKS
    app, _ = _app(cfg, tmp_path)
    r = TestClient(app).get("/guide", follow_redirects=False)
    assert r.status_code == 200 and "코인인베스트 더 잘 이용하기" in r.text and "AI의 추정이며 실측이 아닙니다" in r.text
    assert "{1}" not in r.text and "{/}" not in r.text
    for x in ASKS:
        assert re.findall(r"\{(\d)\}", x["after"]["q"]) == [str(i + 1) for i in range(len(x["after"]["a"]))]
    assert not re.search("수익을 보장|승률|매수하세요|매도하세요", r.text)
    longest = sum(len(v) + 2 for _, v in _CHECKS) + 200 + 160                        # 항목 전부 + 내 생각 200자 + 앞뒤 문장
    assert longest <= cfg.live.advice.note_chars
    assert 'href="/guide"' in TestClient(app).get("/intro").text


def test_search_engines_can_find_the_service_by_name(cfg, tmp_path):
    """네이버·구글이 읽는 것: 이름이 하나이고, robots·사이트맵이 로그인 없이 열리고, 사이트맵의 주소가 모두 실제로 열린다."""
    import re
    www, app_host = "https://www.coininvest.co.kr", "https://r.coininvest.co.kr"
    cfg.live.server.site.naver_verify, cfg.live.server.site.google_verify = "test-naver", ""
    app, _ = _app(cfg, tmp_path)
    c = TestClient(app, follow_redirects=False)
    home = c.get(f"{www}/").text
    assert re.search("<title>코인인베스트", home) and "코인레이더" not in home and "Coin Radar" not in home
    assert '<meta name="naver-site-verification" content="test-naver">' in home and "google-site-verification" not in home
    ld = json.loads(re.search(r'application/ld\+json">(.*?)</script>', home).group(1))
    assert ld["@graph"][0]["legalName"] == cfg.live.server.company.name
    for host in (www, app_host):
        r = c.get(f"{host}/robots.txt")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and f"Sitemap: {www}/sitemap.xml" in r.text
    locs = re.findall("<loc>(.*?)</loc>", c.get(f"{www}/sitemap.xml").text)
    assert len(locs) == len(set(locs)) >= 18
    titles = set()
    for u in locs:
        r = c.get(u)
        assert r.status_code == 200 and f'<link rel="canonical" href="{u}">' in r.text and "noindex" not in r.text, u
        titles.add(re.search("<title>(.*?)</title>", r.text).group(1))
    assert len(titles) == len(locs)                                                  # 화면마다 제목이 다르다
    assert "noindex" in c.get(f"{app_host}/login").text and c.get(f"{www}/learn/none").headers["location"] == "/learn"
    assert c.get(f"{www}/favicon.ico").headers["content-type"] == "image/png"
    about = c.get(f"{www}/about").text
    assert cfg.live.server.company.biz_no in about and "ftc.go.kr" in about
