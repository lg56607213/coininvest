"""커뮤니티 1단계: 별명 · 댓글 · 기록 인증 · 신고 · 관리자 가리기. 별명과 글, 시세는 모두 시험용 값이다."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.community import DAY_MS, Club, ClubError

from app.api.server import create_app

from test_accounts import NEW, _login
from test_auth import _auth
from test_live_agent import _agent


class Clock:
    t = 1_800_000_000_000

    def __call__(self):
        return self.t


@pytest.fixture
def club(cfg, tmp_path):
    ck = Clock()
    c = Club(tmp_path / "ev.sqlite", cfg.live.server.club, ck)
    c.ck = ck
    for u in range(5):
        c.set_nick(u, f"회원별명{u}")
    yield c
    c.close()


def test_nick_rules(club):
    for bad in ("가", "a b", "운영자님", "CoinRadar1", "가" * 13, "<b>x"):
        with pytest.raises(ClubError):
            club.set_nick(9, bad)
    with pytest.raises(ClubError, match="이름이나 아이디"):
        club.set_nick(9, "Tester1", ("tester1", "시험 회원"))
    with pytest.raises(ClubError, match="이미"):
        club.set_nick(9, "회원별명1")
    with pytest.raises(ClubError, match="30일"):
        club.set_nick(1, "새별명")
    club.ck.t += 30 * DAY_MS
    assert club.set_nick(1, "새별명") == club.nick(1) == "새별명"


def test_comments_filter_limits_and_delete(club, cfg):
    with pytest.raises(ClubError, match="별명"):
        club.add_comment(9, "dow", "안녕하세요")
    for bad in ("", "가" * 501, "http://a.b", "여기로 abc.com", "010-1234-5678", "리 딩 방 오세요", "t.me/x"):
        with pytest.raises(ClubError):
            club.add_comment(1, "dow", bad)
    cid = club.add_comment(1, "dow", "0.5% 에서 손절했다가 1.2 배 거래량에 다시 봤습니다")
    with pytest.raises(ClubError, match="조금 뒤"):
        club.add_comment(1, "dow", "또")
    club.ck.t += 11_000
    with pytest.raises(ClubError, match="같은"):
        club.add_comment(1, "dow", "0.5% 에서 손절했다가 1.2 배 거래량에 다시 봤습니다")
    r = club.comments("dow", 1)[0]
    assert r["mine"] and not r["staff"] and "uid" not in r and not club.comments("elliott")
    with pytest.raises(ClubError):
        club.delete_comment(2, cid)                              # 남의 글은 지우지 못한다
    assert club.delete_comment(1, cid) == "dow" and not club.comments("dow")
    assert club._rows("SELECT text FROM club_comments WHERE id = ?", (cid,))[0]["text"] == ""
    club.set_state("record", club.start(1, "BTCUSDT", "long", "", 1.0), True)
    with pytest.raises(ClubError):
        club.set_state("comment", cid, True)                     # 본인이 지운 글은 되살리지 않는다


def test_records_keep_losses_and_hide_open_ones(club):
    with pytest.raises(ClubError, match="시세"):
        club.start(1, "BTCUSDT", "long", "", None)
    a = club.start(1, "BTCUSDT", "long", "전 고점을 넘어서", 100.0)
    b = club.start(1, "ETHUSDT", "short", "", 100.0)
    assert club.records() == []                                   # 진행 중인 기록은 남에게 보이지 않는다
    assert club.mine(1, lambda s: {"BTCUSDT": 101.0})["open"][1]["pct"] == pytest.approx(1.0)
    assert club.mine(1, lambda s: {})["open"][0]["pct"] is None     # 시세가 없으면 0 으로 채우지 않는다
    with pytest.raises(ClubError):
        club.finish(2, a, "", 90.0)
    club.finish(1, a, "손절이 늦었다", 90.0)
    club.ck.t += 1000
    club.finish(1, b, "", 90.0)
    with pytest.raises(ClubError):
        club.finish(1, a, "", 200.0)                              # 끝난 기록은 다시 고칠 수 없다
    got = club.records(2)
    assert [round(r["pct"], 6) for r in got] == [10.0, -10.0] and got[0]["tally"] == {"done": 2, "win": 1, "open": 0, "avg_pct": pytest.approx(0)}
    club.set_state("record", a, False)
    assert len(club.records()) == 1 and club.records()[0]["tally"]["done"] == 2      # 가려도 전적에는 남는다
    for _ in range(5):
        club.start(2, "BTCUSDT", "long", "", 100.0)
    with pytest.raises(ClubError, match="진행 중"):
        club.start(2, "BTCUSDT", "long", "", 100.0)
    club.ck.t += 31 * DAY_MS
    assert club.sweep(lambda s: {}) == 0 and club.sweep(lambda s: {"BTCUSDT": 50.0}) == 5
    assert club.records()[0]["by_time"] and club.records()[0]["pct"] == -50.0


def test_reports_hide_and_admin_restores(club):
    cid = club.add_comment(1, "dow", "시험 댓글")
    with pytest.raises(ClubError, match="내 글"):
        club.report(1, "comment", cid, "")
    assert not club.report(2, "comment", cid, "홍보") and not club.report(3, "comment", cid, "")
    with pytest.raises(ClubError, match="이미"):
        club.report(2, "comment", cid, "")
    assert club.report(4, "comment", cid, "") and not club.comments("dow")
    row = club.admin_list()[0]
    assert row["reports"] == 3 and row["reasons"] == ["홍보"] and row["state"] == "hidden"
    club.set_state("comment", cid, True)
    assert club.comments("dow") and club.admin_list()[0]["reports"] == 0
    rid = club.start(1, "BTCUSDT", "long", "", 1.0)
    with pytest.raises(ClubError):
        club.report(2, "record", rid, "")                          # 보이지 않는 진행 중 기록은 신고로도 알아낼 수 없다


def test_community_over_http(cfg, tmp_path):
    agent = _agent(cfg)
    app = create_app(agent, start_agent=False, auth=_auth(cfg))
    guest, user, admin = TestClient(app), TestClient(app), TestClient(app)
    assert user.post("/signup", data=NEW, follow_redirects=False).status_code == 303 and _login(admin).status_code == 303
    assert guest.post("/api/club/comments", json={"story": "dow", "text": "x"}).status_code == 401
    assert guest.get("/api/club/board").status_code == 401 and user.get("/api/me").json()["club"] is True
    say = {"story": "dow", "text": "<script>alert(1)</script> 써 봤습니다"}
    assert user.post("/api/club/comments", json=say).status_code == 422                     # 별명이 먼저다
    assert user.post("/api/club/comments", json=say | {"nick": NEW["username"]}).status_code == 422
    r = user.post("/api/club/comments", json=say | {"nick": "차트보는곰"})
    assert r.status_code == 200 and "차트보는곰" in r.json()["html"] and "data-del" in r.json()["html"]
    assert user.post("/api/club/comments", json=say | {"story": "none"}).status_code == 404
    page = guest.get("/learn").text
    assert "차트보는곰" in page and "<script>alert(1)" not in page and "&lt;script&gt;" in page and '<button type="button" data-del' not in page
    assert NEW["username"] not in page and NEW["name"] not in page                            # 아이디와 이름은 밖으로 나가지 않는다

    bad = user.post("/api/club/records", json={"symbol": "NOPE", "side": "long"})
    assert bad.status_code == 422 and "종목" in bad.json()["detail"]
    agent.rows = {"BTCUSDT": {"symbol": "BTCUSDT", "price": 100.0, "stale": True}}
    assert "시세" in user.post("/api/club/records", json={"symbol": "btc", "side": "long"}).json()["detail"]      # 오래된 시세로는 기록하지 않는다
    agent.rows["BTCUSDT"]["stale"] = False
    d = user.post("/api/club/records", json={"symbol": "btc", "side": "long", "why": "<b>이유</b>"}).json()
    assert d["me"]["open"][0]["entry"] == 100.0 and d["records"] == []
    agent.rows["BTCUSDT"]["price"] = 95.0
    d = user.post(f"/api/club/records/{d['me']['open'][0]['id']}/finish", json={"after": ""}).json()
    assert d["records"][0]["pct"] == pytest.approx(-5.0) and d["me"]["open"] == []
    page = guest.get("/records").text
    assert "-5.00%" in page and "차트보는곰" in page and "<b>이유" not in page and NEW["username"] not in page and "증명하지는 않습니다" in page
    assert "/records" not in guest.get("/learn").text.split("</header>")[0]                   # 몇 건 안 될 때는 위쪽에 걸지 않는다
    board = user.get("/api/club/board").json()
    assert board["me"]["nick"] == "차트보는곰" and board["records"][0]["mine"] and "uid" not in str(board)

    assert user.get("/api/admin/club").status_code == 403
    items = admin.get("/api/admin/club").json()["items"]
    assert {x["kind"] for x in items} == {"comment", "record"} and items[0]["username"] == NEW["username"]
    cid = next(x["id"] for x in items if x["kind"] == "comment")
    assert admin.post("/api/club/report", json={"kind": "comment", "id": cid}).json() == {"hidden": False}
    assert admin.post(f"/api/admin/club/comment/{cid}/hide").status_code == 200 and "차트보는곰" not in guest.get("/learn").text
    assert admin.post(f"/api/admin/club/comment/{cid}/show").status_code == 200 and "차트보는곰" in guest.get("/learn").text
