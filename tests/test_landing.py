"""서비스 소개 화면 테스트: 로그인 전 / 와 /intro 가 소개 화면을 주고, 숫자는 기록에서 그대로 센다.

기록 DB 는 테스트가 만든 가짜다(종목·가격·문구는 임의 값). 실제 운영 기록은 쓰지 않는다.
"""
from __future__ import annotations

import json
import sqlite3

from fastapi.testclient import TestClient

from app.api.landing import DAY_MS, Showcase, landing_page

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
    con.executemany("INSERT INTO advice_pos(id, symbol, side, entry_price, note, uid) VALUES (?,?,?,?,?,?)",
                    [(1, "AEONUSDT", "short", 0.0171, "운영자 메모 비밀", 0), (2, "ZZZUSDT", "long", 1.0, "회원 메모", 7)])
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
    assert d["record"] == {"decided": 2, "tp1": 1, "sl": 1, "since": NOW - 4 * DAY_MS, "total": 3}   # 회원(uid 7) 기록은 빼고 센다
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


def test_landing_survives_missing_or_empty_db(cfg, tmp_path):
    c, b = cfg.live.server.company, cfg.live.server.billing
    assert Showcase(tmp_path / "none.sqlite").snapshot() == {"ok": False}
    html = landing_page({"ok": False}, c, b)
    assert c.biz_no in html and "아직 결과가 난 조언이 없습니다" in html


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
